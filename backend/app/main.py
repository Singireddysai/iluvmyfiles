"""Expose the REST API, manage its lifespan, and serve the built React interface."""

import asyncio
import mimetypes
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, BinaryIO
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Path as ApiPath, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.background import BackgroundTask
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .contracts import (
    MAX_BATCH_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    JobAccepted,
    JobDetails,
    JobSummary,
    Operation,
    Options,
)
from .jobs import JobService, JobStore
from .processors import SUPPORTED_EXTENSIONS, ProcessingError, safe_stem

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA = PROJECT_ROOT / "data"
DEFAULT_FRONTEND = PROJECT_ROOT / "frontend" / "dist"
MAX_BODY_BYTES = MAX_BATCH_BYTES + 256 * 1024
Identifier = Annotated[str, ApiPath(pattern=r"^[a-f0-9]{32}$")]
JOB_FORM = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["operation", "files"],
                    "properties": {
                        "operation": {"type": "string", "enum": [operation.value for operation in Operation]},
                        "files": {
                            "type": "array",
                            "items": {"type": "string", "format": "binary"},
                            "minItems": 1,
                            "maxItems": MAX_FILES,
                        },
                        "width": {"type": "integer", "description": "Maximum width for image resizing"},
                        "height": {"type": "integer", "description": "Maximum height for image resizing"},
                        "quality": {"type": "integer", "description": "JPEG/WebP compression quality, 1–100"},
                    },
                }
            }
        },
    }
}


class BodyTooLarge(MultiPartException):
    """Let the multipart parser clean up partial uploads before the API returns HTTP 413."""


async def bounded_body(request: Request) -> AsyncIterator[bytes]:
    """Count bytes before the multipart parser writes them to its temporary files."""
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise BodyTooLarge("A batch cannot exceed 250 MiB.")
        yield chunk


async def parse_upload(request: Request) -> FormData:
    """Read a bounded multipart form and translate malformed or oversized uploads for the UI."""
    content_type = request.headers.get("content-type", "").lower()
    if not content_type.startswith("multipart/form-data"):
        raise HTTPException(415, "Send files as multipart/form-data.")
    length = request.headers.get("content-length", "")
    if length.isdecimal() and int(length) > MAX_BODY_BYTES:
        raise HTTPException(413, "A batch cannot exceed 250 MiB.")
    parser = MultiPartParser(
        request.headers, bounded_body(request), max_files=MAX_FILES, max_fields=4, max_part_size=4096
    )
    try:
        return await parser.parse()
    except BodyTooLarge as error:
        raise HTTPException(413, error.message) from error
    except MultiPartException as error:
        raise HTTPException(400, error.message) from error


def validate_upload(form: FormData) -> tuple[Options, list[UploadFile], list[str]]:
    """Validate batch settings and names, then pass safe metadata to the staging thread."""
    fields: dict[str, str] = {}
    files: list[UploadFile] = []
    for field, value in form.multi_items():
        if field == "files" and isinstance(value, UploadFile):
            files.append(value)
        elif isinstance(value, str) and field in {"operation", "width", "height", "quality"} and field not in fields:
            fields[field] = value
        else:
            raise HTTPException(422, f"Unexpected or repeated upload field: {field}.")
    try:
        options = Options.model_validate(fields)
    except ValidationError as error:
        issue = error.errors()[0]
        field = issue["loc"][0] if issue["loc"] else "Options"
        raise HTTPException(422, f"{field}: {issue['msg'].removeprefix('Value error, ')}") from error
    if not files:
        raise HTTPException(422, "Choose at least one file.")

    names: list[str] = []
    total_bytes = 0
    supported = SUPPORTED_EXTENSIONS[options.operation]
    for file in files:
        basename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        suffix = Path(basename).suffix.lower()
        if suffix not in supported:
            formats = ", ".join(sorted(supported))
            raise HTTPException(422, f"{basename or 'File'}: choose one of these types: {formats}.")
        if (file.size or 0) > MAX_FILE_BYTES:
            raise HTTPException(413, f"{basename} exceeds 50 MiB.")
        total_bytes += file.size or 0
        names.append(f"{safe_stem(Path(basename).stem)}{suffix}")
    if total_bytes > MAX_BATCH_BYTES:
        raise HTTPException(413, "A batch cannot exceed 250 MiB.")
    return options, files, names


