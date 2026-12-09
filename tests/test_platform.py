"""Exercise the REST API and its background workers with temporary local fixtures."""

import io
import time
import zipfile
from threading import Event

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from starlette.datastructures import UploadFile

from backend.app.contracts import TERMINAL_STATES, Operation, Options
from backend.app.jobs import JobStore
from backend.app.main import create_app
from backend.app.processors import RecipeResult, Transcriber


@pytest.fixture
def client(tmp_path):
    """Start a fresh API lifespan around each test and isolate its SQLite and output files."""
    with TestClient(create_app(tmp_path)) as session:
        yield session


def submit(client, operation, files, **options):
    """Upload bytes exactly as the React client does and return the polling URL."""
    response = client.post(
        "/api/jobs",
        data={"operation": operation, **options},
        files=[("files", (name, data)) for name, data in files],
    )
    assert response.status_code == 202, response.text
    assert response.headers["location"] == response.json()["status_url"]
    return response.headers["location"]


def wait_for_job(client, url):
    """Wait for a terminal snapshot so assertions read fully written outputs."""
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        response = client.get(url)
        assert response.status_code == 200
        job = response.json()
        if job["status"] in TERMINAL_STATES:
            return job
        time.sleep(0.025)
    pytest.fail(f"Job did not finish: {url}")


def make_text_pdf():
    """Build a tiny two-page PDF fixture with explicit text streams for order assertions."""
    writer = PdfWriter()
    for phrase in ("First page", "Second page"):
        page = writer.add_blank_page(width=300, height=300)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        contents = DecodedStreamObject()
        contents.set_data(f"BT /F1 16 Tf 20 200 Td ({phrase}) Tj ET".encode("ascii"))
        page.replace_contents(contents)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def make_raster(format_name, **options):
    """Generate an in-memory image or scanned PDF so tests do not need checked-in media."""
    output = io.BytesIO()
    mode = "RGBA" if format_name == "PNG" else "RGB"
    with Image.new(mode, (200, 100), color=(23, 90, 30, 128) if mode == "RGBA" else (23, 90, 30)) as image:
        image.save(output, format=format_name, **options)
    return output.getvalue()


def make_workbook(sheet_names):
    """Return XLSX bytes with one distinctive cell per sheet for export assertions."""
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name in sheet_names:
        workbook.create_sheet(name).append([name, 42])
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def test_pdf_text_and_scan(client):
    """Check page order, an OCR-needed scan, and a ZIP that includes only successful files."""
    url = submit(client, "pdf-to-text", [("text.pdf", make_text_pdf()), ("scan.pdf", make_raster("PDF"))])
    job = wait_for_job(client, url)
    assert job["status"] == "partial"
    text_file, scan = job["files"]
    assert "OCR" in scan["message"]
    assert scan["download_url"] is None
    assert client.get(text_file["download_url"]).text.split() == ["First", "page", "Second", "page"]
    with zipfile.ZipFile(io.BytesIO(client.get(job["archive_url"]).content)) as archive:
        assert archive.namelist() == ["text.txt"]


def test_csv_batch_preserves_text_and_isolates_bad_file(client):
    """Confirm duplicate names are safe and corrupt CSV fails without losing valid XLSX files."""
    content = 'id,literal,quoted\r\n001,=1+1,"A,B"\r\n'.encode()
    url = submit(client, "csv-to-excel", [("same.csv", content), ("SAME.CSV", content), ("broken.csv", b"\xff")])
    job = wait_for_job(client, url)
    assert job["status"] == "partial"
    assert job["success_count"] == 2
    first = client.get(job["files"][0]["download_url"])
    workbook = load_workbook(io.BytesIO(first.content), read_only=True)
    try:
        assert list(workbook.active.values) == [("id", "literal", "quoted"), ("001", "=1+1", "A,B")]
        assert workbook.active["B2"].data_type == "s"
    finally:
        workbook.close()
    with zipfile.ZipFile(io.BytesIO(client.get(job["archive_url"]).content)) as archive:
        assert archive.namelist() == ["same.xlsx", "SAME (2).xlsx"]


@pytest.mark.parametrize("names", [("Sales",), ("Sales", "North")])
def test_excel_exports_each_sheet(client, names):
    """Verify single-sheet Excel downloads as CSV and multi-sheet Excel as a named ZIP."""
    url = submit(client, "excel-to-csv", [("workbook.xlsx", make_workbook(names))])
    job = wait_for_job(client, url)
    assert job["status"] == "completed"
    result = job["files"][0]
    payload = client.get(result["download_url"]).content
    if len(names) == 1:
        assert result["output_name"] == "workbook.csv"
        assert payload.decode("utf-8-sig").splitlines() == ["Sales,42"]
    else:
        assert result["output_name"] == "workbook-sheets.zip"
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            assert archive.namelist() == ["Sales.csv", "North.csv"]
            assert archive.read("North.csv").decode("utf-8-sig").splitlines() == ["North,42"]


