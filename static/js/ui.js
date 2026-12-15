/**
 * ui.js — DOM helpers, inline SVG icon set, formatting, toasts and overlay
 * (focus trap / Esc / scrim / aria-hidden) management.
 *
 * No frameworks, no build step, no remote resources.
 */

/* ------------------------------------------------------------------ *
 * Inline SVG icon set (stroke 1.6, 24x24, currentColor, round caps)
 * ------------------------------------------------------------------ */

export const ICONS = {
  mic:
    '<path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3Z"/>' +
    '<path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v3M9 21h6"/>',
  shuffle:
    '<path d="M3 7h4l10 10h4"/><path d="M3 17h4L17 7h4"/>' +
    '<path d="M18 4l3 3-3 3"/><path d="M18 14l3 3-3 3"/>',
  scissors:
    '<circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/>' +
    '<path d="M8.2 7.6 20 17M20 7 8.2 16.4"/>',
  gauge:
    '<path d="M5 17a8 8 0 1 1 14 0"/><path d="M12 14l4.2-4.2"/>' +
    '<circle cx="12" cy="14" r="1.2"/>',
  film:
    '<rect x="3" y="4" width="18" height="16" rx="2"/>' +
    '<path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
  frames:
    '<rect x="3.5" y="4" width="11" height="9" rx="1.5"/>' +
    '<rect x="9.5" y="10" width="11" height="9" rx="1.5"/>',
  captions:
    '<rect x="3" y="5" width="18" height="14" rx="2"/>' +
    '<path d="M6.5 10h11M6.5 14h7"/>',
  "file-text":
    '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/>' +
    '<path d="M14 3v5h5M9 13h6M9 17h6"/>',
  scan:
    '<path d="M4 8V5a1 1 0 0 1 1-1h3M20 8V5a1 1 0 0 0-1-1h-3M4 16v3a1 1 0 0 0 1 1h3' +
    'M20 16v3a1 1 0 0 1-1 1h-3"/><path d="M3.5 12h17"/>',
  merge:
    '<path d="M6 3v5a4 4 0 0 0 4 4h9"/><path d="M6 21v-5a4 4 0 0 1 4-4h9"/>' +
    '<path d="M15 5.5 19 9l-4 3.5"/>',
  split:
    '<path d="M6 3v5a4 4 0 0 0 4 4h8"/><path d="M6 21v-5a4 4 0 0 1 4-4h8"/>' +
    '<path d="M15 5.5 19 9l-4 3.5"/>',
  extract:
    '<path d="M12 3v10"/><path d="M8.5 9.5 12 13l3.5-3.5"/>' +
    '<path d="M5 16v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3"/>',
  compress:
    '<path d="M4 5v4h4M20 5v4h-4M4 19v-4h4M20 19v-4h-4"/>' +
    '<path d="M8.5 8.5 12 12M15.5 8.5 12 12M8.5 15.5 12 12M15.5 15.5 12 12"/>',
  image:
    '<rect x="3" y="4" width="18" height="16" rx="2"/>' +
    '<circle cx="8.5" cy="9.5" r="1.5"/><path d="M21 16l-5-5-9 9"/>',
  resize:
    '<rect x="3" y="3" width="11" height="11" rx="1.5"/>' +
    '<path d="M14 21h7v-7M21 21l-7-7M3 21l7-7"/>',
  "image-pdf":
    '<rect x="3" y="4" width="18" height="16" rx="2"/>' +
    '<path d="M7 10h3M7 14h7"/>' +
    '<circle cx="16.5" cy="9.5" r="1.5"/><path d="M21 16.5 17 13l-9 7"/>',
  encoding:
    '<path d="M3 6h8M7 3v3M5 6c.5 4 3 7 6 8.5"/>' +
    '<path d="M12 20l3.6-9L19 20M13.6 17.2h4"/>',
  table:
    '<rect x="3" y="4" width="18" height="16" rx="2"/>' +
    '<path d="M3 10h18M9 4v16M15 4v16"/>',
  braces:
    '<path d="M8.5 4C6.5 4 6.5 5.8 6.5 8s0 2.6-2.5 4c2.5 1.4 2.5 1.8 2.5 4s0 4 2 4"/>' +
    '<path d="M15.5 4c2 0 2 1.8 2 4s0 2.6 2.5 4c-2.5 1.4-2.5 1.8-2.5 4s0 4-2 4"/>',
  qr:
    '<rect x="3" y="3" width="7" height="7" rx="1"/>' +
    '<rect x="14" y="3" width="7" height="7" rx="1"/>' +
    '<rect x="3" y="14" width="7" height="7" rx="1"/>' +
    '<path d="M14 14h3v3h-3zM20.5 14H21M14 20.5V21M18 18h3v3h-3z"/>',
  shield:
    '<path d="M12 3l7 3v6c0 4-3 7-7 9-4-2-7-5-7-9V6Z"/>' +
    '<path d="M8.8 12.2 11 14.4l4.2-4.4"/>',
  markdown:
    '<rect x="3" y="5" width="18" height="14" rx="2"/>' +
    '<path d="M7 15V9l2.5 2.5L12 9v6M16.5 9v4.5M14.5 12l2 2.2 2-2.2"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.3-4.3"/>',
  history:
    '<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1"/><path d="M3.5 4v5h5"/>' +
    '<path d="M12 8v4.3l2.8 1.9"/>',
  sun:
    '<circle cx="12" cy="12" r="4"/>' +
    '<path d="M12 2.5v2M12 19.5v2M4.3 4.3l1.4 1.4M18.3 18.3l1.4 1.4' +
    'M2.5 12h2M19.5 12h2M4.3 19.7l1.4-1.4M18.3 5.7l1.4-1.4"/>',
  moon: '<path d="M20.2 14.2A8.3 8.3 0 0 1 9.8 3.8a8.5 8.5 0 1 0 10.4 10.4Z"/>',
  folder:
    '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
  download:
    '<path d="M12 3v11"/><path d="M8 10.5 12 14.5l4-4"/>' +
    '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2"/>',
  upload:
    '<path d="M12 16V4"/><path d="M8 8l4-4 4 4"/>' +
    '<path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  copy:
    '<rect x="9" y="9" width="11" height="11" rx="2"/>' +
    '<path d="M5.5 15V6a2 2 0 0 1 2-2H16"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  check: '<path d="M4.5 12.5 9.5 17.5 19.5 6.5"/>',
  alert:
    '<path d="M12 3.5 21 20H3Z"/><path d="M12 9.5v4.5M12 17h.01"/>',
  info:
    '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  "arrow-right": '<path d="M4 12h15"/><path d="M13 6l6 6-6 6"/>',
  trash:
    '<path d="M4 7h16M10 11v6M14 11v6"/>' +
    '<path d="M6 7l.9 12a2 2 0 0 0 2 1.9h6.2a2 2 0 0 0 2-1.9L18 7"/>' +
    '<path d="M9 7V4.5h6V7"/>',
  file:
    '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/>' +
    '<path d="M14 3v5h5"/>',
  refresh:
    '<path d="M20 11a8 8 0 1 0-2.3 6.4"/><path d="M20 4.5V11h-6.5"/>',
  audio:
    '<path d="M3.5 12v1.5M7 8.5v7M10.5 5.5v13M14 9.5v5M17.5 11.5v2M21 12v.5"/>',
  list:
    '<path d="M8.5 6h12M8.5 12h12M8.5 18h12"/>' +
    '<path d="M3.6 6h.01M3.6 12h.01M3.6 18h.01"/>',
  drive:
    '<rect x="3" y="5" width="18" height="14" rx="2"/>' +
    '<path d="M3 13.5h18"/>' +
    '<path d="M7 16.6h1.6M11 16.6h1.6"/>',
};

