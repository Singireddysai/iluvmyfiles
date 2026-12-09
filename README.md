# File Processing & Conversion Platform

A local Windows learning project that pairs React and Tailwind CSS with a FastAPI REST API. Pick a tool, upload one file or a batch, and download the results from the workspace.

## Run on Windows

Prerequisites are Python 3.12 and Node.js 20.17 or newer with npm. Open this project folder in PowerShell and run:

```powershell
.\setup.cmd
.\start.cmd
```

Once the terminal shows that Uvicorn is ready, open the [workspace](http://127.0.0.1:8000) or the [interactive REST docs](http://127.0.0.1:8000/docs). Use Ctrl+C in the terminal to stop the server. A normal stop lets admitted jobs finish.

Setup installs Python and npm dependencies. When the local audio model is missing, its first use downloads the public multilingual Whisper `base` weights into `data/models/`. Transcription uses the laptop CPU and the saved model. Uploaded audio and generated files are stored locally.

## Available tools

| Tool | Input | Output and behavior |
| --- | --- | --- |
| PDF to text | PDF | UTF-8 TXT in page order. Scans with no selectable text report that OCR is needed. |
| CSV to Excel | Comma-delimited UTF-8 CSV | One XLSX sheet. XlsxWriter writes rows without loading the full sheet into memory. Leading zeros and formula-like values are stored as text. |
| Excel to CSV | XLSX | One UTF-8 CSV per worksheet using the workbook’s stored cell values. Multi-sheet workbooks produce a ZIP. Open and save the workbook in Excel before exporting if formulas need fresh cached values. |
| Resize images | Still JPEG, PNG, or WebP | Same format, fitted within the requested width and height. Images retain their proportions and supported transparency. |
| Compress images | Still JPEG, PNG, or WebP | Same format. Quality applies to JPEG and WebP. PNG uses lossless optimization. If the attempted compression is larger, the original is returned with a note. |
| Transcribe audio | WAV, MP3, M4A, FLAC, or OGG | UTF-8 TXT from local speech recognition with automatic language detection. |

Choose one operation and shared settings per batch. Upload up to 20 files, 50 MiB per file, and 250 MiB in total. A batch can finish with both successes and failures. Download any successful file individually or save the batch ZIP.

Jobs and files are saved under `data/`. Delete a finished job in the results panel to remove its stored inputs and outputs. A restart preserves completed results. If the process was stopped abruptly, unfinished jobs are marked **Interrupted** and can be resubmitted.

## Follow one file through the code

Try **CSV to Excel** with a small CSV, then follow the same flow in the source.

1. **Collect the input.** [components.jsx](frontend/src/components.jsx) renders the upload controls. [app.jsx](frontend/src/app.jsx) validates the selection and calls `submitJob` in [api.js](frontend/src/api.js). That function sends `FormData` containing the tool ID, its settings, and each file.
2. **Accept the request.** `submit` in [main.py](backend/app/main.py) checks the limits and options in [contracts.py](backend/app/contracts.py). `JobStore.stage` in [jobs.py](backend/app/jobs.py) saves the inputs and records a queued job in SQLite. The endpoint gives the browser a `202 Accepted` response with a job ID and a status URL. This separates receipt of the upload from the time needed to finish it.
3. **Process the file.** `JobService.enqueue` adds one work item per file. A waiting general worker takes the item and calls `asyncio.to_thread` for the blocking conversion. That frees the event loop to handle uploads and polling. The audio queue has its own worker so the speech model can load and run while general jobs continue.
4. **Publish the outcome.** `process_file` in [processors.py](backend/app/processors.py) sends the input to the appropriate converter. The converter writes to a temporary file and returns its output extension. The worker renames the finished output into place, records success or failure in SQLite, and creates the ZIP when the last file in a batch finishes.
5. **Display and download.** `poll` in [api.js](frontend/src/api.js) waits for the current request to finish before scheduling the next one. It gives `App` fresh job snapshots for the results panel. Each download link points to a separate API route that streams a completed file.

## Try the REST API from PowerShell

Create a small input, submit a job, and keep the returned `status_url` to check its progress.

```powershell
"name,code","Sample,001" | Set-Content -Encoding utf8 example.csv
$server = "http://127.0.0.1:8000"
$job = curl.exe -sS -F "operation=csv-to-excel" -F "files=@example.csv" "$server/api/jobs" | ConvertFrom-Json
$result = Invoke-RestMethod "$server$($job.status_url)"
$result
```

Repeat the `Invoke-RestMethod` line when the status is queued or processing. Once the job is complete, use the file’s returned URL to download it.

```powershell
$url = $result.files[0].download_url
curl.exe -f -o example.xlsx "$server$url"
```

| Method and path | Response |
| --- | --- |
| `POST /api/jobs` | `202` plus job ID and status URL. Repeat `files` for each attachment. |
| `GET /api/jobs?limit=20&offset=0` | Recent job summaries, newest first. |
| `GET /api/jobs/{id}` | Job status, finished counts, per-file messages, and available download URLs. |
| `GET /api/jobs/{id}/files/{file_id}/download` | A completed file. |
| `GET /api/jobs/{id}/download` | A ZIP for a finished batch with at least one successful output. |
| `DELETE /api/jobs/{id}` | `204` after deletion or `409` while the job is active. |
| `GET /api/health` | Quick check that the API is responding. |

## Develop and test

Run `.\start.cmd` to keep the API running. In a second terminal, run `npm.cmd --prefix frontend run dev` for live frontend edits. The Vite server proxies relative API requests to port 8000. `npm.cmd --prefix frontend run build` compiles the UI that FastAPI serves. `npm.cmd --prefix frontend run preview` previews that compiled UI using the same API proxy.

The Python suite generates its own fixtures and tests the converters, REST endpoints, partial batch results, and restart recovery. The concurrency test holds a test transcription open so it can reliably check that the general queue still makes progress.

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\backend\requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

To try the real speech model, choose **Transcribe audio**, upload a short spoken WAV, and check the downloaded TXT against the recording.
