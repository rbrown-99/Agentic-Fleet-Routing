"""Screenshots and documents attached to Questions-tab answers.

A file is accepted only when its bytes match an allowed type; the file name
and the browser-supplied type are not trusted. Files are stored under a random
id and served back with the content type from this allow-list. JPEG photos are
re-encoded so camera metadata such as GPS location is not kept.
"""
from __future__ import annotations

import io
import logging
import re
import threading
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..config import settings
from .models import AttachmentMeta

log = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parents[2]

MAX_FILES = 5
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 25 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
ATTACHMENT_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class FileType:
    extensions: tuple[str, ...]
    content_type: str
    kind: str
    label: str


FILE_TYPES = (
    FileType((".png",), "image/png", "image", "PNG"),
    FileType((".jpg", ".jpeg"), "image/jpeg", "image", "JPEG"),
    FileType((".gif",), "image/gif", "image", "GIF"),
    FileType((".webp",), "image/webp", "image", "WebP"),
    FileType((".pdf",), "application/pdf", "document", "PDF"),
    FileType((".docx",), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "document", "Word"),
    FileType((".xlsx",), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "document", "Excel"),
    FileType((".pptx",), "application/vnd.openxmlformats-officedocument.presentationml.presentation", "document", "PowerPoint"),
    FileType((".csv",), "text/csv", "document", "CSV"),
    FileType((".txt",), "text/plain", "document", "Text"),
)
_BY_EXTENSION = {extension: file_type for file_type in FILE_TYPES for extension in file_type.extensions}
_PILLOW_FORMAT = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WEBP"}
_OOXML_PART = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}


