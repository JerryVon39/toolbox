/**
 * api.js — thin fetch/XHR layer around the Flask backend.
 *
 * Contract: docs/API.md. Every successful JSON response is
 * `{ok:true, data:{...}}`; failures are `{ok:false, error:"中文句子", code?}`.
 * All helpers resolve with `data` and reject with ApiError (Chinese message).
 */

export class ApiError extends Error {
  constructor(message, { status = 0, code = "", cause = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    if (cause) this.cause = cause;
  }
}

const NETWORK_MESSAGE = "无法连接后端服务，请确认 app.py 已启动，然后刷新页面。";

function attachMessage(data, envelope) {
  if (data && typeof data === "object" && envelope && envelope.message) {
    try {
      Object.defineProperty(data, "__message", {
        value: String(envelope.message),
        enumerable: false,
        configurable: true,
      });
    } catch { /* frozen data — ignore */ }
  }
  return data;
}

function messageFor(status, payload) {
  if (payload && payload.error) return payload.error;
  if (status === 0) return NETWORK_MESSAGE;
  if (status === 413) return "文件超过 500 MB 上限，请压缩或截取后再试。";
  if (status === 404) return "接口或文件不存在（HTTP 404）。";
  if (status === 405) return "请求方式不被支持（HTTP 405）。";
  return "请求失败（HTTP " + status + "）。请稍后重试。";
}

async function parseBody(response) {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/**
 * Envelope-aware JSON request.
 * Resolves with the envelope's `data`; rejects with ApiError.
 */
export async function requestJSON(path, { method = "GET", body, headers, signal } = {}) {
  const init = { method, headers: { ...(headers || {}) }, signal };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new ApiError(NETWORK_MESSAGE, { code: "network", cause: err });
  }
  const payload = await parseBody(response);
  if (!response.ok || !payload || payload.ok === false) {
    throw new ApiError(messageFor(response.status, payload), {
      status: response.status,
      code: payload && payload.code ? payload.code : "",
    });
  }
  if (!payload || !("data" in payload)) {
    throw new ApiError("后端返回了非标准响应，请检查后端版本。", { status: response.status });
  }
  return attachMessage(payload.data, payload);
}

export function getJSON(path, options = {}) {
  return requestJSON(path, options);
}

export function postJSON(path, body, options = {}) {
  return requestJSON(path, { ...options, method: "POST", body });
}

/**
 * Upload a FormData payload with XHR so upload progress can be reported.
 * onProgress(fraction 0..1, event).
 */
export function uploadXHR(path, formData, { onProgress, onUploaded, signal } = {}) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let settled = false;

    function fail(error) {
      if (settled) return;
      settled = true;
      reject(error);
    }

    function succeed(data, payload) {
      if (settled) return;
      settled = true;
      resolve(attachMessage(data, payload));
    }

    xhr.open("POST", path);
    xhr.responseType = "text";
    if (xhr.upload && typeof onProgress === "function") {
      xhr.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(Math.min(1, event.loaded / event.total), event);
        }
      });
    }
    if (xhr.upload && typeof onUploaded === "function") {
      xhr.upload.addEventListener("load", () => {
        if (!settled) onUploaded();
      });
    }
    xhr.addEventListener("load", () => {
      let payload = null;
      try {
        payload = xhr.responseText ? JSON.parse(xhr.responseText) : null;
      } catch {
        payload = null;
      }
      if (xhr.status >= 200 && xhr.status < 300 && payload && payload.ok !== false) {
        if (payload && "data" in payload) succeed(payload.data, payload);
        else succeed(payload, null);
      } else {
        fail(new ApiError(messageFor(xhr.status, payload), {
          status: xhr.status,
          code: payload && payload.code ? payload.code : "",
        }));
      }
    });
    xhr.addEventListener("error", () =>
      fail(new ApiError(NETWORK_MESSAGE, { code: "network" })));
    xhr.addEventListener("abort", () => {
      if (settled) return;
      settled = true;
      reject(new DOMException("Aborted", "AbortError"));
    });
    if (signal) {
      if (signal.aborted) {
        reject(new DOMException("Aborted", "AbortError"));
        return;
      }
      signal.addEventListener("abort", () => xhr.abort(), { once: true });
    }
    xhr.send(formData);
  });
}

