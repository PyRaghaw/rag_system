"""
/ingest and /documents endpoints:
- Ingest documents (PDF, Word, PowerPoint, Tabular/CSV/Excel, Plain Text/Markdown)
- Preserves citation metadata and extracts visual assets/images
- Image serving and inventory endpoints
- Atomic document and asset deletion by filename
"""
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.api.schemas import DeleteDocumentResponse, DocumentInfo, IngestResponse
from app.config import get_image_dir, get_upload_dir, sanitize_filename, settings
from app.logging_config import logger
from db.image_repository import (
    delete_images_by_document,
    get_image_by_id,
    get_images_by_document,
)
from db.vector_repository import delete_documents_by_filename, list_unique_documents
from ingestion.document_ingestor import ingest_document

router = APIRouter(tags=["ingest"])

ALLOWED_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".pptx", ".ppt",
    ".csv", ".xlsx", ".xls", ".txt", ".md", ".json", ".yaml", ".yml"
}

UPLOAD_DIR = get_upload_dir()
_READ_CHUNK_BYTES = 1024 * 1024  # 1 MiB


async def _read_upload_bounded(upload: UploadFile, max_bytes: int, filename: str) -> bytes:
    """Read an uploaded file in chunks while enforcing a hard byte limit."""
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File '{filename}' exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/ingest", response_model=List[IngestResponse])
@router.post("/documents/upload", response_model=List[IngestResponse])
async def ingest(
    files: Optional[List[UploadFile]] = File(None),
    file: Optional[UploadFile] = File(None),
):
    upload_list: List[UploadFile] = []
    if files:
        upload_list.extend(files)
    if file:
        upload_list.append(file)

    if not upload_list:
        raise HTTPException(
            status_code=400,
            detail="No files provided. Please upload at least one document file."
        )

    responses: List[IngestResponse] = []
    upload_dir = get_upload_dir().resolve()

    for upload in upload_list:
        raw_filename = upload.filename or "document.bin"
        try:
            filename = sanitize_filename(raw_filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        ext = Path(filename).suffix.lower()

        if ext not in ALLOWED_EXTENSIONS:
            allowed_str = ", ".join(sorted(ALLOWED_EXTENSIONS))
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file format '{ext}'. Supported formats: {allowed_str}"
            )

        content = await _read_upload_bounded(upload, settings.max_upload_bytes, filename)
        if not content:
            raise HTTPException(
                status_code=400,
                detail=f"Empty file: {filename} contains 0 bytes."
            )

        # Store permanently on disk so section snapshots & visual citations can be served
        dest_path = (upload_dir / filename).resolve()
        if dest_path.parent != upload_dir:
            raise HTTPException(status_code=400, detail="Invalid upload destination path.")

        with open(dest_path, "wb") as f_out:
            f_out.write(content)

        try:
            result = await ingest_document(str(dest_path), original_filename=filename)
            responses.append(
                IngestResponse(
                    filename=filename,
                    chunks_ingested=result["chunks_ingested"],
                )
            )
        except ValueError as ve:
            dest_path.unlink(missing_ok=True)
            logger.warning(f"Ingestion validation failed for {filename}: {ve}")
            raise HTTPException(status_code=400, detail=str(ve)) from ve
        except Exception as exc:
            dest_path.unlink(missing_ok=True)
            logger.exception(f"Ingestion failed for {filename}")
            raise HTTPException(status_code=500, detail="Document processing failed") from exc

    return responses


@router.get("/documents", response_model=List[DocumentInfo])
async def get_documents() -> List[DocumentInfo]:
    """Lists all documents currently indexed in the knowledge base."""
    docs = await list_unique_documents()
    return [DocumentInfo(filename=d["filename"], chunk_count=d["chunk_count"]) for d in docs]


@router.get("/documents/{filename}/images")
async def get_document_images_endpoint(filename: str) -> List[Dict[str, Any]]:
    """Lists all extracted images and diagrams for a given document."""
    try:
        safe_name = sanitize_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await get_images_by_document(safe_name)


@router.get("/documents/images/{image_id}")
async def serve_document_image(image_id: str):
    """Serves an extracted document image binary with appropriate cache headers."""
    try:
        safe_image_id = sanitize_filename(image_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record = await get_image_by_id(safe_image_id)
    if not record or not record.get("file_path"):
        raise HTTPException(status_code=404, detail=f"Image not found: {safe_image_id}")

    image_dir = get_image_dir().resolve()
    file_path = Path(record["file_path"]).resolve()
    if file_path.parent != image_dir or not file_path.exists():
        raise HTTPException(status_code=404, detail=f"Image file missing on disk: {safe_image_id}")

    mime_type = record.get("mime_type") or "image/png"
    return FileResponse(
        str(file_path),
        media_type=mime_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.delete("/documents/{filename}", response_model=DeleteDocumentResponse)
async def delete_document(filename: str) -> DeleteDocumentResponse:
    """Deletes all chunks, embeddings, and extracted images for a document."""
    try:
        safe_name = sanitize_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    deleted_chunks = await delete_documents_by_filename(safe_name)
    deleted_images = await delete_images_by_document(safe_name)

    # Delete original document from disk if stored
    upload_dir = get_upload_dir().resolve()
    original_file = (upload_dir / safe_name).resolve()
    if original_file.parent == upload_dir:
        original_file.unlink(missing_ok=True)

    if deleted_chunks == 0 and deleted_images == 0:
        raise HTTPException(
            status_code=404,
            detail=f"Document not found or already deleted: {safe_name}"
        )
    return DeleteDocumentResponse(filename=safe_name, chunks_deleted=deleted_chunks)


@router.post("/documents/{filename}/reindex", response_model=IngestResponse)
async def reindex_document(filename: str) -> IngestResponse:
    """Re-indexes an uploaded document from disk by replacing its vector chunks and images."""
    try:
        safe_name = sanitize_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    upload_dir = get_upload_dir().resolve()
    source_path = (upload_dir / safe_name).resolve()
    if source_path.parent != upload_dir or not source_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Source file not available on disk to re-index: {safe_name}",
        )

    await delete_documents_by_filename(safe_name)
    await delete_images_by_document(safe_name)

    try:
        result = await ingest_document(str(source_path), original_filename=safe_name)
        return IngestResponse(
            filename=safe_name,
            chunks_ingested=result["chunks_ingested"],
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve)) from ve
    except Exception as exc:
        logger.exception(f"Re-index failed for {safe_name}")
        raise HTTPException(status_code=500, detail="Document re-indexing failed") from exc