const SVG_ATTRS =
  'viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" ' +
  'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"';

/** Create an inline SVG icon element. */
export function iconEl(name, size = 18, className = "") {
  const body = ICONS[name] || ICONS.file;
  const tpl = document.createElement("template");
  tpl.innerHTML =
    '<svg class="' + className + '" width="' + size + '" height="' + size + '" ' +
    SVG_ATTRS + ">" + body + "</svg>";
  return tpl.content.firstElementChild;
}

/** Fill all [data-icon] slots under root with their inline SVG. */
export function hydrateIcons(root = document) {
  root.querySelectorAll("[data-icon]").forEach((slot) => {
    if (slot.querySelector("svg")) return;
    const name = slot.getAttribute("data-icon");
    const size = Number(slot.getAttribute("data-icon-size")) || 18;
    slot.replaceChildren(iconEl(name, size));
  });
}

/** Replace the SVG inside one existing [data-icon] slot (theme toggle etc). */
export function setIcon(slot, name, size = 18) {
  if (!slot) return;
  slot.replaceChildren(iconEl(name, size));
}

const KIND_ICONS = {
  image: "image",
  audio: "audio",
  video: "film",
  document: "file-text",
  archive: "compress",
  text: "file-text",
  other: "file",
};

/** Pick the icon name for a file / history item. */
export function iconForFile(file) {
  if (!file) return "file";
  if (file.kind && KIND_ICONS[file.kind]) return KIND_ICONS[file.kind];
  return "file";
}

