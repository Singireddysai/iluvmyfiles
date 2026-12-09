"""Coordinate background work, SQLite job state, and files saved on the laptop."""

import asyncio
import logging
import shutil
import sqlite3
import zipfile
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from starlette.datastructures import UploadFile

from .contracts import BATCH_ARCHIVE, MAX_ACTIVE_JOBS, MAX_FILES, TERMINAL_STATES, Operation, Options
from .processors import ProcessingError, Transcriber, process_file, safe_stem, unique_name

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    file_count INTEGER NOT NULL,
    finished_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    has_archive INTEGER NOT NULL DEFAULT 0,
    message TEXT
);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created_at DESC);
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    input_bytes INTEGER NOT NULL,
    status TEXT NOT NULL,
    output_name TEXT,
    output_bytes INTEGER,
    message TEXT
);
CREATE INDEX IF NOT EXISTS files_job ON files(job_id, position);
"""


@dataclass(frozen=True)
class WorkItem:
    """Pass the job ID, file ID, input name, and validated options to a queue consumer."""

    job_id: str
    id: str
    name: str
    options: Options


@dataclass(frozen=True)
class Output:
    """Pass one safely published result back to the database and download handlers."""

    name: str
    size: int
    message: str | None


class JobStore:
    """Keep short, synchronous transactions together so workers can use them in threads."""

    def __init__(self, data_root: Path):
        """Locate the SQLite database and job directories under the configured data root."""
        self.data_root = data_root
        self.files_root = data_root / "jobs"
        self.db_path = data_root / "jobs.sqlite3"

    @contextmanager
    def connection(self):
        """Give each thread its own connection and commit or roll back its transaction."""
        with closing(sqlite3.connect(self.db_path, timeout=10)) as database:
            database.row_factory = sqlite3.Row
            database.execute("PRAGMA foreign_keys = ON")
            with database:
                yield database

    def initialize(self) -> None:
        """Create storage and mark any work left by an earlier process as interrupted."""
        self.files_root.mkdir(parents=True, exist_ok=True)
        with self.connection() as database:
            database.execute("PRAGMA journal_mode = WAL")
            database.executescript(SCHEMA)
            database.execute(
                """UPDATE files SET status = 'interrupted', message = 'Resubmit this file to try again.'
                WHERE status IN ('queued', 'running')"""
            )
            database.execute(
                """UPDATE jobs SET status = 'interrupted', finished_count = file_count,
                message = 'The server stopped before this job finished. Resubmit unfinished files.'
                WHERE status IN ('queued', 'running')"""
            )
            saved_jobs = {row["id"] for row in database.execute("SELECT id FROM jobs")}
        # If a stop occurred between renaming a folder and committing its deletion,
        # SQLite's surviving row tells us to put the folder back.
        for discarded in self.files_root.glob(".delete-*"):
            job_id = discarded.name.removeprefix(".delete-")
            if job_id in saved_jobs and not self.folder(job_id).exists():
                discarded.rename(self.folder(job_id))
        # An upload interrupted before the INSERT may leave an unregistered folder.
        for folder in self.files_root.iterdir():
            if folder.is_dir() and folder.name not in saved_jobs:
                shutil.rmtree(folder, ignore_errors=True)
            elif folder.is_dir():
                for temporary in (folder / "output").glob("*.part"):
                    temporary.unlink(missing_ok=True)

    def folder(self, job_id: str) -> Path:
        """Resolve a server-generated ID to its private input and output directory."""
        return self.files_root / job_id

    def stage(self, options: Options, uploads: list[UploadFile], names: list[str]) -> list[WorkItem]:
        """Copy accepted uploads to UUID paths and commit their job before queueing work."""
        job_id = uuid4().hex
        folder = self.folder(job_id)
        items = [WorkItem(job_id, uuid4().hex, name, options) for name in names]
        try:
            (folder / "input").mkdir(parents=True)
            (folder / "output").mkdir()
            rows = []
            for position, (item, upload) in enumerate(zip(items, uploads, strict=True)):
                source = folder / "input" / f"{item.id}{Path(item.name).suffix.lower()}"
                with source.open("wb") as saved:
                    shutil.copyfileobj(upload.file, saved, length=1024 * 1024)
                rows.append((item.id, job_id, position, item.name, source.stat().st_size, "queued"))
            with self.connection() as database:
                database.execute(
                    """INSERT INTO jobs (id, operation, status, created_at, file_count)
                    VALUES (?, ?, ?, ?, ?)""",
                    (job_id, options.operation, "queued", datetime.now(UTC).isoformat(), len(items)),
                )
                database.executemany(
                    """INSERT INTO files (id, job_id, position, name, input_bytes, status)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                    rows,
                )
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return items

    def list_jobs(self, limit: int, offset: int) -> list[dict]:
        """Return a page of recent job summaries for the history panel."""
        with self.connection() as database:
            return [
                dict(row) for row in database.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                )
            ]

    def detail(self, job_id: str) -> dict | None:
        """Read the job and its file rows from the same snapshot for consistent polling."""
        with self.connection() as database:
            database.execute("BEGIN")
            job = database.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None:
                return None
            result = dict(job)
            result["files"] = [
                dict(row) for row in database.execute(
                    "SELECT * FROM files WHERE job_id = ? ORDER BY position", (job_id,)
                )
            ]
            return result

    def begin_file(self, item: WorkItem) -> None:
        """Publish that the job and its first or next file are in progress."""
        with self.connection() as database:
            database.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (item.job_id,))
            database.execute("UPDATE files SET status = 'running' WHERE id = ?", (item.id,))

    def finish_file(self, item: WorkItem, output: Output | None, error: str | None) -> bool:
        """Record one outcome and elect the last finishing worker to publish the batch."""
        with self.connection() as database:
            database.execute(
                """UPDATE files SET status = ?, output_name = ?, output_bytes = ?, message = ?
                WHERE id = ?""",
                (
                    "completed" if output else "failed",
                    output.name if output else None,
                    output.size if output else None,
                    output.message if output else error,
                    item.id,
                ),
            )
            # The update and count read share a write transaction, so only one worker sees
            # the transition to all files finished.
            database.execute(
                """UPDATE jobs SET finished_count = finished_count + 1, success_count = success_count + ?
                WHERE id = ?""",
                (int(output is not None), item.job_id),
            )
            job = database.execute("SELECT * FROM jobs WHERE id = ?", (item.job_id,)).fetchone()
            return job["finished_count"] == job["file_count"]

    def publish_job(self, job_id: str, status: str, archived: bool, message: str | None) -> None:
        """Expose terminal status and advertise the archive only after it has been written."""
        with self.connection() as database:
            database.execute(
                "UPDATE jobs SET status = ?, has_archive = ?, message = ? WHERE id = ?",
                (status, int(archived), message, job_id),
            )

    def open_result(self, job_id: str, file_id: str | None):
        """Look up the result in SQLite and open it before the browser response starts."""
        with self.connection() as database:
            if file_id is None:
                job = database.execute(
                    "SELECT has_archive FROM jobs WHERE id = ?", (job_id,)
                ).fetchone()
                if job is None or not job["has_archive"]:
                    raise FileNotFoundError(job_id)
                stored_name, download_name = BATCH_ARCHIVE, f"batch-{job_id[:8]}.zip"
            else:
                file_row = database.execute(
                    """SELECT output_name FROM files
                    WHERE id = ? AND job_id = ? AND status = 'completed'""",
                    (file_id, job_id),
                ).fetchone()
                if file_row is None:
                    raise FileNotFoundError(file_id)
                download_name = file_row["output_name"]
                stored_name = f"{file_id}{Path(download_name).suffix}"
        path = self.folder(job_id) / "output" / stored_name
        return path.open("rb"), download_name

    def delete(self, job_id: str) -> bool:
        """Remove a finished job and its files, or reject a deletion while work is active."""
        folder = self.folder(job_id)
        trash = self.files_root / f".delete-{job_id}"
        moved = False
        try:
            with self.connection() as database:
                database.execute("BEGIN IMMEDIATE")
                job = database.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if job is None:
                    return False
                if job["status"] not in TERMINAL_STATES:
                    raise ProcessingError("Wait for this job to finish before deleting it.")
                if folder.is_dir():
                    try:
                        folder.rename(trash)
                    except PermissionError as error:
                        raise ProcessingError("A download is still open. Try deleting the job again shortly.") from error
                    moved = True
                database.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        except Exception:
            if moved:
                trash.rename(folder)
            raise
        if moved:
            shutil.rmtree(trash, ignore_errors=True)
        return True