def test_resize_keeps_proportions_and_alpha(client):
    """Verify that a transparent PNG fits the target box with its aspect ratio and alpha intact."""
    url = submit(client, "image-resize", [("glass.png", make_raster("PNG"))], width=100, height=100)
    job = wait_for_job(client, url)
    assert job["status"] == "completed"
    result = client.get(job["files"][0]["download_url"])
    with Image.open(io.BytesIO(result.content)) as image:
        assert image.format == "PNG" and image.size == (100, 50)
        assert image.getpixel((50, 25))[-1] == 128


def test_compress_keeps_format_and_reports_size(client):
    """Check that PNG optimization reduces bytes while keeping exact pixels and format."""
    content = make_raster("PNG", compress_level=0)
    url = submit(client, "image-compress", [("glass.png", content)], quality=60)
    job = wait_for_job(client, url)
    assert job["status"] == "completed"
    result = job["files"][0]
    assert result["output_bytes"] < result["input_bytes"] == len(content)
    response = client.get(result["download_url"])
    with Image.open(io.BytesIO(response.content)) as image, Image.open(io.BytesIO(content)) as original:
        assert image.format == original.format
        assert image.tobytes() == original.tobytes()


def test_audio_worker_does_not_delay_general_jobs(client, monkeypatch):
    """Hold a transcription worker open and prove other jobs and health checks still respond."""
    started, release = Event(), Event()

    def blocked_transcription(_transcriber, _source, destination):
        """Stand in for slow local inference and publish TXT when the test releases it."""
        started.set()
        if not release.wait(timeout=15):
            raise RuntimeError("Test did not release the transcription worker.")
        destination.write_text("Audio result", encoding="utf-8")
        return RecipeResult(".txt")

    monkeypatch.setattr(Transcriber, "transcribe", blocked_transcription)
    audio_url = submit(client, "audio-to-text", [("voice.wav", b"fixture")])
    try:
        assert started.wait(timeout=5)
        assert client.get("/api/health").json() == {"status": "ok"}
        assert client.delete(audio_url).status_code == 409
        csv_url = submit(client, "csv-to-excel", [("example.csv", b"a,b\n1,2\n")])
        assert wait_for_job(client, csv_url)["status"] == "completed"
        assert client.get(audio_url).json()["status"] == "running"
    finally:
        release.set()
    audio_job = wait_for_job(client, audio_url)
    assert client.get(audio_job["files"][0]["download_url"]).text == "Audio result"


def test_restart_recovers_completed_and_marks_unfinished(tmp_path):
    """Restart the app and confirm that history, permanent downloads, and deletion still work."""
    with TestClient(create_app(tmp_path)) as original:
        url = submit(original, "csv-to-excel", [("sample.csv", b"1,2\n")])
        job = wait_for_job(original, url)
    store = JobStore(tmp_path)
    upload = UploadFile(io.BytesIO(b"1,2"), filename="unfinished.csv")
    queued = store.stage(Options(operation=Operation.CSV), [upload], ["unfinished.csv"])[0]
    with TestClient(create_app(tmp_path)) as restarted:
        assert restarted.get(job["files"][0]["download_url"]).status_code == 200
        assert restarted.get(f"/api/jobs/{queued.job_id}").json()["files"][0]["status"] == "interrupted"
        assert len(restarted.get("/api/jobs").json()) == 2
        assert restarted.delete(url).status_code == 204
        assert restarted.get(url).status_code == 404
        assert not store.folder(job["id"]).exists()


def test_validation_keeps_bad_requests_out_of_history(client):
    """Reject unsupported upload types and invalid settings at the API boundary."""
    invalid = client.post(
        "/api/jobs", data={"operation": "pdf-to-text"}, files={"files": ("wrong.csv", b"1,2")}
    )
    assert invalid.status_code == 422
    wrong_size = client.post(
        "/api/jobs", data={"operation": "image-resize", "width": 8001, "height": 200},
        files={"files": ("example.png", b"fixture")},
    )
    assert wrong_size.status_code == 422
    oversized = client.post("/api/jobs", headers={
        "content-type": "multipart/form-data; boundary=test",
        "content-length": str(260 * 1024 * 1024),
    })
    assert oversized.status_code == 413
    assert client.get("/api/jobs").json() == []
