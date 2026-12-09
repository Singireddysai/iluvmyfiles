"""Define shared upload limits, operation options, and public REST response types."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_BATCH_BYTES = 250 * 1024 * 1024
MAX_FILES = 20
MAX_ACTIVE_JOBS = 20
MAX_DIMENSION = 8000
DEFAULT_QUALITY = 78
BATCH_ARCHIVE = "results.zip"
TERMINAL_STATES = ("completed", "partial", "failed", "interrupted")


class Operation(StrEnum):
    """Use stable API identifiers to select the same processor in the UI and queue."""

    PDF = "pdf-to-text"
    CSV = "csv-to-excel"
    EXCEL = "excel-to-csv"
    RESIZE = "image-resize"
    COMPRESS = "image-compress"
    AUDIO = "audio-to-text"


class Options(BaseModel):
    """Validate tool-specific settings before the upload is saved and admitted."""

    model_config = ConfigDict(extra="forbid")

    operation: Operation
    width: int | None = Field(default=None, ge=1, le=MAX_DIMENSION)
    height: int | None = Field(default=None, ge=1, le=MAX_DIMENSION)
    quality: int | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="after")
    def match_operation(self) -> "Options":
        """Reject irrelevant or missing settings and pass validated options to the worker."""
        if self.operation == Operation.RESIZE:
            if self.width is None or self.height is None:
                raise ValueError("Enter both a maximum width and a maximum height.")
        elif self.width is not None or self.height is not None:
            raise ValueError("Width and height only apply to image resizing.")
        if self.quality is not None and self.operation != Operation.COMPRESS:
            raise ValueError("Quality only applies to image compression.")
        return self


JobStatus = Literal["queued", "running", "completed", "partial", "failed", "interrupted"]
FileStatus = Literal["queued", "running", "completed", "failed", "interrupted"]


class FileResult(BaseModel):
    """Describe a file row for polling and give the browser a URL after success."""

    id: str
    name: str
    input_bytes: int
    status: FileStatus
    output_name: str | None = None
    output_bytes: int | None = None
    message: str | None = None
    download_url: str | None = None


class JobSummary(BaseModel):
    """Keep history responses small while giving the UI enough data for status and counts."""

    id: str
    operation: Operation
    status: JobStatus
    created_at: datetime
    file_count: int
    finished_count: int
    success_count: int


class JobDetails(JobSummary):
    """Extend a history entry with individual results and the batch download."""

    files: list[FileResult]
    archive_url: str | None = None
    message: str | None = None


class JobAccepted(BaseModel):
    """Return immediately after admission with the ID and polling location."""

    id: str
    status_url: str