/* ------------------------------------------------------------------ *
 * Tiny hyperscript
 * ------------------------------------------------------------------ */

function appendChildren(node, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false || child === true) continue;
    node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

/**
 * h("div", { class: "x", onClick: fn }, child, "text")
 * Attributes are set with setAttribute; "text"/"html"/"dataset"/"style"
 * object and on* handlers are special-cased.
 */
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class" || key === "className") {
        el.className = value;
      } else if (key === "dataset") {
        for (const [k, v] of Object.entries(value)) if (v !== null && v !== undefined) el.dataset[k] = String(v);
      } else if (key === "style" && typeof value === "object") {
        for (const [k, v] of Object.entries(value)) el.style.setProperty(k, String(v));
      } else if (key === "on" && typeof value === "object") {
        for (const [evt, fn] of Object.entries(value)) el.addEventListener(evt, fn);
      } else if (key.startsWith("on") && typeof value === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (key === "html") {
        el.innerHTML = value;
      } else if (key === "text") {
        el.textContent = value;
      } else if (key === "value") {
        el.setAttribute("value", value);
        try { el.value = value; } catch { /* noop */ }
      } else if (key === "readonly") {
        el.readOnly = Boolean(value);
      } else if (key === "checked" || key === "selected" || key === "disabled" || key === "hidden" ||
                 key === "multiple" || key === "required") {
        el[key] = Boolean(value);
      } else {
        el.setAttribute(key, value === true ? "" : String(value));
      }
    }
  }
  appendChildren(el, children);
  return el;
}

/** Alias for h(), exposed per the module contract. */
export const el = h;

/** Remove all children. */
export function clear(node) {
  if (node) node.replaceChildren();
}

/** Create a text node wrapper (helper for ternaries). */
export function t(text) {
  return document.createTextNode(text);
}

/* ------------------------------------------------------------------ *
 * Feedback: spinner / toast / status line / top progress rail
 * ------------------------------------------------------------------ */

export function spinner(size = 16) {
  return h("span", { class: "spinner", "aria-hidden": "true", style: { width: size + "px", height: size + "px" } });
}

/**
 * Show a toast in #toasts. type: "ok" | "error" | "info".
 * Max 3 visible; errors stay 7s, the rest 4s.
 */
