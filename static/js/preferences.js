const desktop = location.origin === "https://toolbox.invalid";
const PREFIX = "toolbox.";
const stored = JSON.parse(document.getElementById("workbenchPreferences")?.textContent || "{}");
const writes = new Map();

export function getPreference(key) {
  if (desktop) return stored[key];
  try {
    const raw = localStorage.getItem(PREFIX + key);
    if (raw !== null) return key === "theme" ? raw : JSON.parse(raw);
  } catch { /* The data-directory preferences also work with storage disabled. */ }
  return stored[key];
}

function send(key, value, method) {
  const body = JSON.stringify({ value });
  const previous = writes.get(key) || Promise.resolve();
  const next = previous.then(() => fetch("/api/preferences/" + encodeURIComponent(key), {
    method,
    headers: { "Content-Type": "application/json" },
    body,
    keepalive: body.length < 12000,
  })).catch(() => { /* Keep the browser copy when the backend is unavailable. */ });
  writes.set(key, next);
  next.then(() => {
    if (writes.get(key) === next) writes.delete(key);
  });
}

export function savePreference(key, value) {
  stored[key] = value;
  try {
    if (!desktop) localStorage.setItem(PREFIX + key, key === "theme" ? value : JSON.stringify(value));
  } catch { /* The data-directory copy is independent of browser storage. */ }
  send(key, value, "PUT");
}

export function migratePreferences(toolIds) {
  for (const key of ["theme", "favorites", ...toolIds.map(id => "params." + id)]) {
    if (key === "params.qrcode" || key === "params.markdown") continue;
    if (Object.hasOwn(stored, key)) continue;
    const value = getPreference(key);
    if (value !== undefined) send(key, value, "POST");
  }
}

// Read legacy copies only on their own tool page, without migrating content.
export function draftPreferences(key) {
  let browser;
  try { if (!desktop) browser = JSON.parse(localStorage.getItem(PREFIX + key)); }
  catch { /* storage disabled */ }
  return { saved: stored[key], browser };
}

export async function writeDraft(key, value) {
  const body = JSON.stringify({ value, revision: stored[key]?.revision });
  const size = new Blob([body]).size;
  if (size > 192 * 1024) throw new Error("正文超过偏好保存上限，本次更改未保存。请缩短正文或另行复制。");
  const response = await fetch("/api/preferences/" + encodeURIComponent(key), {
    method: "PUT", headers: { "Content-Type": "application/json" }, body, keepalive: size < 60000,
  });
  const result = await response.json();
  if (!response.ok || !result.ok) throw new Error(result.error || "写入本机偏好失败，请重试。");
  stored[key] = { ...value, revision: result.data.revision };
  if (!desktop) {
    try { localStorage.removeItem(PREFIX + key); }
    catch { throw new Error("已更新本机偏好，浏览器存储不可用，无法确认旧稿已清除。"); }
  }
}
