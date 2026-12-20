"""Background knowledge-indexing endpoints and event streams.

Registered alongside the knowledge surface (only when the knowledge
engine is enabled). Collection-generation submission resolves and edit-checks
the target collection, gates embedding-token quota, and queues work on the
:class:`~inqtrix.runs.indexing_memory.IndexingJobStore`. Job authorization follows
the parent collection: viewers may inspect its jobs and editors may cancel
them, independent of which authorized user originally submitted the job.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from inqtrix import aio
from inqtrix.auth.permissions import SharePermission
from inqtrix.auth.principal import (
    Principal,
    UserContext,
)
from inqtrix.auth.principal_generation import PrincipalChangedError
from inqtrix.knowledge.stores.ports import CollectionNotFound, KnowledgeError
from inqtrix.quota.models import QuotaDimension
from inqtrix.runs.indexing_records import (
    TERMINAL_INDEXING_EVENTS,
    IndexingJobConflict,
    IndexingJobNotFound,
    IndexingQueueFull,
    IndexingResumeUnavailable,
)
from inqtrix.runs.shared import format_sse_event
from inqtrix.server.event_stream import event_stream_response, live_frames
from inqtrix.server.routers import quota_admission
from inqtrix.server.routers.runs import event_sequence
from inqtrix.server.stream_authorization import (
    live_user_context,
    viewer_frame_gate,
)
from inqtrix.services.indexing_service import ReindexUnsupported
from inqtrix.services.request_parsing import (
    error_response,
    read_optional_json_object,
    workspace_id_from_request,
)

if TYPE_CHECKING:
    from inqtrix.server.container import AppContainer


INDEX_ID_MAX_CHARS = 200
"""The longest ``index_id`` a reindex request may name; it is job metadata that comes back in the job record."""


async def authorized_job(
    job_store: Any,
    knowledge_service: Any,
    job_id: str,
    *,
    visible_to: UserContext | None,
    require_edit: bool = False,
) -> dict[str, Any]:
    """Resolve one job through its parent collection authority: viewers may read it, editors change it.

    Raises:
        IndexingJobNotFound: The job is unknown, or *visible_to* may not see (or with *require_edit*,
            edit) its collection.
    """
    try:
        summary = await job_store.aget(job_id)
        collection = await knowledge_service.knowledge.store.get_collection(
            str(summary["collection_id"])
        )
        await knowledge_service.collection_access(
            collection,
            visible_to,
            minimum=(
                SharePermission.EDIT
                if require_edit
                else SharePermission.VIEW
            ),
        )
    except (CollectionNotFound, IndexingJobNotFound, KeyError) as exc:
        raise IndexingJobNotFound(job_id) from exc
    return summary


def build_router(container: "AppContainer") -> APIRouter:
    """Bind the indexing-operation routes against the container.

    Raises:
        RuntimeError: When called without a wired indexing service —
            registration is a composition decision, not a runtime
            fallback (mirrors the knowledge router).
    """
    indexing_service = container.indexing_service
    knowledge_service = container.knowledge_service
    if indexing_service is None or knowledge_service is None:
        raise RuntimeError(
            "build_router(indexing) requires a wired indexing service; "
            "register the router only when knowledge is enabled."
        )
    job_store = indexing_service.job_store
    router = APIRouter()
    principal_dep = container.principal_dependency
    user_context_dep = container.user_context_dependency
    quota_service = container.quota_service
    _authorized_job = partial(authorized_job, job_store, knowledge_service)

    @router.post("/v1/knowledge/collections/{collection_id}/reindex")
    async def start_reindex(
        collection_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Queue a background re-embed of one collection's documents.

        Every field is optional, so a request without a body rebuilds with
        the defaults; a body that is sent is one JSON object, and
        ``index_id`` is a string or ``null``.
        """
        body, refusal = await read_optional_json_object(req)
        if refusal is not None:
            return refusal
        index_id = body.get("index_id")
        if index_id is not None and (not isinstance(index_id, str) or len(index_id) > INDEX_ID_MAX_CHARS):
            return error_response(
                400,
                f"index_id must be a string of at most {INDEX_ID_MAX_CHARS} characters, or null",
                "invalid_request_error",
            )
        try:
            workspace_id = workspace_id_from_request(req, body)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)

        # Embedding-token admission (block-next): a caller already over
        # their monthly embedding budget is denied before the job starts.
        # The job's real per-document spend is booked as it embeds.
        denied = await quota_admission(
            quota_service, principal, QuotaDimension.EMBEDDING_TOKENS
        )
        if denied is not None:
            return denied

        try:
            collection = await knowledge_service.knowledge.store.get_collection(
                collection_id
            )
            await knowledge_service.collection_access(
                collection,
                visible_to,
                minimum=SharePermission.EDIT,
            )
            summary = await aio.run_legacy_segment(
                partial(
                    indexing_service.submit,
                    collection=collection,
                    index_id=index_id,
                    workspace_id=workspace_id,
                    principal=principal,
                )
            )
        except CollectionNotFound:
            return error_response(404, "Collection not found", "not_found")
        except ReindexUnsupported as exc:
            return error_response(501, str(exc), "not_implemented")
        except IndexingJobConflict:
            return error_response(
                409,
                "Indexing is already running for this collection.",
                "reindex_in_progress",
            )
        except IndexingQueueFull:
            return error_response(
                429,
                "Too many queued indexing jobs. Please wait.",
                "rate_limit_error",
            )
        return JSONResponse(status_code=202, content=summary)

    @router.get("/v1/knowledge/indexing-jobs")
    async def list_jobs(
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """List visible indexing operations, newest first.

        Optional ``?collection_id=`` narrows to one collection's history
        (the inline "last N" view) and ``?operation_kind=`` to one kind of
        job; the resume path lists the jobs of every collection the caller may
        see, because a document's job is the only record of how its indexing
        is going.
        """
        try:
            workspace_id_from_request(req)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        collection_id = req.query_params.get("collection_id") or None
        operation_kind = req.query_params.get("operation_kind") or None
        if operation_kind not in {
            None,
            "collection_generation",
            "document_revision",
        }:
            return error_response(
                400, "Unknown index operation", "invalid_request_error"
            )
        visible_collections = await knowledge_service.list_collections(
            visible_to=visible_to,
        )
        visible_collection_ids = {
            collection.id for collection in visible_collections
        }
        jobs = await job_store.alist(collection_id=collection_id)
        return {
            "object": "list",
            "data": [
                job
                for job in jobs
                if job.get("collection_id") in visible_collection_ids
                and operation_kind in {None, job.get("operation_kind")}
            ],
        }

    @router.get("/v1/knowledge/indexing-jobs/{job_id}")
    async def get_job(
        job_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Return the current public summary for one indexing operation."""
        try:
            workspace_id_from_request(req)
            return await _authorized_job(
                job_id,
                visible_to=visible_to,
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except IndexingJobNotFound:
            return error_response(404, "Indexing job not found", "not_found")

    @router.post("/v1/knowledge/indexing-jobs/{job_id}/cancel")
    async def cancel_job(
        job_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Request cancellation for a queued or running indexing operation."""
        try:
            workspace_id_from_request(req)
            await _authorized_job(
                job_id,
                visible_to=visible_to,
                require_edit=True,
            )
            summary = await job_store.acancel(
                job_id,
                actor_user_id=principal.user_id,
            )
            if (
                summary.get("status") == "cancelled"
                and summary.get("operation_kind") == "collection_generation"
                and summary.get("generation_id")
            ):
                await knowledge_service.discard_generation(
                    collection_id=str(summary["collection_id"]),
                    generation_id=str(summary["generation_id"]),
                    actor_user_id=principal.user_id,
                )
            return summary
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except IndexingJobNotFound:
            return error_response(404, "Indexing job not found", "not_found")

    @router.post("/v1/knowledge/indexing-jobs/{job_id}/resume")
    async def resume_job(
        job_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Resume a dependency/validation-paused indexing job."""
        try:
            workspace_id_from_request(req)
            await _authorized_job(
                job_id,
                visible_to=visible_to,
                require_edit=True,
            )
            return await aio.run_legacy_segment(
                partial(indexing_service.resume, job_id, principal=principal)
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except IndexingJobNotFound:
            return error_response(404, "Indexing job not found", "not_found")
        except IndexingResumeUnavailable as exc:
            return error_response(409, str(exc), "resume_unavailable")
        except IndexingJobConflict as exc:
            return error_response(409, str(exc), "reindex_in_progress")

    @router.post("/v1/knowledge/indexing-jobs/{job_id}/resume-raw")
    async def resume_job_without_context(
        job_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Explicitly rebuild a paused shadow generation without context."""
        try:
            workspace_id_from_request(req)
            summary = await _authorized_job(
                job_id,
                visible_to=visible_to,
                require_edit=True,
            )
            if summary.get("status") not in {
                "paused_dependency",
                "paused_validation",
            }:
                return error_response(
                    409,
                    "Only paused indexing can be rebuilt without contextualization.",
                    "raw_rebuild_unavailable",
                )
            return await aio.run_legacy_segment(
                partial(
                    indexing_service.resume,
                    job_id,
                    principal=principal,
                    raw_by_user_choice=True,
                )
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except IndexingJobNotFound:
            return error_response(404, "Indexing job not found", "not_found")
        except IndexingResumeUnavailable as exc:
            return error_response(409, str(exc), "resume_unavailable")
        except (IndexingJobConflict, KnowledgeError) as exc:
            return error_response(409, str(exc), "raw_rebuild_unavailable")

    @router.get("/v1/knowledge/indexing-jobs/{job_id}/events")
    async def job_events(
        job_id: str,
        req: Request,
        principal: Principal = Depends(principal_dep),
        visible_to: UserContext | None = Depends(user_context_dep),
    ):
        """Resume after ``Last-Event-ID`` and stream live job events.

        The stream ends after its replay when the job had sent its last
        event. The live frames come from the indexing store's tail, one read
        per job for every viewer of this process, and pass the frame gate one
        by one.
        """
        # The cursor is read as on the run stream: ASCII digits up to the largest sequence.
        raw_cursor = req.headers.get("last-event-id")
        after_sequence = 0 if raw_cursor is None else event_sequence(raw_cursor)
        if after_sequence is None:
            return error_response(
                400,
                "Invalid event cursor",
                "invalid_request_error",
            )
        try:
            workspace_id_from_request(req)
            await _authorized_job(
                job_id,
                visible_to=visible_to,
            )
            subscription = await job_store.asubscribe(
                job_id,
                after_sequence=after_sequence,
            )
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.detail)
        except IndexingJobNotFound:
            return error_response(404, "Indexing job not found", "not_found")

        async def _event_generator():
            async def _full_frame_check() -> bool:
                try:
                    live_visible_to = await live_user_context(
                        principal_dep, req, principal, container.permission_service
                    )
                    await _authorized_job(
                        job_id,
                        visible_to=live_visible_to,
                    )
                except (HTTPException, IndexingJobNotFound, PrincipalChangedError):
                    # A sign-in as another user ends the stream as quietly as a revocation does.
                    return False
                return True

            # One shared gate with the run-stream twin (the two copies had
            # already drifted: this stream lacked the keepalive below).
            _frame_gate = viewer_frame_gate(
                container.permission_service, principal, _full_frame_check
            )

            async def _authorized_frame() -> bool:
                return await _frame_gate.allowed()

            try:
                for event in subscription.replay:
                    if not await _authorized_frame():
                        return
                    yield format_sse_event(subscription.link(event))
                # The job had sent its last event when the replay was read,
                # also for a reconnect at or past it: nothing follows.
                if subscription.terminal:
                    return
                # Same keepalive contract as the run stream: a quiet indexing
                # stream still rechecks authorization and feeds proxy read
                # timeouts, or revocation latency is unbounded while idle.
                async for frame in live_frames(
                    subscription, req, _authorized_frame, TERMINAL_INDEXING_EVENTS
                ):
                    yield frame
            finally:
                subscription.close()

        return event_stream_response(_event_generator(), on_end=subscription.close)

    return router
