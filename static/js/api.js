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

const DESKTOP_ORIGIN = "https://toolbox.invalid";
const desktop = window.location.origin === DESKTOP_ORIGIN;
const NETWORK_MESSAGE = desktop ? "无法连接桌面后端，请重新启动 Toolbox。"
  : "无法连接后端服务，请确认 app.py 已启动，然后刷新页面。";
const UPLOAD_CHUNK = 1024 * 1024;
export const MAX_UPLOAD_BYTES = 500 * 1024 * 1024;
const UPLOAD_LIMIT_MESSAGE = "每次提交的文件合计不能超过 500 MiB，含表单的请求不能超过 501 MiB。";

function checkUpload(form) {
  let total = 0;
  for (const value of form.values()) {
    if (value instanceof Blob) total += value.size;
    if (total > MAX_UPLOAD_BYTES) {
      throw new ApiError(UPLOAD_LIMIT_MESSAGE, { status: 413, code: "file_too_large" });
    }
  }
}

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
  if (status === 413) return UPLOAD_LIMIT_MESSAGE;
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

// Preserve the HTTP status on malformed replies. A 202 with a damaged
// acknowledgement can still represent a job that is running on the server.
function readEnvelope(status, payload) {
  if (status < 200 || status >= 300 || payload?.ok === false) {
    throw new ApiError(messageFor(status, payload), { status, code: payload?.code });
  }
  if (payload?.ok !== true || !Object.hasOwn(payload, "data")) {
    throw new ApiError("后端返回了非标准响应，请检查后端版本。", { status });
  }
  return attachMessage(payload.data, payload);
}

/**
 * Envelope-aware JSON request.
 * Resolves with the envelope's `data`; rejects with ApiError.
 */
export async function requestJSON(path, { method = "GET", body, headers, signal, cache } = {}) {
  const init = { method, headers: { ...(headers || {}) }, signal, cache };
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
  return readEnvelope(response.status, await parseBody(response));
}

export function getJSON(path, options = {}) {
  return requestJSON(path, options);
}

export function postJSON(path, body, options = {}) {
  return requestJSON(path, { ...options, method: "POST", body });
}

async function tryNativeUpload(path, form, key, { signal, onProgress, onUploaded }) {
  const host = window.chrome?.webview;
  if (!host?.postMessageWithAdditionalObjects) return null;
  const files = [];
  let expected = 0;
  const fields = Array.from(form, ([name, value]) => {
    if (!(value instanceof File)) return { name, text: value };
    const index = files.push(value) - 1;
    expected += value.size;
    return { name, index, filename: value.name, mime: value.type, size: value.size };
  });
  if (!files.length) return null;
  signal?.throwIfAborted();

  let acknowledge;
  const onMessage = ({ data }) => {
    if (data?.key !== key) return;
    if (data.kind === "toolbox-upload-registered") acknowledge(data.accepted === true);
    if (data.kind === "toolbox-upload-progress") {
      if (data.done) {
        onProgress?.(1);
        onUploaded?.();
      } else if (expected) {
        onProgress?.(Math.min(0.99, data.bytes / expected));
      }
    }
  };
  const cancel = () => {
    acknowledge(false);
    // Aborting WebView2's fetch alone cannot stop the host's file copy.
    host.postMessage({ kind: "toolbox-upload-cancel", key });
  };
  host.addEventListener("message", onMessage);
  signal?.addEventListener("abort", cancel, { once: true });
  let timer;
  try {
    const accepted = await new Promise((resolve) => {
      acknowledge = resolve;
      timer = setTimeout(cancel, 4000);
      try {
        host.postMessageWithAdditionalObjects({ kind: "toolbox-upload", key, fields }, files);
      } catch {
        resolve(false);
      }
    });
    clearTimeout(timer);
    signal?.throwIfAborted();
    if (!accepted) return null;
    // Keep the response channel open for background jobs. After the pipe's
    // commit frame the caller needs the real task ID to cancel and poll it.
    // A completed preflight upload may already have a temporary file lease.
    // Read its ID so a cancelled or replaced selection can release it.
    const startsTask = path === "/api/transcribe" || path.endsWith("/jobs") || path === "/api/ffmpeg/preflight";
    const response = await fetch(path, {
      method: "POST", signal: startsTask ? undefined : signal, headers: { "X-Toolbox-Native-Upload": key },
    });
    if (response.status === 409 && signal?.aborted) {
      const payload = await parseBody(response.clone());
      if (["native_upload_cancelled", "native_upload_missing"].includes(payload?.code)) {
        throw new DOMException("Upload cancelled", "AbortError");
      }
    }
    return response;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", cancel);
    host.removeEventListener("message", onMessage);
  }
}