class AttachmentRejected(ValueError):
    """The upload is not an acceptable attachment; ``status`` is the HTTP code."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class AttachmentStoreUnavailable(RuntimeError):
    """The configured attachment store cannot be read or written right now."""


def safe_name(name: str | None, extension: str) -> str:
    base = Path((name or "").replace("\\", "/")).name
    base = unicodedata.normalize("NFKC", base)
    base = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"/\\|?*')
    stem = re.sub(r"\s+", " ", Path(base).stem).strip(" .")[:100]
    return f"{stem or 'attachment'}{extension}"


def _matches_type(data: bytes, extension: str, file_type: FileType) -> bool:
    content_type = file_type.content_type
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/gif":
        return data[:6] in (b"GIF87a", b"GIF89a")
    if content_type == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if content_type == "application/pdf":
        return b"%PDF-" in data[:1024]
    if extension in _OOXML_PART:
        if not data.startswith(b"PK\x03\x04"):
            return False
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except zipfile.BadZipFile:
            return False
        if any(name.lower().endswith("vbaproject.bin") for name in names):
            return False
        return "[Content_Types].xml" in names and any(name.startswith(_OOXML_PART[extension]) for name in names)
    return b"\x00" not in data


def _checked_image(data: bytes, file_type: FileType) -> bytes:
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != _PILLOW_FORMAT[file_type.content_type]:
                raise AttachmentRejected(f"This file is not a {file_type.label} image.", 415)
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise AttachmentRejected("The image is too large; please attach a smaller screenshot.", 413)
            image.verify()
        if file_type.content_type != "image/jpeg":
            return data
        with Image.open(io.BytesIO(data)) as image:
            upright = ImageOps.exif_transpose(image)
            if upright.mode not in ("RGB", "L"):
                upright = upright.convert("RGB")
            out = io.BytesIO()
            upright.save(out, "JPEG", quality=92, optimize=True)
            return out.getvalue()
    except AttachmentRejected:
        raise
    except Exception as exc:
        raise AttachmentRejected("The image could not be read. Please attach it again.", 415) from exc


def prepare_attachment(filename: str | None, data: bytes) -> tuple[AttachmentMeta, bytes]:
    """Validate one upload and return its metadata and the bytes to store."""
    extension = Path(filename or "").suffix.lower()
    file_type = _BY_EXTENSION.get(extension)
    label = safe_name(filename, extension)
    if file_type is None:
        allowed = ", ".join(known.label for known in FILE_TYPES)
        raise AttachmentRejected(f"{label}: this file type is not accepted. Use {allowed}.", 415)
    if not data:
        raise AttachmentRejected(f"{label} is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise AttachmentRejected(f"{label} is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.", 413)
    if not _matches_type(data, extension, file_type):
        raise AttachmentRejected(f"{label} does not look like a {file_type.label} file.", 415)
    if file_type.kind == "image":
        data = _checked_image(data, file_type)
    meta = AttachmentMeta(
        id=uuid.uuid4().hex,
        name=label,
        content_type=file_type.content_type,
        size=len(data),
        kind=file_type.kind,
    )
    return meta, data


class AttachmentStore(Protocol):
    def put(self, attachment_id: str, data: bytes, content_type: str) -> None: ...

    def get(self, attachment_id: str) -> bytes | None: ...


class FileAttachmentStore:
    """One file per attachment, named by its random id. For local development."""

    def __init__(self, folder: Path):
        self.folder = folder

    def put(self, attachment_id: str, data: bytes, content_type: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / attachment_id).write_bytes(data)

    def get(self, attachment_id: str) -> bytes | None:
        path = self.folder / attachment_id
        return path.read_bytes() if ATTACHMENT_ID.fullmatch(attachment_id) and path.is_file() else None


class BlobAttachmentStore:
    def __init__(self, account_url: str, container: str, *, container_client: Any = None):
        self.account_url = account_url
        self.container_name = container
        self._client = container_client
        self._lock = threading.Lock()

    def _container(self):
        if self._client is not None:
            return self._client
        with self._lock:
            if self._client is None:
                try:
                    from azure.identity import DefaultAzureCredential
                    from azure.storage.blob import BlobServiceClient

                    credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
                    service = BlobServiceClient(self.account_url, credential=credential)
                    self._client = service.get_container_client(self.container_name)
                except Exception as exc:
                    raise AttachmentStoreUnavailable("The attachment store is not reachable.") from exc
        return self._client

    def put(self, attachment_id: str, data: bytes, content_type: str) -> None:
        try:
            from azure.storage.blob import ContentSettings

            self._container().upload_blob(
                name=attachment_id, data=data, overwrite=False,
                content_settings=ContentSettings(content_type=content_type),
            )
        except AttachmentStoreUnavailable:
            raise
        except Exception as exc:
            log.warning("open questions: attachment upload failed: %s", exc)
            raise AttachmentStoreUnavailable("The attachment could not be saved.") from exc

    def get(self, attachment_id: str) -> bytes | None:
        if not ATTACHMENT_ID.fullmatch(attachment_id):
            return None
        try:
            return self._container().download_blob(attachment_id).readall()
        except AttachmentStoreUnavailable:
            raise
        except Exception as exc:
            if type(exc).__name__ == "ResourceNotFoundError":
                return None
            log.warning("open questions: attachment download failed: %s", exc)
            raise AttachmentStoreUnavailable("The attachment could not be loaded.") from exc


_store: AttachmentStore | None = None
_store_resolved = False
_store_lock = threading.Lock()


def get_attachment_store() -> AttachmentStore | None:
    """The configured store, or None when attachments are switched off."""
    global _store, _store_resolved
    if not _store_resolved:
        with _store_lock:
            if not _store_resolved:
                if settings.question_attachments_account_url:
                    _store = BlobAttachmentStore(
                        settings.question_attachments_account_url, settings.question_attachments_container,
                    )
                elif not settings.cosmos_endpoint:
                    folder = Path(settings.open_question_attachments_dir)
                    _store = FileAttachmentStore(folder if folder.is_absolute() else BACKEND_DIR / folder)
                _store_resolved = True
    return _store


def policy(enabled: bool) -> dict:
    return {
        "enabled": enabled,
        "max_files": MAX_FILES,
        "max_file_mb": MAX_FILE_BYTES // (1024 * 1024),
        "max_total_mb": MAX_TOTAL_BYTES // (1024 * 1024),
        "accept": sorted(_BY_EXTENSION),
        "types": [file_type.label for file_type in FILE_TYPES],
    }
