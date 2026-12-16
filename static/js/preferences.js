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
    if (Object.hasOwn(stored, key)) continue;
    const value = getPreference(key);
    if (value !== undefined) send(key, value, "POST");
  }
}
