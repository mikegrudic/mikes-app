// Fetch wrappers for the server's JSON API. Failures show a message box (unless quiet) and then throw ApiError.

import { messageBox } from './ui.js';

const BASE = 'api'; // relative, so the app also works when served under a path prefix

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

const shown = new Set(); // messages currently on screen, so a failing poll cannot stack dialogs
const pending = new Set(); // { path, done } for each request not yet answered

function call(method, path, opts) {
  const req = { path };
  req.done = send(method, path, opts).finally(() => pending.delete(req));
  pending.add(req);
  return req.done;
}

async function send(method, path, { body, form, quiet = false } = {}) {
  const init = { method, headers: {} };
  if (form) init.body = form;
  else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers['Content-Type'] = 'application/json';
  }
  let res;
  try {
    res = await fetch(BASE + path, init);
  } catch {
    return fail(new ApiError("Cannot reach the Mike's App server. Is it still running?", 0), quiet);
  }
  if (!res.ok) return fail(new ApiError(await errorText(res), res.status), quiet);
  if (res.status === 204) return null;
  return res.json();
}

async function errorText(res) {
  try {
    const j = await res.json();
    if (typeof j.error === 'string') return j.error;
    // FastAPI's own validation errors arrive as {"detail": [{loc, msg}, ...]}
    if (Array.isArray(j.detail)) return j.detail.map((d) => `${(d.loc || []).slice(1).join('.')}: ${d.msg}`).join('\n');
    if (typeof j.detail === 'string') return j.detail;
  } catch {
    /* not JSON */
  }
  return `${res.status} ${res.statusText}`;
}

function fail(err, quiet) {
  if (!quiet && !shown.has(err.message)) {
    shown.add(err.message);
    messageBox(err.message, { title: 'Error', icon: 'error' }).then(() => shown.delete(err.message));
  }
  throw err;
}

// Paths are relative to /api, e.g. api.get('/meta'). opts: {quiet: true} suppresses the message box.
export const api = {
  get: (path, opts) => call('GET', path, opts),
  post: (path, body = {}, opts) => call('POST', path, { ...opts, body }),
  patch: (path, body, opts) => call('PATCH', path, { ...opts, body }),
  put: (path, body, opts) => call('PUT', path, { ...opts, body }),
  del: (path, opts) => call('DELETE', path, opts),
  // fields: {name: string | Blob | File | [File, ...]}; sent as multipart/form-data
  upload: (path, fields, opts) => {
    const form = new FormData();
    for (const [k, v] of Object.entries(fields)) for (const x of [v].flat()) if (x != null) form.append(k, x);
    return call('POST', path, { ...opts, form });
  },
  url: (path) => BASE + path,
  // Resolves once every request already sent for `path` or a path under it has been answered, failed or not.
  settled: (path) => Promise.allSettled([...pending].filter((r) => r.path === path || r.path.startsWith(path + '/')).map((r) => r.done)),
};