class JobService:
    """Own the event-loop queues and send blocking storage and conversions to threads."""

    def __init__(self, store: JobStore):
        """Create independent queues so a model download cannot hold up image or PDF jobs."""
        self.store = store
        # Each admitted batch has at most MAX_FILES items, even if all jobs use the same queue.
        self.general: asyncio.Queue[WorkItem] = asyncio.Queue(maxsize=MAX_ACTIVE_JOBS * MAX_FILES)
        self.audio: asyncio.Queue[WorkItem] = asyncio.Queue(maxsize=MAX_ACTIVE_JOBS * MAX_FILES)
        self.upload_slots = asyncio.Semaphore(2)
        self.active_jobs = 0
        self.transcriber = Transcriber(store.data_root / "models")
        self.tasks: list[asyncio.Task] = []

    def reserve_job(self) -> bool:
        """Reserve capacity before reading an upload; this check stays on the event loop."""
        if self.active_jobs >= MAX_ACTIVE_JOBS:
            return False
        self.active_jobs += 1
        return True

    def release_job(self) -> None:
        """Return a reservation when admission fails or the last worker finishes a batch."""
        self.active_jobs -= 1

    def enqueue(self, items: list[WorkItem]) -> None:
        """Queue each file independently so general workers can share a bulk job."""
        queue = self.audio if items[0].options.operation == Operation.AUDIO else self.general
        for item in items:
            queue.put_nowait(item)

    async def start(self) -> None:
        """Recover persistent state before starting two general workers and one audio worker."""
        await asyncio.to_thread(self.store.initialize)
        self.tasks = [
            asyncio.create_task(self.worker(self.general), name="general-1"),
            asyncio.create_task(self.worker(self.general), name="general-2"),
            asyncio.create_task(self.worker(self.audio), name="audio"),
        ]

    async def stop(self) -> None:
        """Let admitted work finish on graceful shutdown, then stop idle queue consumers."""
        await asyncio.gather(self.general.join(), self.audio.join())
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def worker(self, queue: asyncio.Queue[WorkItem]) -> None:
        """Wait for work without polling and run each blocking conversion on a worker thread."""
        while True:
            item = await queue.get()
            try:
                await asyncio.to_thread(self.store.begin_file, item)
                output, error = await asyncio.to_thread(self.convert, item)
                is_last = await asyncio.to_thread(self.store.finish_file, item, output, error)
                if is_last:
                    try:
                        await asyncio.to_thread(self.finalize, item.job_id)
                    finally:
                        self.release_job()
            except Exception:
                logger.exception("Could not persist job %s, file %s", item.job_id, item.id)
            finally:
                queue.task_done()

    def convert(self, item: WorkItem) -> tuple[Output | None, str | None]:
        """Write a temporary result, publish a complete file atomically, or report a per-file error."""
        folder = self.store.folder(item.job_id)
        suffix = Path(item.name).suffix.lower()
        source = folder / "input" / f"{item.id}{suffix}"
        temporary = folder / "output" / f"{item.id}.part"
        try:
            result = process_file(source, temporary, item.options, self.transcriber)
            stem = Path(item.name).stem
            if item.options.operation == Operation.RESIZE:
                stem += "-resized"
            elif item.options.operation == Operation.COMPRESS:
                stem += "-compressed"
            elif item.options.operation == Operation.EXCEL and result.suffix == ".zip":
                stem += "-sheets"
            size = temporary.stat().st_size
            temporary.replace(temporary.with_name(f"{item.id}{result.suffix}"))
            return Output(f"{safe_stem(stem)}{result.suffix}", size, result.message), None
        except ProcessingError as error:
            return None, str(error)
        except Exception:
            logger.exception("Processor failed for job %s, file %s", item.job_id, item.id)
            return None, "This file could not be processed. Check the file format and try again."
        finally:
            temporary.unlink(missing_ok=True)

    def finalize(self, job_id: str) -> None:
        """Build the bulk download and publish the batch outcome from its completed rows."""
        job = self.store.detail(job_id)
        successful = [file for file in job["files"] if file["status"] == "completed"]
        if not successful:
            status = "failed"
        elif len(successful) < job["file_count"]:
            status = "partial"
        else:
            status = "completed"
        archived = False
        message = None
        if successful and job["file_count"] > 1:
            folder = self.store.folder(job_id) / "output"
            temporary = folder / "archive.part"
            names: set[str] = set()
            try:
                with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                    for file in successful:
                        name = file["output_name"]
                        path = folder / f"{file['id']}{Path(name).suffix}"
                        archive.write(path, arcname=unique_name(name, names))
                temporary.replace(folder / BATCH_ARCHIVE)
                archived = True
            except OSError:
                logger.exception("Could not create archive for job %s", job_id)
                message = "The batch ZIP could not be saved. Individual downloads are available."
            finally:
                temporary.unlink(missing_ok=True)
        self.store.publish_job(job_id, status, archived, message)