export function toast(message, { type = "info", duration } = {}) {
  const container = document.getElementById("toasts");
  if (!container) return () => {};
  const kind = type === "ok" ? "ok" : type === "error" ? "error" : "info";
  const iconName = kind === "ok" ? "check" : kind === "error" ? "alert" : "info";
  let timer = 0;

  const elToRemove = h(
    "div",
    { class: "toast is-" + kind, role: kind === "error" ? "alert" : "status" },
    h("span", { class: "toast-icon", "aria-hidden": "true" }, iconEl(iconName, 16)),
    h("span", { class: "toast-msg" }, String(message)),
    h("button",
      {
        class: "toast-close",
        type: "button",
        "aria-label": "关闭通知",
        onClick: () => remove(),
      },
      iconEl("x", 14))
  );

  function remove() {
    if (timer) clearTimeout(timer);
    if (elToRemove.isConnected) elToRemove.remove();
  }

  container.appendChild(elToRemove);
  while (container.children.length > 3) container.firstElementChild.remove();
  timer = window.setTimeout(remove, duration ?? (kind === "error" ? 7000 : 4000));
  return remove;
}

/** Update a .status-line element. state: "ok" | "error" | "busy" | "" */
export function setStatusLine(node, message, state = "") {
  if (!node) return;
  if (!message) {
    node.hidden = true;
    node.textContent = "";
    node.className = "status-line";
    return;
  }
  node.hidden = false;
  node.textContent = message;
  node.className = "status-line" + (state ? " is-" + state : "");
}

/** Toggle the global top progress rail (indeterminate). */
export function setGlobalProgress(active) {
  const rail = document.getElementById("globalProgress");
  if (!rail) return;
  rail.hidden = !active;
  rail.classList.toggle("is-active", Boolean(active));
}

/** Screen-reader live announcement. */
export function announce(message) {
  const live = document.getElementById("srLive");
  if (!live) return;
  live.textContent = "";
  window.setTimeout(() => { live.textContent = String(message || ""); }, 30);
}

/* ------------------------------------------------------------------ *
 * Formatting
 * ------------------------------------------------------------------ */

/** 1024-based bytes: "861 B", "84.2 KB", "1.2 MB", "3.4 GB". */
export function fmtBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return "—";
  if (n < 1024) return Math.round(n) + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
}

/** Seconds → "0.8s" / "18.4s" / "1 分 20 秒". */
export function fmtSeconds(seconds) {
  const s = Number(seconds);
  if (!Number.isFinite(s) || s < 0) return "—";
  if (s < 1) return Math.max(1, Math.round(s * 1000)) + " ms";
  if (s < 60) return s.toFixed(1) + "s";
  const m = Math.floor(s / 60);
  const rest = Math.round(s % 60);
  return m + " 分 " + rest + " 秒";
}

function pad2(n) {
  return (n < 10 ? "0" : "") + n;
}

/** ISO timestamp → "今天 14:32" / "昨天 14:32" / "10月18日 14:32" / "2025年1月2日 09:05". */
export function fmtDate(iso) {
  const date = iso instanceof Date ? iso : new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const diffDays = Math.floor((startOfToday - new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()) / 86400000);
  const hm = pad2(date.getHours()) + ":" + pad2(date.getMinutes());
  if (diffDays === 0) return "今天 " + hm;
  if (diffDays === 1) return "昨天 " + hm;
  if (date.getFullYear() === now.getFullYear()) {
    return (date.getMonth() + 1) + "月" + date.getDate() + "日 " + hm;
  }
  return date.getFullYear() + "年" + (date.getMonth() + 1) + "月" + date.getDate() + "日 " + hm;
}

/** Seconds → "HH:MM:SS.cc" (transcript segment timestamps). */
export function fmtTimestamp(seconds) {
  const s = Math.max(0, Number(seconds) || 0);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  const cs = Math.floor((s % 1) * 100);
  return pad2(h) + ":" + pad2(m) + ":" + pad2(sec) + "." + pad2(cs);
}

/** Seconds → SRT timestamp "HH:MM:SS,mmm". */
export function fmtSrtTimestamp(seconds) {
  const s = Math.max(0, Number(seconds) || 0);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = Math.floor(s % 60);
  const ms = Math.floor((s % 1) * 1000);
  return pad2(h) + ":" + pad2(m) + ":" + pad2(sec) + "," + String(ms).padStart(3, "0");
}

/** "photo.PNG" → "PNG" */
export function extOf(name) {
  const clean = String(name || "");
  const i = clean.lastIndexOf(".");
  return i > -1 ? clean.slice(i + 1).toUpperCase() : "";
}

