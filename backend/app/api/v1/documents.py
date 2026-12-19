import asyncio
import json
import uuid
from typing import List
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import WorkspaceContext, get_workspace_ctx
from app.core.errors import NotFoundException, PayloadTooLargeException
from app.db.session import async_session_factory, get_db, set_db_user_context
from app.schemas.document import DocumentRead, DocumentUploadResponse
from app.services.document_service import document_service
from app.services.storage_service import storage_service
from app.worker.tasks import enqueue_document_ingestion

router = APIRouter(prefix="/workspaces/{workspace_id}/documents", tags=["documents"])


def _content_disposition(filename: str) -> str:
    """Build a header-safe Content-Disposition (RFC 6266 / 5987).

    Raw user filenames can contain quotes, CR/LF or non-latin-1 characters, which
    either break the header or make Starlette raise UnicodeEncodeError (HTTP 500).
    """
    ascii_name = (
        filename.encode("ascii", "ignore").decode("ascii").replace("\\", "_").replace('"', "_")
    )
    ascii_name = "".join(ch for ch in ascii_name if 32 <= ord(ch) < 127) or "document.pdf"
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.post("", response_model=DocumentUploadResponse)
async def upload_document(
    file: UploadFile = File(...),
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
    db: AsyncSession = Depends(get_db),
    response: Response = None,
):
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    chunks = []
    total_bytes = 0
    while True:
        chunk = await file.read(min(1024 * 1024, max_bytes - total_bytes + 1))
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise PayloadTooLargeException(
                f"PDF exceeds maximum allowed size of {settings.MAX_UPLOAD_MB} MB"
            )
        chunks.append(chunk)
    content = b"".join(chunks)
    filename = file.filename or "uploaded.pdf"

    doc, is_duplicate = await document_service.upload_document(
        db=db,
        workspace_id=ctx.workspace.id,
        uploaded_by=ctx.user.id,
        filename=filename,
        content=content,
    )

    if is_duplicate:
        if response:
            response.status_code = status.HTTP_200_OK
    else:
        if response:
            response.status_code = status.HTTP_202_ACCEPTED
        # Enqueue background ingestion
        await enqueue_document_ingestion(doc.id)

    return DocumentUploadResponse(
        document=DocumentRead.model_validate(doc),
        duplicate=is_duplicate,
    )


@router.get("", response_model=List[DocumentRead])
async def list_documents(
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
    db: AsyncSession = Depends(get_db),
):
    docs = await document_service.list_documents(db, workspace_id=ctx.workspace.id)
    return [DocumentRead.model_validate(d) for d in docs]


@router.get("/{document_id}", response_model=DocumentRead)
async def get_document(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
    db: AsyncSession = Depends(get_db),
):
    doc = await document_service.get_document(
        db, workspace_id=ctx.workspace.id, document_id=document_id
    )
    return DocumentRead.model_validate(doc)


@router.get("/{document_id}/file")
async def get_document_file(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
    db: AsyncSession = Depends(get_db),
):
    doc = await document_service.get_document(
        db, workspace_id=ctx.workspace.id, document_id=document_id
    )
    content = await storage_service.read_file(doc.storage_key)
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": _content_disposition(doc.filename)},
    )


@router.get("/{document_id}/events")
async def get_document_events(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
):
    """SSE endpoint streaming document ingestion status until terminal state."""

    # 404 up front instead of failing after the stream has started
    async with async_session_factory() as check_db:
        await set_db_user_context(check_db, str(ctx.user.id))
        await document_service.get_document(
            check_db, workspace_id=ctx.workspace.id, document_id=document_id
        )

    async def event_generator():
        while True:
            async with async_session_factory() as db:
                await set_db_user_context(db, str(ctx.user.id))
                try:
                    doc = await document_service.get_document(
                        db, workspace_id=ctx.workspace.id, document_id=document_id
                    )
                except NotFoundException:
                    payload = {"status": "deleted", "error": "Document was deleted"}
                    yield f"data: {json.dumps(payload)}\n\n"
                    break
                data = {
                    "status": doc.status,
                    "chunks_done": doc.chunks_done,
                    "chunks_total": doc.chunks_total,
                    "error": doc.error,
                }
                yield f"data: {json.dumps(data)}\n\n"
                if doc.status in ("ready", "failed"):
                    break
            await asyncio.sleep(1)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.post("/{document_id}/reingest", response_model=DocumentRead)
async def reingest_document(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
    db: AsyncSession = Depends(get_db),
):
    doc = await document_service.reingest_document(
        db, workspace_id=ctx.workspace.id, document_id=document_id
    )
    await enqueue_document_ingestion(doc.id)
    return DocumentRead.model_validate(doc)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(get_workspace_ctx),
    db: AsyncSession = Depends(get_db),
):
    await document_service.delete_document(
        db, workspace_id=ctx.workspace.id, document_id=document_id
    )
