"""Convert one saved input at a time and report the output to the background worker."""

import csv
import io
import os
import re
import shutil
import zipfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from xlsxwriter import Workbook

from .contracts import DEFAULT_QUALITY, Operation, Options

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
SUPPORTED_EXTENSIONS = {
    Operation.PDF: {".pdf"},
    Operation.CSV: {".csv"},
    Operation.EXCEL: {".xlsx"},
    Operation.RESIZE: IMAGE_EXTENSIONS,
    Operation.COMPRESS: IMAGE_EXTENSIONS,
    Operation.AUDIO: {".wav", ".mp3", ".m4a", ".flac", ".ogg"},
}
IMAGE_FORMATS = {"JPEG": {".jpg", ".jpeg"}, "PNG": {".png"}, "WEBP": {".webp"}}
MAX_IMAGE_PIXELS = 40_000_000
MAX_WORKBOOK_EXPANDED_BYTES = 150 * 1024 * 1024
MAX_AUDIO_SECONDS = 3600
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_DEVICE_NAME = re.compile(r"^(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])$", re.I)


class ProcessingError(Exception):
    """Carry an actionable message from a converter to a single file's job row."""


@dataclass(frozen=True)
class RecipeResult:
    """Tell the worker which extension to publish and whether to show a result note."""

    suffix: str
    message: str | None = None


def safe_stem(value: str) -> str:
    """Make a Windows-safe display stem for downloads and flat ZIP entries."""
    candidate = INVALID_FILENAME_CHARS.sub("_", value).strip(" .")
    candidate = candidate[:100].rstrip(" .") or "file"
    if WINDOWS_DEVICE_NAME.fullmatch(candidate.split(".", 1)[0].rstrip()):
        return f"_{candidate}"
    return candidate


def unique_name(preferred: str, used: set[str]) -> str:
    """Reserve an archive name without overwriting another entry on Windows."""
    stem, suffix = os.path.splitext(preferred)
    candidate = preferred
    counter = 2
    while candidate.casefold() in used:
        candidate = f"{stem} ({counter}){suffix}"
        counter += 1
    used.add(candidate.casefold())
    return candidate


def extract_pdf(source: Path, destination: Path) -> RecipeResult:
    """Write selectable PDF text in page order and report when a scan needs OCR."""
    has_text = False
    try:
        with source.open("rb") as input_file, destination.open("w", encoding="utf-8") as output:
            pdf = PdfReader(input_file)
            if pdf.is_encrypted:
                raise ProcessingError("This PDF is password-protected. Upload an unlocked copy.")
            for page in pdf.pages:
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    if has_text:
                        output.write("\n\n")
                    output.write(page_text)
                    has_text = True
    except PdfReadError as error:
        raise ProcessingError("This PDF could not be read. Upload a valid PDF.") from error
    if not has_text:
        raise ProcessingError("This PDF has no selectable text. Run OCR on scanned pages first.")
    return RecipeResult(".txt")


def csv_to_excel(source: Path, destination: Path) -> RecipeResult:
    """Stream UTF-8 CSV rows into an XLSX sheet as text so Excel preserves their contents."""
    try:
        with (
            Workbook(destination, {"constant_memory": True, "tmpdir": str(destination.parent)}) as workbook,
            source.open(encoding="utf-8-sig", newline="") as input_file,
        ):
            sheet = workbook.add_worksheet("CSV")
            reader = csv.reader(input_file, strict=True)
            for row_number, row in enumerate(reader):
                if row_number >= 1_048_576 or len(row) > 16_384:
                    raise ProcessingError("This CSV exceeds the Excel worksheet row or column limit.")
                if any(len(value) > 32_767 for value in row):
                    raise ProcessingError("This CSV contains a field longer than Excel's cell limit.")
                for column, value in enumerate(row):
                    sheet.write_string(row_number, column, value)
    except (UnicodeDecodeError, csv.Error) as error:
        raise ProcessingError("This CSV could not be read. Use a comma-delimited UTF-8 CSV.") from error
    except (ValueError, TypeError) as error:
        raise ProcessingError("The CSV contains text that Excel cannot store.") from error
    return RecipeResult(".xlsx")


def write_sheet_csv(sheet, stream) -> None:
    """Stream cached worksheet values into a CSV file or entry in a multi-sheet ZIP."""
    # Some exporters write a stale dimension; infer rows from the sheet XML instead.
    sheet.reset_dimensions()
    writer = csv.writer(stream)
    for row in sheet.iter_rows(values_only=True):
        writer.writerow(row)