/** "photo.png" → "photo" */
export function stemOf(name) {
  const clean = String(name || "");
  const i = clean.lastIndexOf(".");
  return i > 0 ? clean.slice(0, i) : clean;
}

/** Human path label for a result file: output/documents/name.ext */
export function pathLabel(file) {
  if (!file) return "";
  return "output/" + (file.category || "") + "/" + file.name;
}

/* ------------------------------------------------------------------ *
 * Clipboard / downloads
 * ------------------------------------------------------------------ */

export async function copyText(text) {
  const value = String(text ?? "");
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch { /* fall through to legacy path */ }
  }
  const area = h("textarea", {
    readonly: true,
    style: {
      position: "fixed",
      top: "-1000px",
      left: "0",
      opacity: "0",
    },
  });
  area.value = value;
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  area.remove();
  if (!ok) throw new Error("复制失败：浏览器拒绝了剪贴板访问，请手动选择文本复制。");
  return true;
}

export async function copyWithToast(text, okMessage = "已复制") {
  try {
    await copyText(text);
    toast(okMessage, { type: "ok" });
  } catch (err) {
    toast(err.message || "复制失败", { type: "error" });
  }
}

/** Trigger a client-side file download from text content. */
export function downloadText(content, filename, mime = "text/plain") {
  const blob = new Blob([content], { type: mime + ";charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = h("a", { href: url, download: filename, style: { display: "none" } });
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function downloadSrt(segments, filename) {
  const blocks = (segments || []).map((seg, i) =>
    (i + 1) + "\n" +
    fmtSrtTimestamp(seg.start) + " --> " + fmtSrtTimestamp(seg.end) + "\n" +
    String(seg.text || "").trim() + "\n"
  );
  downloadText(blocks.join("\n"), filename || "transcript.srt", "text/plain");
}

/* ------------------------------------------------------------------ *
 * Shared piece builders
 * ------------------------------------------------------------------ */

/** .empty state block. */
export function emptyState({ icon = "file", title, text } = {}) {
  return h("div", { class: "empty" },
    h("span", { class: "empty-icon", "aria-hidden": "true" }, iconEl(icon, 28)),
    h("p", { class: "empty-title" }, title || ""),
    text ? h("p", { class: "empty-text" }, text) : null
  );
}

/** .result-meta chip list from API meta [{label,value}]. */
export function metaChips(meta) {
  const items = (meta || []).filter((m) => m && (m.label || m.value));
  if (!items.length) return null;
  return h("ul", { class: "result-meta" },
    items.map((m) => h("li", { class: "chip" }, m.label ? m.label + " " + String(m.value ?? "") : String(m.value ?? "")))
  );
}

/** kbd element. */
export function kbd(text) {
  return h("kbd", { class: "kbd" }, String(text));
}

/* ------------------------------------------------------------------ *
 * Engine status rail / system strip
 * ------------------------------------------------------------------ */

/** The five engines shown in the sidebar rail and home system strip. */
export const EXPECTED_ENGINE_LIST = [
  { id: "whisper", name: "Whisper" },
  { id: "ffmpeg", name: "FFmpeg" },
  { id: "ffprobe", name: "FFprobe" },
  { id: "pandoc", name: "Pandoc" },
  { id: "tesseract", name: "Tesseract" },
];

function engineStateClass(engine, mode) {
  if (mode === "probing") return "is-probing";
  if (engine.available === true) return "is-on";
  if (engine.available === null || engine.available === undefined) return "is-probing";
  return "is-off";
}

function engineVersionText(engine, mode) {
  if (mode === "probing") return "…";
  if (mode === "error") return "—";
  if (engine.available === true) return engine.version || "";
  return engine.found ? "检测失败" : "未安装";
}

/**
 * Render the four engines into a container.
 * variant "rail"  → sidebar `.engine` rows
 * variant "strip" → home `.system-item` LEDs
 * mode "probing" (initial) | "error" (backend unreachable) | default data mode
 */
export function renderEngineStatus(container, engines, { variant = "rail", mode = "ready" } = {}) {
  if (!container) return;
  clear(container);
  const list = Array.isArray(engines) && engines.length
    ? engines
    : EXPECTED_ENGINE_LIST.map((engine) => ({
        ...engine,
        available: mode === "probing" ? null : false,
        version: "",
        hint: "",
      }));

  list.forEach((engine) => {
    const flag = engineStateClass(engine, mode);
    const version = engineVersionText(engine, mode);
    const tooltip = mode === "error"
      ? "无法连接后端服务，无法探测 " + engine.name
      : (engine.hint || engine.name + (engine.available ? " 可用" : " 不可用"));
    const dot = h("span", { class: "engine-dot " + flag });
    const name = h("span", { class: "engine-name" }, engine.name);
    const ver = version ? h("span", { class: "engine-version" }, version) : null;
    const node = variant === "strip"
      ? h("span", { class: "system-item " + flag, title: tooltip }, dot, name, ver)
      : h("div", { class: "engine " + flag, title: tooltip }, dot, name, ver);
    container.appendChild(node);
  });
}

/* ------------------------------------------------------------------ *
 * Overlay manager (command palette / drawers / mobile sidebar)
 * ------------------------------------------------------------------ */

let scrimEl = null;
const overlayStack = [];

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  "summary",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

export function getFocusable(root) {
  if (!root) return [];
  return Array.from(root.querySelectorAll(FOCUSABLE_SELECTOR)).filter((node) => {
    if (node.hidden) return false;
    return node.offsetParent !== null || node === document.activeElement;
  });
}

function trapTab(event, root) {
  const focusable = getFocusable(root);
  if (!focusable.length) {
    event.preventDefault();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  const active = document.activeElement;
  if (!root.contains(active)) {
    event.preventDefault();
    first.focus();
  } else if (event.shiftKey && active === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && active === last) {
    event.preventDefault();
    first.focus();
  }
}

function onGlobalKeydown(event) {
  if (!overlayStack.length) return;
  const top = overlayStack[overlayStack.length - 1];
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopImmediatePropagation();
    closeOverlay(top, { restoreFocus: true });
    return;
  }
  if (event.key === "Tab") trapTab(event, top.el);
}

/** Wire the shared scrim + global Esc/Tab handling. Call once at boot. */
export function initOverlays(scrim) {
  scrimEl = scrim;
  if (scrimEl) {
    scrimEl.addEventListener("click", () => closeTopOverlay({ restoreFocus: true }));
  }
  document.addEventListener("keydown", onGlobalKeydown, true);
}

/**
 * Open an overlay layer. Returns a handle that can be closed with
 * closeOverlay(handle). The element gets .is-open + aria-hidden="false";
 * the shared scrim is shown; focus moves inside and is trapped.
 */
export function openOverlay({ el: overlayEl, onClose, initialFocus, className = "is-open" } = {}) {
  if (!overlayEl) return null;

  // Re-opening an already open overlay: just move focus back inside.
  const existing = overlayStack.find((entry) => entry.el === overlayEl);
  if (existing) {
    const target = typeof initialFocus === "function" ? initialFocus() : initialFocus;
    (target || getFocusable(overlayEl)[0] || overlayEl).focus?.();
    return existing;
  }

  const entry = {
    el: overlayEl,
    onClose: typeof onClose === "function" ? onClose : null,
    previousFocus: document.activeElement,
    wasHidden: overlayEl.hidden,
    wasInert: overlayEl.hasAttribute("inert"),
    className,
  };
  overlayStack.push(entry);

  overlayEl.removeAttribute("inert");
  overlayEl.hidden = false;
  if (className) overlayEl.classList.add(className);
  overlayEl.setAttribute("aria-hidden", "false");
  if (scrimEl) {
    scrimEl.hidden = false;
    scrimEl.setAttribute("aria-hidden", "false");
  }
  if (overlayStack.length === 1) document.body.classList.add("is-locked");

  window.requestAnimationFrame(() => {
    if (!overlayStack.includes(entry)) return;
    const target = typeof initialFocus === "function" ? initialFocus() : initialFocus;
    const fallback = getFocusable(overlayEl)[0] || overlayEl;
    (target || fallback).focus?.({ preventScroll: false });
  });

  return entry;
}

/** Close one overlay handle. */
export function closeOverlay(entry, { restoreFocus = true } = {}) {
  if (!entry) return;
  const index = overlayStack.indexOf(entry);
  if (index === -1) return;
  overlayStack.splice(index, 1);

  const { el: overlayEl, className, onClose, wasHidden, wasInert } = entry;
  if (className) overlayEl.classList.remove(className);
  overlayEl.setAttribute("aria-hidden", "true");
  if (wasInert) overlayEl.setAttribute("inert", "");
  if (wasHidden) overlayEl.hidden = true;

  if (entry.onClose) {
    try { entry.onClose(); } catch (err) { console.error(err); }
  }

  if (!overlayStack.length) {
    if (scrimEl) {
      scrimEl.hidden = true;
      scrimEl.setAttribute("aria-hidden", "true");
    }
    document.body.classList.remove("is-locked");
    if (restoreFocus && entry.previousFocus && entry.previousFocus.isConnected &&
        typeof entry.previousFocus.focus === "function") {
      entry.previousFocus.focus({ preventScroll: true });
    }
  } else if (restoreFocus) {
    const top = overlayStack[overlayStack.length - 1];
    const target = getFocusable(top.el)[0] || top.el;
    target.focus?.({ preventScroll: true });
  }
}

/** Close the topmost overlay (Esc / scrim click). */
export function closeTopOverlay(options = {}) {
  if (!overlayStack.length) return false;
  closeOverlay(overlayStack[overlayStack.length - 1], options);
  return true;
}

export function closeAllOverlays(options = {}) {
  while (overlayStack.length) closeTopOverlay(options);
}

export function hasOverlay() {
  return overlayStack.length > 0;
}

/* ------------------------------------------------------------------ *
 * Modal confirm — replaces window.confirm (Esc / focus trap / danger)
 * ------------------------------------------------------------------ */

let confirmSeq = 0;

/**
 * Ask for confirmation with an accessible modal.
 * Returns Promise<boolean>: true = confirmed, false = cancelled/Esc/scrim.
 */
export function confirmDialog({
  title = "请确认",
  message = "",
  confirmLabel = "确定",
  cancelLabel = "取消",
  details = null,
  danger = false,
} = {}) {
  confirmSeq += 1;
  const titleId = "confirm-title-" + confirmSeq;
  const textId = "confirm-text-" + confirmSeq;
  let settle = () => {};
  let done = false;
  let handle = null;

  const result = new Promise((resolve) => { settle = resolve; });

  const cancelBtn = h("button",
    { class: "btn btn-secondary", type: "button", onClick: () => finish(false) },
    cancelLabel);
  const confirmBtn = h("button",
    {
      class: "btn " + (danger ? "btn-danger" : "btn-primary"),
      type: "button",
      onClick: () => finish(true),
    },
    confirmLabel);

  const layer = h("div",
    {
      class: "confirm-layer",
      role: "alertdialog",
      "aria-modal": "true",
      "aria-labelledby": titleId,
      "aria-describedby": message ? textId : null,
      hidden: true,
    },
    h("div", { class: "confirm-dialog" },
      h("h2", { class: "confirm-title", id: titleId }, title),
      message ? h("p", { class: "confirm-text", id: textId }, message) : null,
      details,
      h("div", { class: "confirm-actions" }, cancelBtn, confirmBtn)
    )
  );

  function finish(value) {
    if (done) return;
    done = true;
    settle(value);
    if (handle) closeOverlay(handle);
    else layer.remove();
  }

  document.body.appendChild(layer);
  handle = openOverlay({
    el: layer,
    initialFocus: cancelBtn,
    onClose: () => {
      if (!done) {
        done = true;
        settle(false);
      }
      layer.remove();
    },
  });

  return result;
}
