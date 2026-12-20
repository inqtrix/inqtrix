"""Live document and collection deletion predicates for knowledge reads."""

from typing import Any

from sqlalchemy import and_, or_, select

from inqtrix.runs.deletion_operations import DeletionOperationStatus, DeletionTargetKind
from inqtrix.storage.deletions_orm import deletion_operations


def _active() -> Any:
    op = deletion_operations.c
    return or_(
        op.status.in_((DeletionOperationStatus.QUEUED.value, DeletionOperationStatus.RUNNING.value)),
        and_(op.status == DeletionOperationStatus.DELETE_FAILED.value, op.completed_items > 0),
    )


def collection_deleting(tenant: str, collection_id: Any) -> Any:
    op = deletion_operations.c
    return select(op.operation_id).where(
        op.tenant_id == tenant,
        or_(
            and_(
                op.target_kind == DeletionTargetKind.VECTOR_INDEX.value,
                op.status != DeletionOperationStatus.DELETED.value,
                op.context.op("->>")("server_collection_id") == collection_id,
            ),
            and_(
                op.target_kind == DeletionTargetKind.KNOWLEDGE_COLLECTION.value,
                op.context.op("->>")("collection_id") == collection_id,
                _active(),
            ),
        ),
    ).exists()


def document_deleting(tenant: str, document_id: Any) -> Any:
    op = deletion_operations.c
    return select(op.operation_id).where(
        op.tenant_id == tenant,
        op.target_kind == DeletionTargetKind.KNOWLEDGE_DOCUMENT.value,
        op.context.op("->>")("document_id") == document_id,
        _active(),
    ).exists()
