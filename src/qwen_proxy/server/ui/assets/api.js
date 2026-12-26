// Talks to /ui/api. The session token lives only in this module's memory.

const BASE = "/ui/api";

let token = null;
let sessionPromise = null;
let version = null;
let online = null;
let lastAnswer = null;
const connectionListeners = new Set();

export class ApiError extends Error {
  constructor(message, { status = 0, code = null, type = null, network = false, fields = null } = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.type = type;
    this.network = network;
    this.fields = fields;
  }
}

function setOnline(value) {
  if (value) lastAnswer = new Date();
  if (online === value) return;
  online = value;
  for (const listener of connectionListeners) listener(value);
}

export function onConnection(listener) {
  connectionListeners.add(listener);
}

export function lastAnswerAt() {
  return lastAnswer;
}

export function getVersion() {
  return version;
}

async function send(path, { method = "GET", body, timeout = 15000, signal, shouldSend } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  const forward = () => controller.abort();
  signal?.addEventListener("abort", forward, { once: true });
  const headers = { Accept: "application/json" };
  if (method !== "GET") {
    headers["Content-Type"] = "application/json";
    headers["X-QP-Token"] = await session();
  }
  let response;
  let text;
  try {
    // Recheck after waiting for the session, including a token retry.
    if (shouldSend && !shouldSend()) return;
    response = await fetch(BASE + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
      cache: "no-store",
      credentials: "same-origin",
      referrerPolicy: "no-referrer",
    });
    text = await response.text();
  } catch (error) {
    if (signal?.aborted) throw error;
    setOnline(false);
    const message = controller.signal.aborted ? "qwen-proxy did not answer in time" : "qwen-proxy is not responding";
    throw new ApiError(message, { network: true });
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", forward);
  }
  setOnline(true);
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = null;
    }
  }
  if (!response.ok) {
    const error = data && typeof data.error === "object" ? data.error : null;
    const message = error?.message || (typeof data?.detail === "string" ? data.detail : null) || `HTTP ${response.status}`;
    const fields = error && typeof error.fields === "object" ? error.fields : null;
    throw new ApiError(message, { status: response.status, code: error?.code ?? null, type: error?.type ?? null, fields });
  }
  if (data === null) throw new ApiError("The answer was not JSON", { status: response.status });
  return data;
}

/** The write token. Fetched once; fetched again when the server says it is stale (it restarted). */
export function session(refresh = false) {
  if (refresh) {
    token = null;
    sessionPromise = null;
  }
  if (token) return Promise.resolve(token);
  if (!sessionPromise) {
    sessionPromise = send("/session")
      .then((data) => {
        token = data.token;
        version = data.version ?? null;
        return token;
      })
      .finally(() => {
        sessionPromise = null;
      });
  }
  return sessionPromise;
}

export function get(path, options = {}) {
  return send(path, { ...options, method: "GET" });
}

async function write(method, path, body, options) {
  try {
    return await send(path, { ...options, method, body });
  } catch (error) {
    if (error instanceof ApiError && error.status === 403 && error.code === "bad_ui_token") {
      if (options.retryToken === false) {
        token = null;
        throw error;
      }
      await session(true);
      return send(path, { ...options, method, body });
    }
    throw error;
  }
}

export const post = (path, body = {}, options = {}) => write("POST", path, body, options);
export const put = (path, body = {}, options = {}) => write("PUT", path, body, options);
export const patch = (path, body = {}, options = {}) => write("PATCH", path, body, options);
export const del = (path, body = {}, options = {}) => write("DELETE", path, body, options);

export function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export function seg(value) {
  return encodeURIComponent(value);
}

export const streamUrl = (path) => BASE + path;