def result_bytes(stream: BinaryIO) -> Iterator[bytes]:
    """Read download chunks in a thread and close the handle even if iteration fails."""
    with stream:
        while chunk := stream.read(256 * 1024):
            yield chunk


def create_app(data_root: Path | None = None, frontend: Path | None = None) -> FastAPI:
    """Assemble one local app; tests can supply isolated storage and a frontend directory."""
    data_root = data_root or Path(os.environ.get("FILE_PLATFORM_DATA", DEFAULT_DATA))
    frontend = frontend or DEFAULT_FRONTEND
    store = JobStore(data_root)
    queue = JobService(store)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Recover job state and start workers before requests, then drain work at shutdown."""
        await queue.start()
        try:
            yield
        finally:
            await queue.stop()

    app = FastAPI(
        title="File Processing & Conversion Platform",
        version="1.0.0",
        description="Submit a local batch, poll its job, then download completed results.",
        lifespan=lifespan,
    )

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        """Give local smoke checks a quick response independent of slow file conversions."""
        return {"status": "ok"}

    @app.post("/api/jobs", response_model=JobAccepted, status_code=202, openapi_extra=JOB_FORM)
    async def submit(request: Request, response: Response) -> JobAccepted:
        """Save a validated upload, hand its files to the queue, and return a polling URL."""
        if not queue.reserve_job():
            raise HTTPException(429, "The processing queue is full. Try again shortly.")
        admitted = False
        try:
            async with queue.upload_slots:
                form = await parse_upload(request)
                try:
                    options, files, names = validate_upload(form)
                    items = await asyncio.to_thread(store.stage, options, files, names)
                finally:
                    await form.close()
                queue.enqueue(items)
                admitted = True
        finally:
            if not admitted:
                queue.release_job()
        job_id = items[0].job_id
        url = f"/api/jobs/{job_id}"
        response.headers["Location"] = url
        return JobAccepted(id=job_id, status_url=url)

    @app.get("/api/jobs", response_model=list[JobSummary])
    async def history(
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        """Page through recent entries for the job history panel."""
        return await asyncio.to_thread(store.list_jobs, limit, offset)

    @app.get("/api/jobs/{job_id}", response_model=JobDetails)
    async def detail(job_id: Identifier):
        """Serve fresh counts and only advertise downloads whose files are published."""
        job = await asyncio.to_thread(store.detail, job_id)
        if job is None:
            raise HTTPException(404, "Job not found.")
        base = f"/api/jobs/{job_id}"
        job["archive_url"] = f"{base}/download" if job["has_archive"] else None
        for file in job["files"]:
            if file["status"] == "completed":
                file["download_url"] = f"{base}/files/{file['id']}/download"
        return job

    async def download(job_id: str, file_id: str | None) -> StreamingResponse:
        """Share one download path for results and ZIPs and preserve the filename in the browser."""
        try:
            stream, name = await asyncio.to_thread(store.open_result, job_id, file_id)
        except FileNotFoundError as error:
            raise HTTPException(404, "Download not found or not ready.") from error
        return StreamingResponse(
            result_bytes(stream),
            media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
                "Content-Length": str(os.fstat(stream.fileno()).st_size),
                "X-Content-Type-Options": "nosniff",
            },
            background=BackgroundTask(stream.close),
        )

    @app.get("/api/jobs/{job_id}/files/{file_id}/download", response_class=StreamingResponse)
    async def file_download(job_id: Identifier, file_id: Identifier):
        """Send the completed output for one file in the current job."""
        return await download(job_id, file_id)

    @app.get("/api/jobs/{job_id}/download", response_class=StreamingResponse)
    async def archive_download(job_id: Identifier):
        """Send the batch archive once all files have reached a terminal state."""
        return await download(job_id, None)

    @app.delete("/api/jobs/{job_id}", status_code=204, response_class=Response)
    async def delete_job(job_id: Identifier):
        """Delete an eligible job and let the UI remove it from history after confirmation."""
        try:
            deleted = await asyncio.to_thread(store.delete, job_id)
        except ProcessingError as error:
            raise HTTPException(409, str(error)) from error
        if not deleted:
            raise HTTPException(404, "Job not found.")
        return Response(status_code=204)

    if (frontend / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    async def index():
        """Serve the built page from the same origin as the API for ordinary local use."""
        page = frontend / "index.html"
        if not page.is_file():
            raise HTTPException(503, "The frontend has not been built. Run setup.cmd first.")
        return FileResponse(page)

    return app
