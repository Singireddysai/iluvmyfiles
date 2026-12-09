// The top-level workspace holds the current batch and connects the UI to the REST API.
import { useEffect, useState } from 'react';
import { BookOpen, Files } from 'lucide-react';
import { deleteJob, getHistory, getJob, poll, submitJob } from './api.js';
import { HistoryPanel, Results, ToolPicker, UploadPanel } from './components.jsx';
import { terminalStates, tools } from './tools.js';

const maxFiles = 20;
const maxFileBytes = 50 * 1024 * 1024;
const maxBatchBytes = 250 * 1024 * 1024;
const pageSize = 8;

/** Give each tool its initial settings and omit fields that its API operation does not use. */
function initialFields(tool) {
  if (tool.id === 'image-resize') return { width: '1280', height: '720' };
  if (tool.id === 'image-compress') return { quality: '78' };
  return {};
}

/** Render the local workspace and manage upload, polling, and deletion state across its panels. */
export function App() {
  const [tool, setTool] = useState(tools[0]);
  const [fields, setFields] = useState({});
  const [entries, setEntries] = useState([]);
  const [uploadError, setUploadError] = useState('');
  const [sending, setSending] = useState(false);
  const [selected, setSelected] = useState(null);
  const [job, setJob] = useState(null);
  const [jobError, setJobError] = useState('');
  const [deleting, setDeleting] = useState(false);
  const [history, setHistory] = useState([]);
  const [historyError, setHistoryError] = useState('');
  const [historyLoading, setHistoryLoading] = useState(true);
  const [page, setPage] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [revision, setRevision] = useState(0);

  useEffect(function monitorHistory() {
    // Poll one extra row to detect another page without requiring a count endpoint.
    return poll(
      /* Load the active history page and cancel it when the page changes. */
      (signal) => getHistory(page * pageSize, pageSize + 1, signal),
      function receive(rows) {
        // Keep the extra row out of the rendered list and use it to enable pagination.
        setHistory(rows.slice(0, pageSize));
        setHasMore(rows.length > pageSize);
        setHistoryError('');
        setHistoryLoading(false);
      },
      function failed() {
        // Keep the last known history visible while the next poll reconnects.
        setHistoryError('Job history is temporarily unavailable.');
        setHistoryLoading(false);
      },
      2500,
    );
  }, [page, revision]);

  useEffect(function monitorJob() {
    // Load details for the selected ID and stop polling it once downloads are final.
    if (!selected) return undefined;
    return poll(
      /* Pass the selected job's ID and current abort signal to the API. */
      (signal) => getJob(selected, signal),
      function receive(details) {
        // Display the latest snapshot and refresh history as soon as the job finishes.
        setJob(details);
        setJobError('');
        const finished = terminalStates.has(details.status);
        if (finished) refreshHistory();
        return !finished;
      },
      function failed(error) {
        // A removed job cannot recover; connection failures can on the next poll.
        setJobError(error.message);
        if (error.status === 404) {
          setJob(null);
          return false;
        }
        return true;
      },
      1000,
    );
  }, [selected]);

  /** Restart the history poll after a mutation without discarding its last successful page. */
  function refreshHistory() {
    setRevision(
      /* Use a functional update so rapid completions do not lose a refresh. */
      (value) => value + 1,
    );
  }

  /** Switch operations and clear the current file selection and previous tool's settings. */
  function selectTool(next) {
    if (next.id === tool.id) return;
    setTool(next);
    setFields(initialFields(next));
    setEntries([]);
    setUploadError('');
  }

  /** Check new files before adding them to the batch and show any correction inline. */
  function addFiles(files) {
    if (!files.length) return;
    if (entries.length + files.length > maxFiles) {
      setUploadError('Choose up to 20 files in one batch.');
      return;
    }
    let total = 0;
    for (const entry of entries) total += entry.file.size;
    for (const file of files) {
      const dot = file.name.lastIndexOf('.');
      if (dot <= 0 || !tool.formats.includes(file.name.slice(dot).toLowerCase())) {
        setUploadError(`${file.name} is not supported by ${tool.name}. Choose ${tool.formats.join(', ')}.`);
        return;
      }
      if (file.size > maxFileBytes) {
        setUploadError(`${file.name} exceeds 50 MiB.`);
        return;
      }
      total += file.size;
    }
    if (total > maxBatchBytes) {
      setUploadError('One batch can contain up to 250 MiB of files.');
      return;
    }
    const added = files.map(
      /* A selection gets its own ID so equal filenames are still removable individually. */
      (file) => ({ id: crypto.randomUUID(), file }),
    );
    setEntries([...entries, ...added]);
    setUploadError('');
  }

  /** Drop one local entry and clear stale upload feedback for the remaining files. */
  function removeFile(id) {
    setEntries(entries.filter(
      /* Keep every entry except the button's selected ID. */
      (entry) => entry.id !== id,
    ));
    setUploadError('');
  }

  /** Keep setting values under their API field names so the uploader can send them directly. */
  function changeField(name, value) {
    setFields({ ...fields, [name]: value });
  }

  /** Select a job for polling and clear results from the previous selection. */
  function selectJob(id) {
    if (deleting || selected === id) return;
    setSelected(id);
    setJob(null);
    setJobError('');
  }

  /** Move the history panel to the requested page and let its effect load that page. */
  function changePage(next) {
    if (page === next) return;
    setPage(next);
    setHistory([]);
    setHistoryError('');
    setHistoryLoading(true);
  }

  /** Upload the current form and hand the accepted job ID to the results poller. */
  async function processBatch(event) {
    event.preventDefault();
    if (!entries.length || sending || deleting) return;
    setSending(true);
    setUploadError('');
    try {
      const files = entries.map(
        /* The API receives File objects; UI selection IDs stay in the browser. */
        (entry) => entry.file,
      );
      const accepted = await submitJob(tool.id, fields, files);
      setEntries([]);
      selectJob(accepted.id);
      changePage(0);
      refreshHistory();
    } catch (error) {
      setUploadError(error.message);
    } finally {
      setSending(false);
    }
  }

  /** Confirm irreversible deletion and clear the selected result only after the API succeeds. */
  async function removeJob() {
    if (!job || deleting || sending || !window.confirm('Delete this job and its stored files?')) return;
    setDeleting(true);
    setJobError('');
    try {
      await deleteJob(job.id);
      setSelected(null);
      setJob(null);
      if (history.length === 1 && page > 0) changePage(page - 1);
      refreshHistory();
    } catch (error) {
      setJobError(error.message);
    } finally {
      setDeleting(false);
    }
  }

  return (
    <>
      <header className="site-header">
        <div className="header-inner">
          <div className="brand">
            <span className="brand-icon"><Files size={23} strokeWidth={1.8} aria-hidden="true" /></span>
            <h1>File Processing <span>&amp; Conversion Platform</span></h1>
          </div>
          <a className="button docs-link" href="/docs" target="_blank" rel="noreferrer">
            <BookOpen size={17} aria-hidden="true" /> API docs
          </a>
        </div>
      </header>
      <main className="workspace">
        <ToolPicker tool={tool} onSelect={selectTool} disabled={sending} />
        <div className="min-w-0 space-y-4">
          <UploadPanel
            tool={tool}
            entries={entries}
            fields={fields}
            onFiles={addFiles}
            onField={changeField}
            onRemove={removeFile}
            onSubmit={processBatch}
            sending={sending}
            error={uploadError}
          />
          <Results job={job} loading={Boolean(selected && !job && !jobError)} error={jobError} deleting={deleting} onDelete={removeJob} />
        </div>
        <HistoryPanel
          jobs={history}
          selected={selected}
          onSelect={selectJob}
          page={page}
          onPage={changePage}
          hasMore={hasMore}
          loading={historyLoading}
          error={historyError}
        />
      </main>
    </>
  );
}