/* ------------------------------------------------------------------ *
 * Capabilities / models
 * ------------------------------------------------------------------ */

let capabilitiesPromise = null;

/** GET /api/capabilities — cached for the page lifetime (retry on failure). */
export function fetchCapabilities() {
  if (!capabilitiesPromise) {
    capabilitiesPromise = getJSON("/api/capabilities").catch((err) => {
      capabilitiesPromise = null;
      throw err;
    });
  }
  return capabilitiesPromise;
}

/** GET /api/models — always fresh (current model can change after a run). */
export function fetchModels() {
  return getJSON("/api/models");
}

/* ------------------------------------------------------------------ *
 * Whisper transcription
 * ------------------------------------------------------------------ */

export function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal && signal.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(() => {
      if (signal) signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    }
    if (signal) signal.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Poll GET /api/transcribe/<id> until the task is done.
 * onUpdate receives the processing payload ({status,stage,progress,...}).
 */
export async function pollTranscribe(taskId, { onUpdate, signal, interval = 900 } = {}) {
  if (!taskId) throw new ApiError("后端没有返回任务编号，无法查询转写进度。");
  const startedAt = Date.now();
  const maxMs = 40 * 60 * 1000;

  for (;;) {
    const data = await getJSON("/api/transcribe/" + encodeURIComponent(taskId), { signal });
    if (!data) throw new ApiError("转写状态响应为空，请重试。");
    if (data.status === "done") {
      if (!data.result) throw new ApiError("转写完成但没有返回结果内容，请重试。");
      return data.result;
    }
    if (typeof onUpdate === "function") onUpdate(data);
    if (Date.now() - startedAt > maxMs) {
      throw new ApiError("转写等待超过 40 分钟，已停止查询。请检查任务是否仍在运行。");
    }
    await sleep(interval, signal);
  }
}

/* ------------------------------------------------------------------ *
 * History
 * ------------------------------------------------------------------ */

/** GET /api/history?limit=N → {items:[…], total}. */
export function fetchHistory(limit = 30) {
  const safe = Math.max(1, Math.min(100, Number(limit) || 30));
  return getJSON("/api/history?limit=" + safe);
}

export function deleteHistoryItem(id) {
  return requestJSON("/api/history/" + encodeURIComponent(id), { method: "DELETE" });
}

export function clearHistory() {
  return requestJSON("/api/history", { method: "DELETE" });
}

/* ------------------------------------------------------------------ *
 * Storage management（输出管理闭环）
 * ------------------------------------------------------------------ */

/** GET /api/storage → 存储统计（fields/categories/history/uploads/total）。 */
export function fetchStorage() {
  return getJSON("/api/storage");
}

/**
 * POST /api/storage/clean {targets:[…]}
 * targets: documents | conversions | transcriptions | media | uploads | history | orphans
 */
export function cleanStorage(targets, orphanIds) {
  const list = Array.isArray(targets) ? targets.filter(Boolean) : [];
  return postJSON("/api/storage/clean", { targets: list, orphan_ids: orphanIds });
}

/** DELETE /api/files/<category>/<name> → {files:[更新后的历史条目或 null]}。 */
export function deleteOutputFile(file) {
  if (!file || !file.category || !file.name) {
    return Promise.reject(new ApiError("该文件缺少分类或文件名，无法删除。"));
  }
  const path =
    "/api/files/" +
    encodeURIComponent(file.category) +
    "/" +
    encodeURIComponent(file.name);
  return requestJSON(path, { method: "DELETE" });
}

/* ------------------------------------------------------------------ *
 * Files
 * ------------------------------------------------------------------ */

/** POST /api/reveal — open the output folder with the file selected. */
export function revealFile(file) {
  if (!file) return Promise.reject(new ApiError("没有可显示的文件。"));
  return postJSON("/api/reveal", {
    url: file.inline_url || file.url || "",
    name: file.name || "",
    category: file.category || "",
  });
}

/* ------------------------------------------------------------------ *
 * Health (used by tests / readiness checks)
 * ------------------------------------------------------------------ */

export function fetchHealth() {
  return getJSON("/api/health");
}
