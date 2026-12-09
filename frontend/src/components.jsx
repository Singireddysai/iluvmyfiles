// These components render the tool picker, upload form, and job details from app state.
import { useRef, useState } from 'react';
import {
  ArrowDownToLine, ArrowRight, ChevronLeft, ChevronRight, CloudUpload,
  File, Files, History, Trash2, X,
} from 'lucide-react';
import { findTool, formatBytes, statusLabels, terminalStates, tools } from './tools.js';

/** Render one shared status style so file rows and history entries describe the same API state. */
function Status({ status }) {
  return <span className={`status status-${status}`}><span aria-hidden="true" />{statusLabels[status]}</span>;
}

/** Expose operational errors as text and announce them for users who rely on a screen reader. */
export function ErrorBanner({ message }) {
  if (!message) return null;
  return <div className="error-banner" role="alert">{message}</div>;
}

/** Give the user one active operation and send tool changes back to the workspace. */
export function ToolPicker({ tool, onSelect, disabled }) {
  /** Bind a single tool's ID to its button while keeping icon and label together. */
  function renderTool(option) {
    const Icon = option.Icon;
    /** Pass the chosen tool to App, which resets the incompatible file selection. */
    function select() {
      onSelect(option);
    }
    return (
      <button
        className="tool-button"
        key={option.id}
        type="button"
        aria-pressed={tool.id === option.id}
        disabled={disabled}
        onClick={select}
      >
        <Icon size={18} aria-hidden="true" />
        <span>{option.name}</span>
        {tool.id === option.id && <ChevronRight className="ml-auto" size={15} aria-hidden="true" />}
      </button>
    );
  }

  return (
    <nav className="panel tools-panel" aria-label="Processing tools">
      <h2>Tools</h2>
      <div className="tool-list">{tools.map(renderTool)}</div>
    </nav>
  );
}

/** Let the form append files from either the keyboard-accessible picker or a drop. */
function DropZone({ tool, onFiles, disabled }) {
  const [dragging, setDragging] = useState(false);
  const input = useRef(null);

  /** Open the native multiple-file picker from a visible, accessible button. */
  function browse() {
    input.current?.click();
  }

  /** Deliver selected files to App and clear the input so the same file can be picked again. */
  function picked(event) {
    onFiles(Array.from(event.target.files));
    event.target.value = '';
  }

  /** Prevent the browser from opening a dragged file and show where to release it. */
  function dragOver(event) {
    event.preventDefault();
    if (!disabled) setDragging(true);
  }

  /** Clear the drop highlight when the pointer leaves the zone and its descendants. */
  function dragLeave(event) {
    if (!event.currentTarget.contains(event.relatedTarget)) setDragging(false);
  }

  /** Forward dropped files through the same validation path as browsed files. */
  function drop(event) {
    event.preventDefault();
    setDragging(false);
    if (!disabled) onFiles(Array.from(event.dataTransfer.files));
  }

  return (
    <div className={`drop-zone${dragging ? ' is-dragging' : ''}`} onDragOver={dragOver} onDragLeave={dragLeave} onDrop={drop}>
      <div className="upload-icon"><CloudUpload size={27} strokeWidth={1.7} aria-hidden="true" /></div>
      <p className="drop-title">Drag and drop files here</p>
      <p className="drop-hints">{tool.formats.join(', ')} · Up to 20 files, 50 MiB each</p>
      <button className="button button-secondary" type="button" onClick={browse} disabled={disabled}>Browse files</button>
      <input
        ref={input}
        type="file"
        aria-label="Choose files"
        accept={tool.formats.join(',')}
        multiple
        hidden
        disabled={disabled}
        onChange={picked}
      />
    </div>
  );
}

/** Show operation-specific settings and send each input's name and value to App. */
function Settings({ tool, fields, onField, disabled }) {
  /** Use one handler for all named inputs so the same settings become multipart fields. */
  function change(event) {
    onField(event.target.name, event.target.value);
  }

  if (tool.id === 'image-resize') {
    return (
      <fieldset className="settings grid grid-cols-2 gap-3" disabled={disabled}>
        <legend>Resize settings</legend>
        <label>Max width (px)<input name="width" type="number" min="1" max="8000" required value={fields.width} onChange={change} /></label>
        <label>Max height (px)<input name="height" type="number" min="1" max="8000" required value={fields.height} onChange={change} /></label>
      </fieldset>
    );
  }
  if (tool.id === 'image-compress') {
    return (
      <fieldset className="settings" disabled={disabled}>
        <legend>Compression settings</legend>
        <label className="quality-setting">
          JPEG and WebP quality
          <span className="flex items-center gap-3">
            <input name="quality" type="range" min="1" max="100" value={fields.quality} onChange={change} />
            <output>{fields.quality}%</output>
          </span>
        </label>
      </fieldset>
    );
  }
  return null;
}