export async function fetchMultipart(path, form, { signal, onProgress, onUploaded } = {}) {
  checkUpload(form);
  if (!desktop) return fetch(path, { method: "POST", body: form, signal });

  const key = crypto.randomUUID().replaceAll("-", "");
  try {
    const response = await tryNativeUpload(path, form, key, { signal, onProgress, onUploaded });
    if (response) return response;
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(NETWORK_MESSAGE, { code: "network", cause: error });
  }
  // In-memory files lack a native path. Send these as bounded byte arrays
  // because WebView2 omits file bytes from intercepted multipart requests.
  const staging = "/_toolbox/upload/" + key;
  const boundary = "ToolboxFormBoundary" + key;
  const encoder = new TextEncoder();
  const packet = new Uint8Array(UPLOAD_CHUNK);
  let buffered = 0;
  let sent = 0;
  let expected = 0;
  for (const value of form.values()) expected += value instanceof Blob ? value.size : 0;
  const quote = (value) => value.replace(/[\r\n"\\]/g, (char) =>
    "%" + char.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0"));

  async function flush() {
    // Finish the current bounded PUT before deleting its staging file. An
    // interrupted WebView2 fetch can otherwise write *after* the DELETE.
    signal?.throwIfAborted();
    const response = await fetch(staging, {
      method: "PUT",
      headers: { "Content-Type": "application/octet-stream", "X-Toolbox-Offset": String(sent) },
      body: packet.subarray(0, buffered),
    });
    if (!response.ok) {
      const payload = await parseBody(response);
      throw new ApiError(messageFor(response.status, payload), { status: response.status, code: payload?.code });
    }
    sent += buffered;
    buffered = 0;
    if (expected) onProgress?.(Math.min(0.99, sent / expected));
    signal?.throwIfAborted();
  }

  async function append(bytes) {
    let offset = 0;
    while (offset < bytes.length) {
      signal?.throwIfAborted();
      const count = Math.min(bytes.length - offset, packet.length - buffered);
      packet.set(bytes.subarray(offset, offset + count), buffered);
      buffered += count;
      offset += count;
      if (buffered === packet.length) await flush();
    }
  }

  try {
    for (const [name, value] of form) {
      signal?.throwIfAborted();
      const disposition = "--" + boundary + '\r\nContent-Disposition: form-data; name="' + quote(name) + '"';
      if (value instanceof Blob) {
        const header = disposition + '; filename="' + quote(value.name || "blob") + '"\r\nContent-Type: '
          + (value.type || "application/octet-stream") + "\r\n\r\n";
        await append(encoder.encode(header));
        for (let offset = 0; offset < value.size; offset += UPLOAD_CHUNK) {
          signal?.throwIfAborted();
          const slice = value.slice(offset, offset + UPLOAD_CHUNK);
          await append(new Uint8Array(await slice.arrayBuffer()));
        }
      } else {
        await append(encoder.encode(disposition + "\r\n\r\n" + value.replace(/\r\n|\r|\n/g, "\r\n")));
      }
      await append(encoder.encode("\r\n"));
    }
    await append(encoder.encode("--" + boundary + "--\r\n"));
    if (buffered) await flush();
    onProgress?.(1);
    onUploaded?.();
    const response = await fetch(path, {
      method: "POST", signal,
      headers: {
        "Content-Type": "multipart/form-data; boundary=" + boundary,
        "X-Toolbox-Upload": key,
        "X-Toolbox-Upload-Length": String(sent),
      },
    });
    if (!response.ok) void fetch(staging, { method: "DELETE" }).catch(() => {});
    return response;
  } catch (error) {
    await fetch(staging, { method: "DELETE" }).catch(() => {});
    if (error instanceof ApiError || error.name === "AbortError") throw error;
    throw new ApiError(NETWORK_MESSAGE, { code: "network", cause: error });
  }
}

/**
 * Upload a FormData payload with XHR so upload progress can be reported.
 * onProgress(fraction 0..1, event).
 */
export function uploadXHR(path, formData, { onProgress, onUploaded, signal } = {}) {
  if (desktop) {
    return fetchMultipart(path, formData, { onProgress, onUploaded, signal }).then(async (response) => {
      return readEnvelope(response.status, await parseBody(response));
    });
  }
  return new Promise((resolve, reject) => {
    checkUpload(formData);
    const xhr = new XMLHttpRequest();
    let settled = false;

    function fail(error) {
      if (settled) return;
      settled = true;
      reject(error);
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
      if (settled) return;
      try {
        const data = readEnvelope(xhr.status, payload);
        settled = true;
        resolve(data);
      } catch (error) {
        fail(error);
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
let capabilitiesUntil = 0;

export function fetchCapabilities(refresh = false) {
  if (refresh || !capabilitiesPromise || Date.now() >= capabilitiesUntil) {
    capabilitiesUntil = Date.now() + 60000;
    const pending = getJSON("/api/capabilities" + (refresh ? "?refresh=1" : ""), { cache: "no-store" })
      .then(data => {
        if (pending !== capabilitiesPromise) return capabilitiesPromise;
        window.dispatchEvent(new CustomEvent("toolbox:engines", { detail: data }));
        return data;
      })
      .catch(error => {
        if (pending === capabilitiesPromise) capabilitiesPromise = null;
        throw error;
      });
    capabilitiesPromise = pending;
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
    if (data.status === "cancelled") throw new ApiError("转写已取消", { code: "task_cancelled" });
    if (typeof onUpdate === "function") onUpdate(data);
    if (Date.now() - startedAt > maxMs) {
      throw new ApiError("转写等待超过 40 分钟，已停止查询。请检查任务是否仍在运行。");
    }
    await sleep(interval, signal);
  }
}

export const CONVERSION_JOBS = "/api/ffmpeg/convert/jobs";

export function getConversion(taskId, signal) {
  return getJSON(CONVERSION_JOBS + "/" + encodeURIComponent(taskId), { signal, cache: "no-store" });
}

export function stopConversion(taskId) {
  return requestJSON(CONVERSION_JOBS + "/" + encodeURIComponent(taskId), { method: "DELETE" });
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
  return getJSON("/api/storage", { cache: "no-store" });
}

/**
 * POST /api/storage/clean {targets:[…]}
 * targets: documents | conversions | transcriptions | media | uploads | history | orphans
 */
export const OUTPUT_FILES_DELETED = "toolbox:output-files-deleted";

async function notifyDeletedOutputs(request, selectFiles) {
  const data = await request;
  const files = selectFiles(data);
  if (Array.isArray(files) && files.length) {
    window.dispatchEvent(new CustomEvent(OUTPUT_FILES_DELETED, { detail: files }));
  }
  return data;
}

export function cleanStorage(targets, orphanIds, previewId) {
  const list = Array.isArray(targets) ? targets.filter(Boolean) : [];
  return notifyDeletedOutputs(
    postJSON("/api/storage/clean", { targets: list, orphan_ids: orphanIds, preview_id: previewId }),
    (data) => data.deleted_outputs,
  );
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
  return notifyDeletedOutputs(requestJSON(path, { method: "DELETE" }), () => [file]);
}

/* ------------------------------------------------------------------ *
 * Files
 * ------------------------------------------------------------------ */

/** Package the finished images and return the ZIP's download entry. */
export function archiveImageBatch(tool, files) {
  return postJSON("/api/image/batch-archive", {
    tool,
    files: files.map((file) => ({ name: file.name, source_name: file.batchSourceName })),
  });
}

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
