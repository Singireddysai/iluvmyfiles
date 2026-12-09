// Keep HTTP details and polling here so React components can work with job data.

/** Parse one REST response for the caller and turn API errors into readable UI feedback. */
async function request(path, options) {
  const response = await fetch(path, options);
  if (response.status === 204) return null;
  const payload = await response.json().catch(
    /* An unreachable API may return HTML. Use the HTTP status as a fallback. */
    () => null,
  );
  if (!response.ok || payload === null) {
    const detail = typeof payload?.detail === 'string' ? payload.detail : '';
    const error = new Error(detail || `The server returned HTTP ${response.status}.`);
    error.status = response.status;
    throw error;
  }
  return payload;
}

/** Send files and options as multipart data and return the new job ID to the workspace. */
export function submitJob(operation, fields, files) {
  const body = new FormData();
  body.set('operation', operation);
  for (const [name, value] of Object.entries(fields)) body.set(name, value);
  for (const file of files) body.append('files', file);
  // The browser sets Content-Type with the correct multipart boundary.
  return request('/api/jobs', { method: 'POST', body });
}

/** Fetch one history page and hand the summaries to the recent jobs panel. */
export function getHistory(offset, limit, signal) {
  return request(`/api/jobs?limit=${limit}&offset=${offset}`, { signal });
}

/** Fetch a job snapshot for progress, results, and the available download URLs. */
export function getJob(id, signal) {
  return request(`/api/jobs/${id}`, { signal });
}

/** Ask FastAPI to remove a finished job, then let the caller refresh history. */
export function deleteJob(id) {
  return request(`/api/jobs/${id}`, { method: 'DELETE' });
}

/** Schedule each poll after the previous request settles and return a React cleanup function. */
export function poll(load, onData, onError, delay) {
  const controller = new AbortController();
  let timer;

  /** Deliver a fresh response and schedule the next check only while the view needs it. */
  async function step() {
    let keepGoing = true;
    try {
      const data = await load(controller.signal);
      if (!controller.signal.aborted) keepGoing = onData(data) !== false;
    } catch (error) {
      if (!controller.signal.aborted) keepGoing = onError(error) !== false;
    }
    if (!controller.signal.aborted && keepGoing) timer = window.setTimeout(step, delay);
  }

  void step();
  return function stop() {
    // Cancel both an in-flight fetch and the next scheduled check when selection changes.
    controller.abort();
    window.clearTimeout(timer);
  };
}