/** Collect one batch for the chosen tool and hand the validated form submission to App. */
export function UploadPanel({ tool, entries, fields, onFiles, onField, onRemove, onSubmit, sending, error }) {
  const Icon = tool.Icon;

  /** Render a selected file with the ID used by App to remove only that entry. */
  function renderEntry(entry) {
    /** Remove this selection locally, before it is sent to the API. */
    function remove() {
      onRemove(entry.id);
    }
    return (
      <li className="file-row" key={entry.id}>
        <File size={18} aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <span className="file-name">{entry.file.name}</span>
          <span className="file-meta">{formatBytes(entry.file.size)}</span>
        </div>
        <button className="icon-button" type="button" aria-label={`Remove ${entry.file.name}`} onClick={remove} disabled={sending}>
          <X size={18} aria-hidden="true" />
        </button>
      </li>
    );
  }

  return (
    <section className="panel upload-panel" aria-labelledby="tool-title">
      <div className="tool-heading">
        <span className="heading-icon"><Icon size={23} strokeWidth={1.8} aria-hidden="true" /></span>
        <div>
          <h2 id="tool-title">{tool.name}</h2>
          <p>{tool.description}</p>
        </div>
      </div>
      <form className="mt-5 space-y-4" onSubmit={onSubmit}>
        <DropZone tool={tool} onFiles={onFiles} disabled={sending} />
        <ErrorBanner message={error} />
        {entries.length > 0 && <ul className="file-list" aria-label="Selected files">{entries.map(renderEntry)}</ul>}
        <Settings tool={tool} fields={fields} onField={onField} disabled={sending} />
        <div className="upload-footer">
          <span className="output-info">Output <strong>{tool.output}</strong></span>
          <button className="button button-primary" type="submit" disabled={sending || entries.length === 0}>
            {sending ? 'Uploading…' : 'Start processing'}
            <ArrowRight size={17} aria-hidden="true" />
          </button>
        </div>
      </form>
    </section>
  );
}

/** Render polled job progress, direct file downloads, and finished-job actions. */
export function Results({ job, loading, error, deleting, onDelete }) {
  /** Show one file's status and link to the result URL once the backend publishes it. */
  function renderResult(file) {
    const size = file.output_bytes === null ? '' : ` → ${formatBytes(file.output_bytes)}`;
    return (
      <li className="file-row result-row" key={file.id}>
        <File size={18} aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <span className="file-name">{file.name}</span>
          <span className="file-meta">{formatBytes(file.input_bytes)}{size}</span>
          {file.message && <span className="file-message">{file.message}</span>}
        </div>
        <Status status={file.status} />
        {file.download_url && (
          <a className="icon-button download-link" href={file.download_url} aria-label={`Download ${file.output_name}`} title={`Download ${file.output_name}`}>
            <ArrowDownToLine size={18} aria-hidden="true" />
          </a>
        )}
      </li>
    );
  }

  if (!job) {
    return (
      <section className="panel results-panel empty-results" aria-label="Results">
        <Files size={23} aria-hidden="true" />
        <div>
          <h2>{loading ? 'Loading job…' : 'Results'}</h2>
          {!loading && <p>Process files or select a job from history to see its results.</p>}
          <ErrorBanner message={error} />
        </div>
      </section>
    );
  }

  const finished = terminalStates.has(job.status);
  const tool = findTool(job.operation);
  return (
    <section className="panel results-panel" aria-labelledby="results-title">
      <div className="results-heading">
        <div>
          <h2 id="results-title">Results</h2>
          <p>{tool?.name} · {job.finished_count} of {job.file_count} finished</p>
        </div>
        <Status status={job.status} />
      </div>
      <ErrorBanner message={error} />
      {!finished && <progress className="job-progress" value={job.finished_count} max={job.file_count} aria-label="Files processed" />}
      {job.message && <p className="job-message">{job.message}</p>}
      <ul className="file-list" aria-label="File results">{job.files.map(renderResult)}</ul>
      {finished && (
        <div className="results-footer">
          <button className="button button-quiet" type="button" onClick={onDelete} disabled={deleting}>
            <Trash2 size={16} aria-hidden="true" />{deleting ? 'Deleting…' : 'Delete job'}
          </button>
          {job.archive_url && <a className="button button-secondary" href={job.archive_url}><ArrowDownToLine size={17} aria-hidden="true" />Download ZIP</a>}
        </div>
      )}
    </section>
  );
}

/** Show recent jobs and hand a selection or page change back to App. */
export function HistoryPanel({ jobs, selected, onSelect, page, onPage, hasMore, loading, error }) {
  /** Associate a history summary with its tool icon, time, and selectable job ID. */
  function renderJob(job) {
    const tool = findTool(job.operation);
    const Icon = tool?.Icon || File;
    const date = new Date(job.created_at);
    const time = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(date);

    /** Tell App which job to fetch for the results panel. */
    function open() {
      onSelect(job.id);
    }

    return (
      <li key={job.id}>
        <button className="history-item" type="button" onClick={open} aria-pressed={selected === job.id}>
          <span className="history-item-title"><Icon size={17} aria-hidden="true" /> <strong>{tool?.name || job.operation}</strong></span>
          <span className="history-meta">{job.file_count} {job.file_count === 1 ? 'file' : 'files'} · <time dateTime={job.created_at}>{time}</time></span>
          <Status status={job.status} />
        </button>
      </li>
    );
  }

  /** Request the previous page without changing the selected job. */
  function previous() {
    onPage(page - 1);
  }

  /** Request older history once the server confirms there are more jobs. */
  function next() {
    onPage(page + 1);
  }

  return (
    <aside className="panel history-panel" aria-labelledby="history-title">
      <h2 id="history-title"><History size={18} strokeWidth={1.8} aria-hidden="true" />Job history</h2>
      <ErrorBanner message={error} />
      {jobs.length > 0 && <ul className="history-list">{jobs.map(renderJob)}</ul>}
      {jobs.length === 0 && !error && (
        <p className="empty-history">{loading ? 'Loading history…' : (page > 0 ? 'No jobs on this page.' : 'Your processing jobs will appear here.')}</p>
      )}
      {(page > 0 || hasMore) && (
        <div className="history-footer">
          <button className="icon-button" type="button" aria-label="Newer jobs" disabled={page === 0 || loading} onClick={previous}><ChevronLeft size={18} aria-hidden="true" /></button>
          <span>Page {page + 1}</span>
          <button className="icon-button" type="button" aria-label="Older jobs" disabled={!hasMore || loading} onClick={next}><ChevronRight size={18} aria-hidden="true" /></button>
        </div>
      )}
    </aside>
  );
}