def excel_to_csv(source: Path, destination: Path) -> RecipeResult:
    """Export a single sheet directly or give the worker a ZIP containing every sheet."""
    try:
        with zipfile.ZipFile(source) as workbook_zip:
            if sum(entry.file_size for entry in workbook_zip.infolist()) > MAX_WORKBOOK_EXPANDED_BYTES:
                raise ProcessingError("This workbook is too large when unpacked.")
        with closing(load_workbook(source, read_only=True, data_only=True)) as workbook:
            sheets = workbook.worksheets
            if not sheets:
                raise ProcessingError("This workbook has no worksheets to export.")
            if len(sheets) == 1:
                with destination.open("w", encoding="utf-8-sig", newline="") as stream:
                    write_sheet_csv(sheets[0], stream)
                return RecipeResult(".csv")
            names: set[str] = set()
            with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
                for sheet in sheets:
                    filename = unique_name(f"{safe_stem(sheet.title)}.csv", names)
                    with archive.open(filename, "w") as entry:
                        with io.TextIOWrapper(entry, encoding="utf-8-sig", newline="") as stream:
                            write_sheet_csv(sheet, stream)
    except (zipfile.BadZipFile, KeyError) as error:
        raise ProcessingError("This file is not a readable XLSX workbook.") from error
    return RecipeResult(".zip")


def image_to_image(source: Path, destination: Path, options: Options) -> RecipeResult:
    """Apply orientation and resize or compress one still image while preserving its format."""
    try:
        with Image.open(source) as original:
            image_format = original.format
            suffix = source.suffix.lower()
            if suffix not in IMAGE_FORMATS.get(image_format, ()):
                raise ProcessingError("The image content does not match its file extension.")
            if getattr(original, "n_frames", 1) != 1:
                raise ProcessingError("Upload a single-frame JPEG, PNG, or WebP image.")
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise ProcessingError("This image exceeds the 40 megapixel processing limit.")
            with ImageOps.exif_transpose(original) as image:
                if options.operation == Operation.RESIZE:
                    image.thumbnail((options.width, options.height), Image.Resampling.LANCZOS)
                quality = options.quality or DEFAULT_QUALITY
                if options.operation == Operation.RESIZE:
                    quality = 90
                save_options = {"optimize": True} if image_format == "PNG" else {"quality": quality}
                if image_format == "JPEG":
                    save_options["optimize"] = True
                if "icc_profile" in image.info:
                    save_options["icc_profile"] = image.info["icc_profile"]
                image.save(destination, format=image_format, **save_options)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as error:
        raise ProcessingError("This image could not be decoded. Check that it opens normally.") from error
    if options.operation == Operation.COMPRESS and destination.stat().st_size >= source.stat().st_size:
        shutil.copyfile(source, destination)
        return RecipeResult(suffix, "The source was already more compact at these settings.")
    return RecipeResult(suffix)


class Transcriber:
    """Reuse one local model in the dedicated audio worker to limit CPU and memory use."""

    def __init__(self, model_cache: Path):
        """Remember the project-local cache and defer model loading until the first audio job."""
        self.model_cache = model_cache
        self.model = None

    def transcribe(self, source: Path, destination: Path) -> RecipeResult:
        """Check the audio, lazily load the model, and stream speech segments into UTF-8 TXT."""
        import av
        from faster_whisper import WhisperModel
        from huggingface_hub.errors import LocalEntryNotFoundError

        try:
            with av.open(str(source)) as media:
                if not media.streams.audio:
                    raise ProcessingError("No audio track was found in this file.")
                if media.duration and media.duration / av.time_base > MAX_AUDIO_SECONDS:
                    raise ProcessingError("Upload an audio recording of 60 minutes or less.")
        except (av.FFmpegError, OSError) as error:
            raise ProcessingError("This audio file could not be opened. Try exporting it again.") from error

        if self.model is None:
            settings = {
                "device": "cpu",
                "compute_type": "int8",
                "cpu_threads": min(4, max(1, (os.cpu_count() or 2) - 1)),
                "download_root": str(self.model_cache),
            }
            try:
                # Load from disk on later runs so the installed app can transcribe offline.
                try:
                    self.model = WhisperModel("base", local_files_only=True, **settings)
                except LocalEntryNotFoundError:
                    self.model = WhisperModel("base", **settings)
            except Exception as error:
                raise ProcessingError(
                    "The local speech model could not load. Verify internet access for the first download and retry."
                ) from error

        with destination.open("w", encoding="utf-8") as output:
            segments, _ = self.model.transcribe(str(source), vad_filter=True)
            has_text = False
            for segment in segments:
                text = segment.text.strip()
                if text:
                    output.write(f"{text}\n")
                    has_text = True
        if not has_text:
            return RecipeResult(".txt", "No speech was detected.")
        return RecipeResult(".txt")


def process_file(
    source: Path, destination: Path, options: Options, transcriber: Transcriber
) -> RecipeResult:
    """Route the saved file to its converter and return the extension to the job worker."""
    if options.operation == Operation.PDF:
        return extract_pdf(source, destination)
    if options.operation == Operation.CSV:
        return csv_to_excel(source, destination)
    if options.operation == Operation.EXCEL:
        return excel_to_csv(source, destination)
    if options.operation == Operation.AUDIO:
        return transcriber.transcribe(source, destination)
    return image_to_image(source, destination, options)
