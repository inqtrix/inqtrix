"""Live authorization for dependencies pinned into a native run request."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from inqtrix import aio
from inqtrix.harness.contracts.errors import AuthorizationRevoked

if TYPE_CHECKING:
    from inqtrix.auth.directory import MirroredUser, UserDirectory
    from inqtrix.auth.permissions import AuthorizationService
    from inqtrix.auth.principal import Principal
    from inqtrix.harness.contracts.results import RunRequest
    from inqtrix.services.editor_persistence_service import EditorPersistenceService
    from inqtrix.services.knowledge_service import KnowledgeService
    from inqtrix.services.skill_service import SkillService


def _may_continue_work(user: "MirroredUser | None") -> bool:
    """Whether *user* may still carry a run or a reindex job.

    An erasure lifts ``disabled_at`` because the deletion machine acts as the
    owner of what it removes. That machine runs no run and no reindex job, so
    here an account being erased counts like a disabled one.
    """
    return (
        user is not None
        and user.disabled_at is None
        and user.erasure_operation_id is None
    )


class ExecutionDependencyAuthorizer:
    """Recheck the actor, pinned collections and skill revisions at every safepoint.

    Where another editor continues a shared run, the segment reads only what the
    editor and the run's owner may both read. The pinned dependencies are then
    rechecked for the owner too: the owner's account, the pinned collections and
    skills, the skills earlier segments loaded, the attached reports and the
    target document. The owner's own segments are checked as before.
    """

    def __init__(
        self,
        *,
        authorization: "AuthorizationService",
        knowledge_service: "KnowledgeService | None",
        skill_service: "SkillService | None",
        user_lookup: "UserDirectory | None",
        run_store: Any = None,
        editor_service: "EditorPersistenceService | None" = None,
    ) -> None:
        self._authorization = authorization
        self._knowledge_service = knowledge_service
        self._skill_service = skill_service
        self._user_lookup = user_lookup
        """Live actor directory. Owned here rather than by each caller so
        the actor probe rides the same safepoint pass as the permission
        resolve."""
        self._run_store = run_store
        """Reads an attached report as the owner; needed only where another
        editor continues a run with attached reports."""
        self._editor_service = editor_service
        """Reads the target document as the owner; needed only where another
        editor continues a run with a target document."""

    def check(
        self,
        request: "RunRequest",
        principal: "Principal | None",
        *,
        owner: "Principal | None" = None,
        loaded_skills: Mapping[str, int] | None = None,
    ) -> None:
        """Synchronously fail when the actor, the owner or any pinned dependency is gone."""
        aio.call_from_thread(self.acheck(request, principal, owner=owner, loaded_skills=loaded_skills))

    async def acheck(
        self,
        request: "RunRequest",
        principal: "Principal | None",
        *,
        owner: "Principal | None" = None,
        loaded_skills: Mapping[str, int] | None = None,
    ) -> None:
        """Fail when the actor, the owner or any pinned dependency is gone.

        Args:
            request: The run request whose pinned dependencies are rechecked.
            principal: The segment's actor.
            owner: The run's owner where another editor continues the run;
                ``None`` in the owner's own segment and without an actor.
            loaded_skills: The skills earlier segments loaded, by revision;
                rechecked for both subjects where an owner is given.

        Raises:
            AuthorizationRevoked: A subject may no longer continue, or a pinned
                dependency is no longer readable for one of them.
        """
        # The load markers are rechecked only where another editor continues
        # the run: the owner's own segments cost what they cost before.
        markers = loaded_skills if owner is not None else None
        await self._check_subject(request, principal, as_owner=False, loaded_skills=markers)
        if owner is not None:
            await self._check_subject(request, owner, as_owner=True, loaded_skills=markers)

    async def _visible_to(self, principal: "Principal | None") -> Any:
        return (
            await self._authorization.resolve_user_context(principal)
            if principal is not None
            else None
        )

    async def _check_subject(
        self,
        request: "RunRequest",
        principal: "Principal | None",
        *,
        as_owner: bool,
        loaded_skills: Mapping[str, int] | None,
    ) -> None:
        if principal is not None and principal.user_id is not None:
            if self._user_lookup is None:
                raise AuthorizationRevoked(
                    "execution has no live user lookup"
                )
            user = await self._user_lookup.find_by_user_id(
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
            )
            if not _may_continue_work(user):
                raise AuthorizationRevoked(
                    "the run's owner is missing or disabled"
                    if as_owner
                    else "effective actor is missing or disabled"
                )
        visible_to = await self._visible_to(principal)
        # With knowledge off no tool reaches a collection, so what admission
        # pinned is no dependency of whoever continues the run. A transcript
        # naming those collections is still authorized when it is read.
        collection_ids = (
            [
                str(item)
                for item in (
                    request.knowledge_filters.get("collection_ids") or []
                )
            ]
            if request.source_policy.knowledge == "available"
            else []
        )
        if collection_ids:
            if self._knowledge_service is None:
                raise AuthorizationRevoked(
                    "pinned knowledge collections cannot be authorized"
                )
            try:
                await self._knowledge_service.assert_collections_visible(
                    collection_ids,
                    visible_to=visible_to,
                )
            except Exception as exc:
                raise AuthorizationRevoked(
                    "access to a pinned knowledge collection was revoked"
                ) from exc

        if request.skill_ids:
            await self._check_skills(
                {skill_id: request.skill_revisions.get(skill_id) for skill_id in request.skill_ids},
                principal,
                visible_to,
            )
        if loaded_skills:
            await self._check_skills(loaded_skills, principal, visible_to)
        if not as_owner:
            return
        report_ids = [
            str(report.get("report_id") or "")
            for report in (request.attached_reports or ())
            if str(report.get("report_id") or "")
        ]
        if report_ids:
            if self._run_store is None:
                raise AuthorizationRevoked("attached reports cannot be authorized")
            for report_id in report_ids:
                try:
                    await self._run_store.aget(report_id, visible_to=visible_to)
                except Exception as exc:
                    raise AuthorizationRevoked(
                        "access to an attached report was revoked"
                    ) from exc
        if request.document_id:
            if self._editor_service is None:
                raise AuthorizationRevoked("the target document cannot be authorized")
            try:
                await self._editor_service.get_document(
                    request.document_id, visible_to=visible_to
                )
            except Exception as exc:
                raise AuthorizationRevoked(
                    "access to the target document was revoked"
                ) from exc

    async def _check_skills(
        self,
        revisions: Mapping[str, int | None],
        principal: "Principal | None",
        visible_to: Any,
    ) -> None:
        if self._skill_service is None:
            raise AuthorizationRevoked(
                "pinned skills cannot be authorized"
            )
        tenant_id = principal.tenant_id if principal is not None else "default"
        for skill_id, revision in revisions.items():
            try:
                record, _access = await self._skill_service.get_visible(
                    skill_id,
                    tenant_id=tenant_id,
                    visible_to=visible_to,
                )
            except Exception as exc:
                raise AuthorizationRevoked(
                    f"access to pinned skill {skill_id} was revoked"
                ) from exc
            if revision != record.revision:
                raise AuthorizationRevoked(
                    f"pinned skill {skill_id} changed revision"
                )


class CollectionEditAuthorizer:
    """Live requester and edit-share check for a reindex job."""

    def __init__(
        self,
        *,
        authorization: "AuthorizationService",
        knowledge_service: "KnowledgeService",
        user_lookup: "UserDirectory | None",
    ) -> None:
        self._authorization = authorization
        self._knowledge_service = knowledge_service
        self._user_lookup = user_lookup

    def check(
        self,
        collection_id: str,
        principal: "Principal | None",
    ) -> None:
        """Fail closed if requester or current collection edit access is gone."""
        aio.call_from_thread(self._check_async(collection_id, principal))

    async def _check_async(
        self,
        collection_id: str,
        principal: "Principal | None",
    ) -> None:
        if principal is not None and principal.user_id is not None:
            if self._user_lookup is None:
                raise AuthorizationRevoked(
                    "reindex execution has no live user lookup"
                )
            user = await self._user_lookup.find_by_user_id(
                tenant_id=principal.tenant_id,
                user_id=principal.user_id,
            )
            if not _may_continue_work(user):
                raise AuthorizationRevoked(
                    "reindex requester is missing or disabled"
                )
        try:
            visible_to = (
                await self._authorization.resolve_user_context(principal)
                if principal is not None
                else None
            )
            collection = (
                await self._knowledge_service.knowledge.store.get_collection(
                    collection_id
                )
            )
            from inqtrix.auth.permissions import SharePermission

            await self._knowledge_service.collection_access(
                collection,
                visible_to,
                minimum=SharePermission.EDIT,
            )
        except AuthorizationRevoked:
            raise
        except Exception as exc:
            raise AuthorizationRevoked(
                "reindex requester lost collection edit access"
            ) from exc
