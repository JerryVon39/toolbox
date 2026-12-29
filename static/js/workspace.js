/**
 * workspace.js — the generic tool workbench: dropzone + file queue +
 * registry-driven fields + run button + result rendering.
 *
 * Tool inputs and results share the registry (docs/TOOLS.md).
 */

import { getTool, getGroup } from "./registry.js";
import { automaticSpeechModel, markLanguages, openEngines, toolIssue, watchEngines } from "./engines.js";
import * as api from "./api.js";
import {
  h,
  iconEl,
  clear,
  toast,
  announce,
  spinner,
  emptyState,
  metaChips,
  setStatusLine,
  setGlobalProgress,
  fmtBytes,
  fmtSeconds,
  fmtTimestamp,
  extOf,
  pathLabel,
  copyWithToast,
  iconForFile,
  confirmDialog,
} from "./ui.js";
import { closeHistory, openHistory, getHistoryItems, renderHistoryList, invalidateHistory, refreshHistoryDrawer } from "./history.js";
import { sanitizeHtml } from "./sanitize.js";
import { getPreference, savePreference } from "./preferences.js";
import { bindTextDraft } from "./text-draft.js";
import { trackTask, cancelTask } from "./tasks.js";
import { editButton, editLocal, editorLauncher } from "./subtitle-editor.js";
import { videoOptions } from "./video-options.js";
import { batchFor } from "./conversion-queue.js";
import { batchPreflight } from "./batch-preflight.js";
import { buildPdfPages } from "./pdf-pages.js";
import { SUBTITLE_SELECTED_EVENT, subtitleBurnButton, subtitleDisplayName, takeSelectedSubtitle } from "./subtitle-handoff.js";

const MAX_FILE_BYTES = api.MAX_UPLOAD_BYTES;
const MAX_QUEUE = 50;
const RESULT_MEMORY_LIMIT = 20;

/** 工具页结果在一次页面会话内保留，路由来回切换后仍可见（P2-14）。 */
const resultMemory = new Map();
const imageQueueMemory = new Map();
let activeWorkspace = null;
let pdfDraft = null;
const MEDIA_JOBS = {
  convert: api.CONVERSION_JOBS,
  "video-gif": "/api/media/jobs",
  "burn-subtitles": "/api/media/jobs",
};
const backgroundJobs = new Map();
for (const toolId of [...Object.keys(MEDIA_JOBS), "transcribe"]) {
  const key = toolId === "convert" ? "toolbox.conversion-task" : "toolbox.task." + toolId;
  let id = null;
  try { id = window.sessionStorage.getItem(key); } catch { /* in-memory fallback */ }
  backgroundJobs.set(toolId, { key, id, start: null, upload: null });
}

function rememberTask(job, id) {
  job.id = id;
  try {
    if (id) window.sessionStorage.setItem(job.key, id);
    else window.sessionStorage.removeItem(job.key);
  } catch { /* in-memory fallback */ }
}

export function selectTask(tool, id) {
  const job = backgroundJobs.get(tool);
  if (!job || job.start) {
    toast("请等待当前上传完成。", { type: "info" });
    return false;
  }
  rememberTask(job, id);
  const route = "#/tool/" + tool;
  if (location.hash === route) return true;
  location.hash = route;
  return false;
}

function hasBackgroundTask(ws) {
  return Boolean(ws.job?.id || ws.job?.start);
}

function removeDeletedFiles(data, deleted) {
  let changed = false;
  for (let index = (data.files?.length || 0) - 1; index >= 0; index -= 1) {
    const file = data.files[index];
    if (!file || !deleted.has(file.category + "/" + file.name)) continue;
    data.files.splice(index, 1);
    if (data.preview?.url === (file.inline_url || file.url)) data.preview = null;
    changed = true;
  }
  return changed;
}

function isEmptyFileResult(data) {
  return (data.kind === "file" || data.kind === "files") && !data.files?.length;
}

window.addEventListener(api.OUTPUT_FILES_DELETED, ({ detail }) => {
  const deleted = new Set(detail.map(({ category, name }) => category + "/" + name));
  if (activeWorkspace?.submitting) {
    for (const key of deleted) activeWorkspace.deletedDuringRun.add(key);
  }
  let refreshActive = false;
  for (const [id, { data }] of resultMemory) {
    if (!removeDeletedFiles(data, deleted)) continue;
    if (activeWorkspace?.tool.id === id) refreshActive = true;
    if (isEmptyFileResult(data)) resultMemory.delete(id);
  }
  if (refreshActive && !activeWorkspace.submitting) {
    const entry = resultMemory.get(activeWorkspace.tool.id);
    if (entry) renderResult(activeWorkspace, entry.data, entry.elapsed, { focus: false });
    else renderEmptyResult(activeWorkspace);
  }
});

/* ------------------------------------------------------------------ *
 * Small pure helpers
 * ------------------------------------------------------------------ */

function specItem(label, value) {
  return h("span", { class: "spec" },
    h("span", { class: "spec-k" }, label),
    h("span", { class: "spec-v" }, value || "—")
  );
}

function acceptsFile(file, accept) {
  if (!accept) return true;
  const name = (file.name || "").toLowerCase();
  const type = (file.type || "").toLowerCase();
  const media = accept.includes("audio/*") || accept.includes("video/*");
  const generic = !type || ["application/octet-stream", "binary/octet-stream", "application/x-matroska",
    "application/ogg", "application/x-unknown"].includes(type);
  return accept.split(",").some((raw) => {
    const rule = raw.trim().toLowerCase();
    if (!rule) return false;
    if (rule.startsWith(".")) return (!media || generic) && name.endsWith(rule);
    if (rule.endsWith("/*")) return type.startsWith(rule.slice(0, -1));
    return type === rule;
  });
}

function looksLikeImage(file) {
  return Boolean(file && file.type && file.type.startsWith("image/")) ||
    /\.(png|jpe?g|webp|gif|bmp|tiff?)$/i.test(file && file.name ? file.name : "");
}

function modelSizeLabel(sizeMb) {
  const n = Number(sizeMb) || 0;
  if (n >= 1000) return (n / 1000).toFixed(1) + " GB";
  return n + " MB";
}

/* 参数记忆：同一数据目录下的工作台共享工具偏好。 */
function readParams(toolId) {
  const data = getPreference("params." + toolId);
  return data && typeof data === "object" ? data : {};
}

function fieldValueEntries(ws) {
  const data = {};
  (ws.tool.fields || []).forEach((field) => {
    if (field.type === "note" || field.type === "file") return;
    const value = ws.values[field.name];
    if (value !== undefined) data[field.name] = String(value);
  });
  return data;
}

function saveParams(ws) {
  if (ws.textDraft) return;
  savePreference("params." + ws.tool.id, fieldValueEntries(ws));
}

function applySavedParams(ws) {
  if (ws.textDraft) return;
  const saved = readParams(ws.tool.id);
  (ws.tool.fields || []).forEach((field) => {
    if (field.type === "note" || field.type === "file") return;
    if (!Object.prototype.hasOwnProperty.call(saved, field.name)) return;
    if (field.optionsSource === "models") return; // 动态选项在列表加载后恢复
    const control = ws.controls.get(field.name);
    if (!control) return;
    const value = String(saved[field.name]);
    if (field.type === "select") {
      const exists = Array.from(control.el.options)
        .some((option) => option.value === value);
      if (!exists) return;
    }
    control.el.value = value;
    // 回读浏览器夹取后的真实值：range/number 越界时 DOM 会 clamp（如 999 → 100），
    // 必须让「显示值 = 内部值 = 提交值」，并顺带丢弃浏览器拒绝的非法值（audit-r2 P08）。
    ws.values[field.name] = String(control.el.value ?? "");
    if (control.refresh) control.refresh();
  });
}

function rememberResult(ws, data, elapsed) {
  const id = ws.tool.id;
  if (resultMemory.has(id)) resultMemory.delete(id);
  resultMemory.set(id, { data, elapsed, previewSource: ws.previewSource });
  while (resultMemory.size > RESULT_MEMORY_LIMIT) {
    const oldest = [...resultMemory.keys()].find((key) => !imageQueueMemory.has(key));
    if (oldest === undefined) break;
    resultMemory.delete(oldest);
  }
}

/* ------------------------------------------------------------------ *
 * View construction
 * ------------------------------------------------------------------ */

/** Render tool <id> into #view. Returns a cleanup function. */
export function renderWorkspace(container, toolId) {
  const tool = getTool(toolId);
  if (!tool) return null;

  const subtitle = takeSelectedSubtitle(toolId);
  const rememberedQueue = imageQueueMemory.get(toolId);
  const draft = toolId === "pdf-pages" ? pdfDraft : null;
  imageQueueMemory.delete(toolId);
  const ws = {
    tool,
    group: getGroup(tool.group),
    files: rememberedQueue?.files || (draft ? [draft.file] : []),
    pdfDraft: draft,
    job: backgroundJobs.get(toolId),
    extra: subtitle ? { srt: subtitle } : {},
    values: {},
    imageBatch: rememberedQueue?.batch || null,
    archivePending: false,
    deletedDuringRun: new Set(),
    controls: new Map(),
    extraSlots: new Map(),
    submitting: false,
    cancelled: false,
    destroyed: false,
    abort: null,
    objectUrls: new Set(),
    thumbUrl: null,
    stopFns: [],
    elapsedTimer: 0,
    els: {},
  };
  activeWorkspace = ws;

  for (const field of tool.fields || []) {
    if (field.type === "note" || field.type === "file") continue;
    ws.values[field.name] = field.value !== undefined ? String(field.value) : "";
  }

  const root = buildView(ws);
  container.replaceChildren(root);
  if (ws.els.engineNote) {
    const update = data => {
      if (ws.destroyed || data === ws.capabilities) return;
      ws.capabilities = data;
      ws.probeFailed = false;
      if (tool.id === "ocr" || tool.id === "pdf-extract") {
        markLanguages(ws.controls.get("language")?.el, data);
      }
      syncRun(ws);
    };
    ws.stopFns.push(watchEngines(update));
    api.fetchCapabilities().then(update).catch(() => {
      if (ws.destroyed) return;
      ws.probeFailed = true;
      syncRun(ws);
    });
  }
  bindGlobalDrag(ws);
  applySavedParams(ws);
  bindRunHotkeys(ws, root);

  if (toolId === "burn-subtitles") {
    const selectSubtitle = (event) => {
      if (ws.submitting) {
        toast("请等待当前烧录完成，再更换字幕。", { type: "info" });
        return;
      }
      ws.extraSlots.get("srt").selectStored(event.detail);
      closeHistory();
      syncRun(ws);
    };
    window.addEventListener(SUBTITLE_SELECTED_EVENT, selectSubtitle);
    ws.stopFns.push(() => window.removeEventListener(SUBTITLE_SELECTED_EVENT, selectSubtitle));
  }

  renderFileState(ws);
  syncRun(ws);
  if (rememberedQueue?.paused) {
    setStatusLine(ws.els.status, "队列已暂停，可继续处理。正在处理的文件可能已存入历史。", "info");
  }

  if (tool.fields && tool.fields.some((field) => field.optionsSource === "models")) {
    const reload = () => loadModelOptions(ws);
    window.addEventListener("toolbox:models", reload);
    ws.stopFns.push(() => window.removeEventListener("toolbox:models", reload));
    reload();
  }
  loadToolRecent(ws);

  const remembered = resultMemory.get(tool.id);
  if (remembered) {
    ws.previewSource = remembered.previewSource;
    renderResult(ws, remembered.data, remembered.elapsed, { focus: false });
  }
  if (hasBackgroundTask(ws)) run(ws);

  return () => cleanupWorkspace(ws);
}

function buildView(ws) {
  const { tool, group } = ws;
  const root = h("section", { class: "tool-view", "data-tool": tool.id, "data-group": tool.group });

  const helpBtn = h("button",
    {
      class: "icon-btn tool-help",
      type: "button",
      title: "使用说明",
      "aria-label": "查看工具说明",
      onClick: () => showHelp(ws),
    },
    "?");

  root.appendChild(
    h("header", { class: "tool-head" },
      h("span", { class: "tool-symbol", "aria-hidden": "true" }, iconEl(tool.icon, 30)),
      h("div", { class: "tool-intro" },
        h("div", { class: "tool-title-row" },
          h("h1", { class: "tool-title", tabindex: "-1" }, tool.name),
          group && h("a", { class: "eyebrow", href: "#/group/" + group.id }, group.name),
          helpBtn
        ),
        h("p", { class: "tool-desc" }, tool.desc)
      ),
      h("div", { class: "tool-specs" }, buildSpecs(ws))
    )
  );

  const workbench = h("div", { class: "workbench" },
    buildInputPanel(ws),
    buildResultPanel(ws)
  );
  root.appendChild(workbench);
  root.appendChild(buildToolRecent(ws));
  return root;
}

function buildSpecs(ws) {
  const { tool } = ws;
  const specs = [
    specItem("输入", tool.upload ? (tool.acceptLabel || "任意文件") : "无需文件"),
    specItem("引擎", tool.id === "transcribe" ? "Whisper / Qwen" : tool.engine),
  ];
  (tool.extraSpecs || []).forEach((spec) => specs.push(specItem(spec.label, spec.value)));
  if (tool.upload) {
    specs.push(specItem("每个文件", "≤ " + uploadSize(tool.upload.maxBytes || MAX_FILE_BYTES)));
  }
  return specs;
}

function uploadSize(bytes) {
  if (bytes < 1024) return bytes + " B";
  const unit = bytes < 1024 ** 2 ? 1024 : 1024 ** 2;
  return Number((bytes / unit).toFixed(2)) + (unit === 1024 ? " KiB" : " MiB");
}

function uploadTotal(ws) {
  // Stored subtitle references add only a name. Local sidecars travel with
  // the video, while the conversion, speech, checksum and image queues send
  // a separate request per item.
  const files = [...ws.files, ...Object.values(ws.extra).filter(value => value instanceof File)];
  return files.reduce((total, file) => total + file.size, 0);
}

function buildInputPanel(ws) {
  const { tool } = ws;
  const body = h("div", { class: "panel-body" });

  if (["FFmpeg", "Whisper", "Pandoc", "Tesseract"].includes(tool.engine) || tool.id === "pdf-extract") {
    ws.els.engineMessage = h("span", { role: "status" });
    ws.els.engineNote = h("div", { class: "engine-note", hidden: true }, ws.els.engineMessage,
      h("button", { type: "button", class: "engine-link", onClick: () => openEngines(
        ws.engineIssue?.includes("FFprobe") ? "ffprobe" : ws.engineIssue?.includes("FFmpeg") ? "ffmpeg" :
          tool.id === "pdf-extract" ? "tesseract" : tool.engine.toLowerCase()) }, "管理引擎"));
    body.appendChild(ws.els.engineNote);
  }
  if (tool.upload) {
    body.appendChild(buildDropzone(ws));
  }

  if (tool.fields && tool.fields.length) {
    body.appendChild(buildFields(ws));
  }
  if (tool.upload && !tool.upload.sequential && !batchFor(tool.id) &&
      (tool.upload.multiple || ws.extraSlots.size)) {
    ws.els.uploadTotal = h("p", { class: "field-note", role: "status", "data-upload-total": "" });
    body.appendChild(ws.els.uploadTotal);
  }
  if (tool.id === "subtitle-convert") body.append(editorLauncher(() => ws.values.encoding));
  if (tool.id === "convert") {
    ws.video = videoOptions(ws, () => syncRun(ws));
    ws.batchPreview = batchPreflight(ws, () => syncRun(ws), batchFor(tool.id));
    body.append(ws.video.preflight.controls, ws.video.panel, ws.batchPreview.controls);
  }
  if (tool.custom === "pdf-pages") {
    ws.pdfPages = buildPdfPages(() => syncRun(ws), ws.pdfDraft, () => clearFiles(ws));
    ws.stopFns.push(ws.pdfPages.dispose);
    body.appendChild(ws.pdfPages.panel);
  }

  const runBtn = h("button",
    { class: "btn btn-primary", type: "button", "data-run": "" },
    tool.primary,
    iconEl("arrow-right", 16)
  );
  runBtn.addEventListener("click", () => run(ws));

  const cancelBtn = h("button",
    {
      class: "btn btn-secondary run-cancel",
      type: "button",
      "data-cancel": "",
      hidden: true,
      onClick: () => cancelRun(ws),
    },
    tool.id === "convert" ? "取消转换" : MEDIA_JOBS[tool.id] ? "取消任务"
      : tool.upload?.sequential ? "停止队列" : tool.id === "transcribe" ? "取消转写" : "取消");

  const runHint = h("span", { class: "run-hint" },
    tool.outputHint ? "保存到 " + tool.outputHint : "结果不写入磁盘",
    h("kbd", { title: "运行快捷键" }, "Ctrl + Enter"));

  const status = h("p", { class: "status-line", "data-status": "", hidden: true });

  ws.els.runBtn = runBtn;
  ws.els.cancelBtn = cancelBtn;
  ws.els.status = status;

  const pinned = Boolean(ws.job || tool.upload?.multiple || tool.custom === "pdf-pages");
  const actions = h("div", { class: "run-bar" }, runBtn, cancelBtn);
  if (pinned) {
    body.append(runHint, status);
  } else {
    actions.appendChild(runHint);
    body.append(actions, status);
  }

  if (ws.job) {
    ws.els.newTask = h("button", { type: "button", class: "btn btn-ghost btn-sm", hidden: true,
      onClick: () => {
        if (selectTask(tool.id, null)) window.dispatchEvent(new Event("toolbox:new-task"));
      } }, "留在后台，提交新任务");
    body.append(ws.els.newTask);
  }

  ws.els.inputTag = h("span", { class: "panel-tag" });
  const head = h("header", { class: "panel-head" },
    h("h2", { class: "panel-title" }, iconEl("settings", 18), "输入与设置"),
    ws.els.inputTag, pinned && actions);
  if (pinned) {
    // A tab stop can be inside the viewport but behind the sticky controls.
    body.addEventListener("focusin", ({ target }) => {
      if (!target.matches(":focus-visible")) return;
      requestAnimationFrame(() => {
        if (target === document.activeElement && target.getBoundingClientRect().top < head.getBoundingClientRect().bottom) {
          target.scrollIntoView({ block: "center", behavior: "instant" });
        }
      });
    });
  }
  return h("section", { class: "panel panel-input" + (pinned ? " has-run-header" : "") }, head, body);
}

function buildResultPanel(ws) {
  const body = h("div", { class: "panel-body", "data-result": "" });
  ws.els.resultBody = body;
  renderEmptyResult(ws);
  return h("section", { class: "panel panel-result" },
    h("header", { class: "panel-head" },
      h("h2", { class: "panel-title" }, "处理结果"),
      h("button", { class: "panel-tag section-link", type: "button", onClick: openHistory },
        iconEl("history", 16), "历史记录")
    ),
    ws.video?.preflight.panel,
    ws.batchPreview?.panel,
    batchFor(ws.tool.id)?.panel,
    body
  );
}

function renderEmptyResult(ws) {
  if (!ws.els.resultBody) return;
  clear(ws.els.resultBody);
  const hasUpload = Boolean(ws.tool.upload);
  const text = hasUpload ? "选择文件并运行工具，即可在这里查看结果。" : "填写内容并运行工具，即可在这里查看结果。";
  const empty = emptyState({ icon: ws.tool.icon, title: "等待处理", text });
  empty.dataset.waiting = "";
  ws.els.resultBody.appendChild(empty);
}

/* ------------------------------------------------------------------ *
 * Dropzone + file queue
 * ------------------------------------------------------------------ */

function buildDropzone(ws) {
  const { tool } = ws;
  const multiple = Boolean(tool.upload.multiple);

  const input = h("input", {
    class: "dropzone-input",
    type: "file",
    hidden: true,
    id: "primary-file-input",
  });
  if (tool.accept) input.setAttribute("accept", tool.accept);
  input.multiple = multiple;
  input.addEventListener("change", () => {
    handleFiles(ws, Array.from(input.files || []));
    input.value = "";
  });

  const idle = h("div", { class: "dropzone-idle" },
    h("span", { class: "dropzone-icon", "aria-hidden": "true" }, iconEl("upload", 28)),
    h("p", { class: "dropzone-title" }, multiple ? "拖入多个文件，或点击选择" : "拖入文件，或点击选择"),
    h("p", { class: "dropzone-hint" }, tool.acceptLabel || "任意文件")
  );

  const chipIcon = h("span", { class: "file-chip-icon", "aria-hidden": "true" }, iconEl(tool.icon, 20));
  const chipName = h("span", { class: "file-chip-name" });
  const chipSub = h("span", { class: "file-chip-sub" });
  const chipRemove = h("button",
    {
      class: "file-chip-remove icon-btn",
      type: "button",
      title: "移除文件",
      "aria-label": "移除文件",
      onClick: (event) => {
        event.stopPropagation();
        clearFiles(ws);
      },
    },
    iconEl("x", 14));

  const filled = h("div", { class: "dropzone-filled", hidden: true },
    chipIcon,
    h("div", { class: "file-chip-meta" }, chipName, chipSub),
    chipRemove
  );

  const dropzone = h("div",
    {
      class: "dropzone",
      "data-dropzone": "",
      tabindex: "0",
      role: "button",
      "aria-label": tool.acceptLabel ? "选择文件（" + tool.acceptLabel + "）" : "选择文件",
      onClick: (event) => {
        if (ws.submitting) return;
        if (event.target.closest && event.target.closest(".file-chip-remove")) return;
        input.click();
      },
      onKeydown: (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          if (!ws.submitting) input.click();
        }
      },
      onDragover: (event) => {
        event.preventDefault();
        event.stopPropagation();
        if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
        dropzone.classList.add("is-dragover");
      },
      onDragleave: (event) => {
        event.stopPropagation();
        if (event.relatedTarget && dropzone.contains(event.relatedTarget)) return;
        dropzone.classList.remove("is-dragover");
      },
      onDrop: (event) => {
        event.preventDefault();
        event.stopPropagation();
        dropzone.classList.remove("is-dragover");
        handleFiles(ws, Array.from(event.dataTransfer ? event.dataTransfer.files : []));
      },
    },
    input,
    idle,
    filled
  );

  ws.els.dropzone = dropzone;
  ws.els.dropInput = input;
  ws.els.dzIdle = idle;
  ws.els.dzFilled = filled;
  ws.els.chipIcon = chipIcon;
  ws.els.chipName = chipName;
  ws.els.chipSub = chipSub;

  if (!multiple) return dropzone;

  const queue = h("ul", { class: "file-queue", "aria-label": "待处理文件" });
  const note = h("p", { class: "dropzone-note", hidden: true },
    tool.upload.sequential
      ? "逐个提交，每批最多 " + tool.upload.maxFiles + " 张。拖拽或用上移、下移按钮排序。"
      : batchFor(tool.id) ? "逐个提交，最多 20 个文件。可拖拽排序。" : "还可继续添加文件，或拖拽排序");
  ws.els.queue = queue;
  ws.els.queueNote = note;
  ws.els.multiple = true;
  if (batchFor(tool.id)) {
    const appendInput = h("input", { type: "file", multiple: true, hidden: true, accept: tool.accept,
      onChange() {
        handleFiles(ws, Array.from(appendInput.files), true);
        appendInput.value = "";
      } });
    const append = h("button", { type: "button", class: "btn btn-secondary btn-sm",
      onClick: () => appendInput.click() }, "追加到批次");
    ws.els.completedNote = h("div", { class: "bench-actions", hidden: true }, appendInput, append,
      h("span", { class: "field-note" }, "直接选择新文件会替换已完成项。追加时会重新处理当前文件。" +
        (tool.id === "convert" ? "更换文件会重置裁剪、选轨和压缩设置。" : "")));
    ws.els.appendBtn = append;
  }
  return h("div", { class: "dropzone-multi" }, dropzone, queue, note, ws.els.completedNote);
}

async function handleFiles(ws, list, appendCompleted = false) {
  if (ws.submitting || ws.destroyed || ws.confirmingBatch) return;
  const incoming = (list || []).filter(Boolean);
  if (!incoming.length) return;
  if (!ws.tool.upload) return;

  const { multiple, maxBytes = MAX_FILE_BYTES, maxFiles = MAX_QUEUE } = ws.tool.upload;
  const accepted = [];

  for (const file of incoming) {
    if (file.size > maxBytes) {
      toast("「" + file.name + "」超过 " + uploadSize(maxBytes) + " 上限。", { type: "error" });
      continue;
    }
    if (!acceptsFile(file, ws.tool.accept)) {
      toast("不支持「" + file.name + "」：该工具接受 " + (ws.tool.acceptLabel || "指定格式") + "。", { type: "error" });
      continue;
    }
    accepted.push(file);
  }
  if (!accepted.length) return;

  const replace = !appendCompleted && ws.completedSource && ws.completedSource === ws.files[0];
  if (ws.video && ws.files.length === 1 && !replace) {
    let customized = true;
    try {
      const v = ws.video.values();
      customized = v.trim !== "none" || v.audio_track !== "auto" ||
        (v.profile && v.profile !== "default") || (v.resolution && v.resolution !== "original");
    } catch { /* Invalid trim values will also be reset. */ }
    if (customized) {
      ws.confirmingBatch = true;
      const confirmed = await confirmDialog({
        title: "切换到批量转换？",
        message: "批量转换将处理每个完整文件，只保留输出格式。当前的裁剪、音轨和压缩设置会重置。",
        confirmLabel: "加入批次", cancelLabel: "保留单文件设置",
      });
      ws.confirmingBatch = false;
      if (!confirmed || ws.destroyed || ws.submitting) return;
    }
  }

  // A new selection after a polling error must not resume the previous file.
  if (ws.job?.id) rememberTask(ws.job, null);
  if (replace) {
    ws.files = [];
    resultMemory.delete(ws.tool.id);
    renderEmptyResult(ws);
  }
  ws.completedSource = null;
  if (ws.tool.id === "transcribe" && ws.replaceRecording) ws.files = [];
  ws.replaceRecording = false;
  if (!multiple) {
    ws.files = [accepted[0]];
    if (accepted.length > 1) {
      toast("该工具一次只处理一个文件，已使用第一个文件。", { type: "info" });
    }
  } else {
    const completed = ws.imageBatch?.files?.length || 0;
    const remaining = Math.max(0, maxFiles - completed - ws.files.length);
    ws.files.push(...accepted.slice(0, remaining));
    if (accepted.length > remaining) {
      toast("每批最多处理 " + maxFiles + " 个文件，多余文件已忽略。", { type: "error" });
    }
  }

  setStatusLine(ws.els.status, "", "");
  renderFileState(ws);
}

function clearFiles(ws) {
  if (ws.submitting) return;
  ws.files = [];
  renderFileState(ws);
}

function revokeThumb(ws) {
  if (ws.thumbUrl) {
    URL.revokeObjectURL(ws.thumbUrl);
    ws.objectUrls.delete(ws.thumbUrl);
    ws.thumbUrl = null;
  }
  if (ws.els.chipIcon) ws.els.chipIcon.replaceChildren(iconEl(ws.tool.icon, 20));
}

function renderFileState(ws) {
  const multiple = Boolean(ws.els.multiple);
  const files = ws.files;
  if (ws.completedSource !== files[0]) ws.completedSource = null;
  if (ws.els.completedNote) ws.els.completedNote.hidden = !ws.completedSource;

  if (!multiple) {
    const hasFile = files.length > 0;
    if (ws.els.dzIdle) ws.els.dzIdle.hidden = hasFile;
    if (ws.els.dzFilled) ws.els.dzFilled.hidden = !hasFile;
    if (ws.els.dropzone) ws.els.dropzone.classList.toggle("is-filled", hasFile);

    if (hasFile) {
      const file = files[0];
      if (ws.els.chipName) ws.els.chipName.textContent = file.name;
      if (ws.els.chipSub) {
        ws.els.chipSub.textContent = fmtBytes(file.size) + " · " + (extOf(file.name) || "文件");
      }
      revokeThumb(ws);
      if (looksLikeImage(file)) {
        const url = URL.createObjectURL(file);
        ws.thumbUrl = url;
        ws.objectUrls.add(url);
        if (ws.els.chipIcon) {
          ws.els.chipIcon.replaceChildren(
            h("img", { class: "file-chip-thumb", src: url, alt: "", loading: "lazy" })
          );
        }
      }
    } else {
      revokeThumb(ws);
    }
  } else if (ws.els.queue) {
    clear(ws.els.queue);
    files.forEach((file, index) => {
      ws.els.queue.appendChild(buildQueueItem(ws, file, index));
    });
    if (ws.els.queueNote) ws.els.queueNote.hidden = files.length === 0;
    if (ws.video) {
      ws.els.queueNote.textContent = files.length > 1
        ? "批量转换按列表顺序处理完整文件，可拖动排序。裁剪、选轨和压缩仅用于单文件。"
        : "可添加更多文件进行批量预检，最多 20 个。";
    }
  }

  ws.video?.refresh();
  ws.batchPreview?.refresh();
  ws.pdfPages?.setFile(files[0] || null);
  syncRun(ws);
}

function moveQueueFile(ws, from, to, direction) {
  if (ws.submitting || from === to || !ws.files[from] || !ws.files[to]) return;
  const [file] = ws.files.splice(from, 1);
  ws.files.splice(to, 0, file);
  renderFileState(ws);
  if (direction) {
    const row = ws.els.queue.children[to];
    const next = row.querySelector(`[data-move="${direction}"]:not(:disabled)`) ||
      row.querySelector("[data-move]:not(:disabled)");
    next?.focus();
    announce(file.name + " 已移到第 " + (to + 1) + " 位");
  }
}

function buildQueueItem(ws, file, index) {
  const failure = ws.imageBatch?.errors.get(file);
  const sortable = ws.tool.upload.sequential || ws.tool.upload.reorder;
  const position = index + 1;
  const moveButton = (direction, offset, label, arrow) => h("button", {
    class: "icon-btn file-queue-move",
    type: "button",
    title: label,
    "aria-label": label + " " + file.name + "（位置 " + position + "）",
    "data-move": direction,
    disabled: ws.submitting || !ws.files[index + offset],
    onClick: () => moveQueueFile(ws, index, index + offset, direction),
  }, h("span", { "aria-hidden": "true" }, arrow));
  const remove = h("button",
    {
      class: "file-queue-remove icon-btn",
      type: "button",
      disabled: ws.submitting,
      title: "移除 " + file.name,
      "aria-label": "移除 " + file.name,
      onClick: (event) => {
        event.stopPropagation();
        if (ws.submitting) return;
        ws.files.splice(index, 1);
        ws.imageBatch?.errors.delete(file);
        if (!ws.files.length) ws.imageBatch = null;
        renderFileState(ws);
      },
    },
    iconEl("x", 14));

  const item = h("li",
    {
      class: "file-queue-item" + (sortable ? " is-sortable" : "") + (failure ? " has-error" : ""),
      draggable: "true",
      dataset: { index: String(index) },
      title: "拖拽可以调整顺序",
      onDragstart: (event) => {
        if (ws.submitting) {
          event.preventDefault();
          return;
        }
        ws.dragIndex = index;
        item.classList.add("is-dragging");
        if (event.dataTransfer) event.dataTransfer.effectAllowed = "move";
      },
      onDragend: () => {
        ws.dragIndex = null;
        item.classList.remove("is-dragging");
      },
      onDragover: (event) => {
        if (ws.submitting || ws.dragIndex === null || ws.dragIndex === undefined) return;
        event.preventDefault();
        item.classList.add("is-dragover");
      },
      onDragleave: () => item.classList.remove("is-dragover"),
      onDrop: (event) => {
        event.preventDefault();
        event.stopPropagation();
        item.classList.remove("is-dragover");
        const from = ws.dragIndex;
        ws.dragIndex = null;
        moveQueueFile(ws, from, index);
      },
    },
    failure ? h("div", { class: "file-queue-failed" },
      h("span", { class: "file-queue-name" }, file.name),
      h("span", { class: "file-queue-error" }, failure)) : h("span", { class: "file-queue-name" }, file.name),
    h("span", { class: "file-queue-size" }, fmtBytes(file.size)),
    failure ? h("button", {
      class: "btn btn-secondary btn-sm file-queue-retry",
      type: "button",
      disabled: ws.submitting,
      "aria-label": "重试 " + file.name,
      onClick: () => run(ws, file),
    }, "重试") : null,
    ws.tool.id === "subtitle-convert" && /\.(srt|vtt)$/i.test(file.name) ? h("button", {
      type: "button", class: "btn btn-secondary btn-sm",
      onClick: () => editLocal(file, ws.values.encoding),
    }, "校订") : null,
    sortable ? h("div", { class: "file-queue-sort" },
      moveButton("up", -1, "上移", "↑"),
      moveButton("down", 1, "下移", "↓")
    ) : null,
    remove
  );
  return item;
}

function bindGlobalDrag(ws) {
  let dragDepth = 0;
  const hasFiles = (event) =>
    Boolean(event.dataTransfer && Array.from(event.dataTransfer.types || []).includes("Files"));

  const onEnter = (event) => {
    if (!hasFiles(event)) return;
    dragDepth += 1;
    if (ws.els.dropzone) ws.els.dropzone.classList.add("is-dragover");
  };
  const onOver = (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
  };
  const onLeave = (event) => {
    if (!hasFiles(event)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth && ws.els.dropzone) ws.els.dropzone.classList.remove("is-dragover");
  };
  const onDrop = (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    dragDepth = 0;
    if (ws.els.dropzone) ws.els.dropzone.classList.remove("is-dragover");
    handleFiles(ws, Array.from(event.dataTransfer ? event.dataTransfer.files : []));
  };

  window.addEventListener("dragenter", onEnter);
  window.addEventListener("dragover", onOver);
  window.addEventListener("dragleave", onLeave);
  window.addEventListener("drop", onDrop);
  ws.stopFns.push(() => {
    window.removeEventListener("dragenter", onEnter);
    window.removeEventListener("dragover", onOver);
    window.removeEventListener("dragleave", onLeave);
    window.removeEventListener("drop", onDrop);
  });
}

/* ------------------------------------------------------------------ *
 * Fields
 * ------------------------------------------------------------------ */

function buildFields(ws) {
  const wrap = h("div", { class: "fields" });
  let pendingNumbers = [];

  const flushNumbers = () => {
    if (pendingNumbers.length === 2) {
      wrap.appendChild(h("div", { class: "field-grid-2" }, pendingNumbers));
    } else {
      pendingNumbers.forEach((fieldEl) => wrap.appendChild(fieldEl));
    }
    pendingNumbers = [];
  };

  (ws.tool.fields || []).forEach((field) => {
    if (field.type === "number") {
      pendingNumbers.push(buildField(ws, field));
      if (pendingNumbers.length === 2) flushNumbers();
      return;
    }
    flushNumbers();
    const built = buildField(ws, field);
    if (built) wrap.appendChild(built);
  });
  flushNumbers();
  return wrap;
}

function fieldNote(field) {
  const text = field.hint || field.note;
  return text ? h("p", { class: "field-note" }, text) : null;
}

function buildField(ws, field) {
  const id = "field-" + field.name;

  if (field.type === "note") {
    return h("p", { class: "field-note" }, field.text || "");
  }

  if (field.type === "file") {
    return buildExtraFileField(ws, field);
  }

  if (field.type === "select") {
    const select = h("select", { class: "control", id, name: field.name });
    if (field.optionsSource === "models") {
      select.appendChild(h("option", { value: "" }, "正在读取模型…"));
      select.disabled = true;
      ws.els.modelSelect = select;
      ws.els.modelDetails = h("p", { class: "field-note", id: "whisper-model-details", hidden: true });
      select.setAttribute("aria-describedby", "whisper-model-details");
    } else if (field.groups) {
      field.groups.forEach((group) => {
        const optgroup = h("optgroup", { label: group.label });
        group.options.forEach((option) =>
          optgroup.appendChild(h("option", { value: option.value }, option.label)));
        select.appendChild(optgroup);
      });
    } else {
      (field.options || []).forEach((option) =>
        select.appendChild(h("option", { value: option.value }, option.label)));
    }
    select.value = field.value !== undefined ? String(field.value) : "";
    select.addEventListener("change", () => {
      ws.values[field.name] = select.value;
      saveParams(ws);
      syncRun(ws);
    });
    ws.controls.set(field.name, { el: select, field });

    const label = h("label", { class: "field-label", for: id }, field.label);
    const isModel = field.optionsSource === "models";
    return h("div", { class: "field" },
      isModel ? h("div", { class: "field-head model-field-head" }, label,
        h("button", { type: "button", class: "engine-link", "data-models-open": "" }, "模型管理")) : label,
      select, fieldNote(field), isModel ? ws.els.modelDetails : null
    );
  }

  if (field.type === "range") {
    const output = h("output",
      { class: "field-value" },
      String(field.value ?? "") + (field.suffix || ""));
    const input = h("input",
      {
        class: "range",
        type: "range",
        id,
        name: field.name,
        min: field.min,
        max: field.max,
        step: field.step !== undefined ? field.step : 1,
        value: String(field.value ?? ""),
      });
    const refresh = () => {
      const min = Number(field.min);
      const max = Number(field.max);
      const value = Number(input.value);
      const fill = max > min ? ((value - min) / (max - min)) * 100 : 0;
      input.style.setProperty("--fill", fill.toFixed(1) + "%");
      output.textContent = input.value + (field.suffix || "");
    };
    input.addEventListener("input", () => {
      ws.values[field.name] = input.value;
      saveParams(ws);
      clearNumericInvalid(ws, field.name);
      refresh();
    });
    refresh();
    ws.values[field.name] = String(field.value ?? "");
    ws.controls.set(field.name, { el: input, field, refresh });

    return h("div", { class: "field field-range" },
      h("div", { class: "field-head" },
        h("label", { class: "field-label", for: id }, field.label),
        output
      ),
      input,
      fieldNote(field)
    );
  }

  if (field.type === "number") {
    const input = h("input",
      {
        class: "control",
        type: "number",
        id,
        name: field.name,
        min: field.min,
        max: field.max,
        step: field.step !== undefined ? field.step : 1,
        value: String(field.value ?? ""),
        inputmode: "decimal",
      });
    input.addEventListener("input", () => {
      ws.values[field.name] = input.value;
      saveParams(ws);
      clearNumericInvalid(ws, field.name);
      syncRun(ws);
    });
    ws.controls.set(field.name, { el: input, field });

    return h("div", { class: "field" },
      h("div", { class: "field-head" },
        h("label", { class: "field-label", for: id }, field.label),
        field.suffix ? h("span", { class: "field-value" }, field.suffix) : null
      ),
      input,
      fieldNote(field)
    );
  }

  if (field.type === "textarea") {
    const textarea = h("textarea",
      {
        class: "control",
        id,
        name: field.name,
        rows: field.rows || 4,
        placeholder: field.placeholder || "",
        "aria-required": field.required ? "true" : "false",
      });
    textarea.value = field.value !== undefined ? String(field.value) : "";
    ws.textDraft = bindTextDraft(ws.tool.id, textarea, value => {
      ws.values[field.name] = value;
      syncRun(ws);
      if (ws.tool.id === "markdown") updatePreviewState(ws);
    });
    ws.values[field.name] = textarea.value;
    ws.stopFns.push(ws.textDraft.dispose);
    ws.controls.set(field.name, { el: textarea, field });

    return h("div", { class: "field" },
      h("label", { class: "field-label", for: id }, field.label),
      textarea,
      ws.textDraft.panel,
      fieldNote(field)
    );
  }

  // default: text
  const input = h("input",
    {
      class: "control",
      type: "text",
      id,
      name: field.name,
      placeholder: field.placeholder || "",
      value: String(field.value ?? ""),
      maxlength: field.maxlength || null,
      "aria-required": field.required ? "true" : "false",
    });
  input.addEventListener("input", () => {
    ws.values[field.name] = input.value;
    saveParams(ws);
    syncRun(ws);
  });
  ws.controls.set(field.name, { el: input, field });

  return h("div", { class: "field" },
    h("label", { class: "field-label", for: id }, field.label),
    input,
    fieldNote(field)
  );
}

function buildExtraFileField(ws, field) {
  const id = "field-" + field.name;
  const input = h("input", { type: "file", hidden: true, id });
  if (field.accept) input.setAttribute("accept", field.accept);

  const defaultLabel = "选择 " + (field.accept ? field.accept + " 文件" : "文件");
  const button = h("button",
    {
      class: "file-slot",
      type: "button",
      "data-file-slot": field.name,
      onClick: () => input.click(),
    },
    defaultLabel);

  function selectStored(stored) {
    ws.extra[field.name] = stored;
    input.value = "";
    button.textContent = "已有字幕 · " + stored.label;
    button.title = "点击更换字幕 · " + stored.label;
    button.classList.add("is-filled");
  }

  if (ws.extra[field.name]) selectStored(ws.extra[field.name]);

  input.addEventListener("change", () => {
    const file = input.files && input.files[0];
    if (!file) return;
    const limit = field.maxBytes || MAX_FILE_BYTES;
    if (file.size > limit) {
      toast("「" + file.name + "」超过 " + uploadSize(limit) + " 上限，请压缩后再试。", { type: "error" });
      input.value = "";
      return;
    }
    // 副文件槽位同样要按 accept 校验类型，否则必然由后端 400 拒绝（audit-r2 P07b 同族）。
    if (!acceptsFile(file, field.accept)) {
      toast("不支持「" + file.name + "」：该字段接受 " + (field.accept || "任意文件") + "。", { type: "error" });
      input.value = "";
      return;
    }
    ws.extra[field.name] = file;
    button.textContent = file.name;
    button.title = file.name;
    button.classList.add("is-filled");
    syncRun(ws);
  });

  ws.extraSlots.set(field.name, { button, input, field, defaultLabel, selectStored });

  return h("div", { class: "field field-file" },
    h("label", { class: "field-label", for: id }, field.label + (field.maxBytes ? " · 上限 " + uploadSize(field.maxBytes) : "")),
    button,
    input,
    fieldNote(field)
  );
}

/* ------------------------------------------------------------------ *
 * Run state / validation
 * ------------------------------------------------------------------ */

/* 数字字段的客户端约束校验：把必然被后端 400 的值挡在请求之前。 */

function numericBoundHint(field) {
  const min = field.min !== undefined && field.min !== null ? Number(field.min) : null;
  const max = field.max !== undefined && field.max !== null ? Number(field.max) : null;
  if (min !== null && max !== null) return "需在 " + min + " 到 " + max + " 之间";
  if (min !== null) return "不能小于 " + min;
  if (max !== null) return "不能大于 " + max;
  return "请输入有效数字";
}

function clearNumericInvalid(ws, name) {
  const control = ws.controls.get(name);
  if (!control) return;
  const el = control.el;
  el.classList.remove("is-invalid");
  el.removeAttribute("aria-invalid");
  const host = el.closest ? el.closest(".field") : null;
  if (!host) return;
  const message = host.querySelector(".field-error");
  if (message) message.remove();
}

function markNumericInvalid(ws, name, text) {
  const control = ws.controls.get(name);
  if (!control) return;
  const el = control.el;
  el.classList.add("is-invalid");
  el.setAttribute("aria-invalid", "true");
  const host = el.closest ? el.closest(".field") : null;
  if (!host) return;
  let message = host.querySelector(".field-error");
  if (!message) {
    message = h("p", { class: "field-error", role: "alert" });
    // 颜色/字号取自设计令牌；不新增 CSS 文件也不硬编码颜色。
    message.style.color = "var(--danger)";
    message.style.fontSize = "11px";
    message.style.lineHeight = "1.5";
    message.style.margin = "6px 0 0";
    host.appendChild(message);
  }
  message.textContent = text;
}

/**
 * 提交前校验 number/range 控件：浏览器原生 validity 已能识别 min/max/step 越界，
 * 这里只负责挡住请求、给出中文就地提示并聚焦第一个非法字段。
 * @returns {boolean} true = 全部合法；false = 已提示并聚焦。
 */
function validateNumericFields(ws) {
  let firstInvalid = null;
  let firstMessage = "";
  for (const [name, control] of ws.controls) {
    const field = control.field || {};
    if (field.type !== "number" && field.type !== "range") continue;
    const el = control.el;
    if (!el) continue;
    const raw = String(el.value === undefined || el.value === null ? "" : el.value).trim();
    if (raw === "") continue;
    const valid = typeof el.checkValidity === "function" ? el.checkValidity() : true;
    if (valid) {
      clearNumericInvalid(ws, name);
      continue;
    }
    const text = "「" + field.label + "」" + numericBoundHint(field) +
      (field.suffix ? "（" + field.suffix + "）" : "") + "，请修改后重试。";
    markNumericInvalid(ws, name, text);
    if (!firstInvalid) {
      firstInvalid = el;
      firstMessage = text;
    }
  }
  if (!firstInvalid) return true;
  toast(firstMessage, { type: "error" });
  firstInvalid.focus();
  return false;
}

function missingRequirement(ws) {
  const { tool } = ws;
  if (hasBackgroundTask(ws)) return "";
  if (ws.video?.preflight.issue) return ws.video.preflight.issue;
  if (ws.batchPreview?.issue) return ws.batchPreview.issue;
  if (ws.els.uploadTotal && uploadTotal(ws) > MAX_FILE_BYTES) {
    return "本次文件合计超过 500 MiB，请移除文件或改用更小的文件。";
  }
  if (ws.engineIssue) return ws.engineIssue;
  if (tool.upload && !ws.files.length) {
    return "请先选择要处理的文件。";
  }
  if (ws.pdfPages && !ws.pdfPages.ready()) return "请等待 PDF 页码加载。";
  if (ws.els.modelSelect && !ws.modelReady) return "请先在模型管理中安装所选模型。";
  for (const field of tool.fields || []) {
    if (field.type === "file" && field.required && !ws.extra[field.name]) {
      return "请先选择「" + field.label + "」。";
    }
    if (field.required && field.type !== "file" && field.type !== "note") {
      const value = ws.values[field.name];
      if (value === undefined || String(value).trim() === "") {
        return "请先填写「" + field.label + "」。";
      }
    }
  }
  return "";
}

function syncRun(ws) {
  if (ws.els.uploadTotal) {
    const total = uploadTotal(ws);
    ws.els.uploadTotal.classList.toggle("field-error", total > MAX_FILE_BYTES);
    ws.els.uploadTotal.textContent = total > MAX_FILE_BYTES
      ? "本次提交合计 " + total.toLocaleString("zh-CN") + " B，超出 " + uploadSize(total - MAX_FILE_BYTES) +
        "（上限 500 MiB），请移除或更换文件。"
      : "本次提交合计 " + uploadSize(total) + " / 500 MiB";
  }
  if (ws.tool.id === "burn-subtitles") {
    ws.controls.get("encoding").el.closest(".field").hidden = Boolean(ws.extra.srt && !(ws.extra.srt instanceof File));
  }
  if (ws.els.modelSelect && ws.modelData) {
    const data = ws.modelData;
    const auto = automaticSpeechModel(data, ws.capabilities, ws.values.language);
    const label = auto === "qwen-asr" ? "Qwen3-ASR · 0.6B" :
      auto === "faster-base" ? "faster-whisper · base" : auto ? "Whisper " + auto : "暂无可用模型";
    ws.els.modelSelect.options[0].textContent = "自动（" + label + "）";
    const name = ws.speechModel = ws.values.model || auto;
    const fast = name === "faster-base";
    const cached = data.models.some(model => model.name === name && model.cached);
    const qwen = name === "qwen-asr";
    const output = ws.controls.get("qwen_output")?.el;
    const installed = key => data.qwen?.some(item => item.name === key && item.installed);
    const captions = qwen && output?.value === "subtitles";
    ws.els.modelSelect.closest(".field").querySelector(".field-note").hidden = qwen || fast || !name;
    const device = ws.controls.get("device")?.el;
    if (output) output.closest(".field").hidden = !qwen;
    if (device) {
      const container = device.closest(".field");
      container.hidden = !fast && !qwen;
      const labels = qwen ? ["CPU · BF16", "NVIDIA GPU · BF16（失败时改用 CPU）"] : null;
      for (const [i, opt] of [...device.options].entries()) {
        opt.dataset.label ??= opt.textContent;
        opt.textContent = labels?.[i] || opt.dataset.label;
      }
      container.querySelector(".field-note").textContent = qwen
        ? (installed("qwen-cuda") ? "显存不足时自动切换到 CPU。" : "使用 GPU 需另装 Qwen NVIDIA 加速组件，未安装时使用 CPU。")
        : ws.controls.get("device").field.note;
    }
    const language = ws.controls.get("language").el;
    const cantonese = language.querySelector('[value="yue"]');
    if (qwen && !cantonese) language.add(new Option("粤语", "yue"), 2);
    if (!qwen && cantonese) {
      if (language.value === "yue") {
        ws.values.language = language.value = "auto";
        saveParams(ws);
      }
      cantonese.remove();
    }
    ws.controls.get("segmentation").el.closest(".field").hidden = captions;
    ws.modelReady = qwen ? data.qwen_ready && (!captions || installed("qwen-align"))
      : fast ? data.fast_ready : cached && data.package_available !== false;
    ws.els.modelDetails.hidden = false;
    const gpu = device?.value === "cuda" && (!qwen || installed("qwen-cuda"));
    const hardware = gpu ? "NVIDIA GPU 优先" : "CPU";
    ws.els.modelDetails.textContent = !name ? "暂无可用模型，请打开模型管理安装或导入。"
      : qwen
      ? (data.qwen?.[0]?.compatible === false ? "请使用 Windows x64 Python 3.12 桌面版。"
        : !data.qwen_ready ? "请先在模型管理中安装 Qwen 运行库和识别模型。"
        : captions && !installed("qwen-align") ? "还需安装字幕对齐模型，也可以切换到纯文本。"
        : "Qwen3-ASR · " + hardware + (captions ? " · 文字和字幕" : " · 纯文本，不生成字幕"))
      : fast
      ? (data.fast_ready ? "faster-whisper · " + hardware + " · 文字和字幕" : "请先安装 faster-whisper 运行库与专用 base 模型。")
      : data.package_available === false ? "请先在模型管理中查看运行库安装方式。"
      : cached ? "Whisper " + name + " · 自动选择设备 · 文字和字幕" : name + " 尚未安装。请先打开模型管理，安装完成后再开始转写。";
  }
  if (ws.els.engineNote) {
    const values = ws.els.modelSelect ? { ...ws.values, model: ws.speechModel } : ws.values;
    const input = ws.els.modelSelect ? ws.files.find(f => !/\.wav$/i.test(f.name)) || ws.files[0] : ws.files[0];
    ws.engineIssue = toolIssue(ws.tool, ws.capabilities, values, input?.name);
    const message = ws.engineIssue || (ws.probeFailed ? "无法检测引擎状态" : "");
    ws.els.engineMessage.textContent = message;
    ws.els.engineNote.hidden = !message;
  }
  const button = ws.els.runBtn;
  if (!button) return;
  ws.els.inputTag.textContent = ws.batchPreview?.selectionLabel || (ws.files.length ? "已选 " + ws.files.length + " 个文件"
    : !ws.tool.upload ? "文本输入" : ws.tool.upload.multiple ? "支持多选" : "单个文件");
  if (ws.submitting) {
    button.disabled = true;
    return;
  }
  button.disabled = Boolean(missingRequirement(ws));
}

function focusFirstRequirement(ws) {
  const { tool } = ws;
  if (tool.upload && !ws.files.length) {
    if (ws.els.dropzone) ws.els.dropzone.focus();
    return;
  }
  for (const field of tool.fields || []) {
    if (field.type === "file" && field.required && !ws.extra[field.name]) {
      const slot = ws.extraSlots.get(field.name);
      if (slot) slot.button.focus();
      return;
    }
    if (field.required && field.type !== "file" && field.type !== "note") {
      const control = ws.controls.get(field.name);
      if (control) control.el.focus();
      return;
    }
  }
}

function setRunBusy(ws, busy) {
  const button = ws.els.runBtn;
  const cancel = ws.els.cancelBtn;
  if (!button) return;
  if (ws.els.appendBtn) ws.els.appendBtn.disabled = busy;
  if (ws.video) {
    ws.video.panel.inert = busy;
    ws.video.preflight.controls.inert = busy;
    ws.batchPreview.controls.inert = busy;
  }
  if (ws.els.newTask) ws.els.newTask.hidden = !busy || !ws.job.id;
  if (ws.tool.upload?.sequential || ws.job) {
    ws.controls.forEach(({ el }) => { el.disabled = busy; });
    if (busy) ws.els.queue?.querySelectorAll("button").forEach((item) => { item.disabled = true; });
    else if (ws.tool.upload?.multiple) renderFileState(ws);
  }
  if (busy) {
    button.dataset.originalLabel = ws.tool.primary;
    button.classList.add("is-busy");
    button.disabled = true;
    button.replaceChildren(spinner(15), document.createTextNode("处理中…"));
    if (cancel) {
      cancel.hidden = false;
      cancel.disabled = false;
    }
  } else {
    button.classList.remove("is-busy");
    button.replaceChildren(
      document.createTextNode(ws.tool.primary),
      iconEl("arrow-right", 16)
    );
    if (cancel) cancel.hidden = true;
    syncRun(ws);
  }
}

function bindRunHotkeys(ws, root) {
  root.addEventListener("keydown", (event) => {
    const mod = event.ctrlKey || event.metaKey;
    if (!mod || event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    if (ws.submitting || ws.destroyed) return;
    const missing = missingRequirement(ws);
    if (missing) {
      toast(missing, { type: "error" });
      focusFirstRequirement(ws);
      return;
    }
    run(ws);
  });
}

function cancelRun(ws) {
  if (!ws.submitting || !ws.abort) return;
  if (ws.job) {
    cancelMediaRun(ws);
    return;
  }
  ws.cancelled = true;
  if (ws.els.cancelBtn) ws.els.cancelBtn.disabled = true;
  try {
    ws.abort.abort();
  } catch {
    /* 已经结束的请求无需处理。 */
  }
}

async function cancelMediaRun(ws) {
  if (ws.conversionCancelling) return;
  ws.conversionCancelling = true;
  ws.cancelled = true;
  ws.els.cancelBtn.disabled = true;
  updateBusy(ws, { text: "正在取消…" });
  setStatusLine(ws.els.status, "正在取消…", "busy");
  try {
    // If the native upload passed its commit point, start resolves with an ID
    // even after abort(). In that case cancel the task and keep polling it.
    if (ws.job.upload && !ws.job.sent) ws.job.upload.abort();
    const taskId = ws.job.id || await ws.job.start;
    if (taskId) await cancelTask(ws.tool.id, taskId);
  } catch (error) {
    if (!ws.destroyed && ws.job.id && error.name !== "AbortError") {
      toast(error.message || "取消未确认，请在任务中心查看。", { type: "error" });
    }
  } finally {
    ws.conversionCancelling = false;
  }
}

function startElapsedTimer(ws, startedAt) {
  stopElapsedTimer(ws);
  ws.elapsedTimer = window.setInterval(() => {
    if (ws.destroyed || !ws.els.busyElapsed) return;
    ws.els.busyElapsed.textContent = "已用 " + fmtSeconds((performance.now() - startedAt) / 1000);
  }, 250);
}

function stopElapsedTimer(ws) {
  if (ws.elapsedTimer) {
    window.clearInterval(ws.elapsedTimer);
    ws.elapsedTimer = 0;
  }
}

/* ------------------------------------------------------------------ *
 * Submit
 * ------------------------------------------------------------------ */

function buildMultipart(ws, files = ws.files, values = ws.values) {
  const { tool } = ws;
  const form = new FormData();
  const fieldName = tool.upload.field;
  if (tool.upload.multiple) {
    files.forEach((file) => form.append(fieldName, file));
  } else if (files[0]) {
    form.append(fieldName, files[0]);
  }

  for (const field of tool.fields || []) {
    if (field.type === "note") continue;
    if (field.type === "file") {
      const extra = ws.extra[field.name];
      if (extra instanceof File) {
        form.append(field.name, extra);
      } else if (extra) {
        form.append(field.name + "_category", extra.category);
        form.append(field.name + "_name", extra.name);
      }
      continue;
    }
    const value = values[field.name];
    if (value !== undefined && String(value).trim() !== "") {
      form.append(field.name, String(value));
    }
  }

  form.append("tool", tool.id);
  if (tool.id === "transcribe" && ws.speechModel) form.set("model", ws.speechModel);
  form.append("tool_name", tool.name);
  if (ws.video && files.length === 1) for (const [name, value] of Object.entries(ws.video.values())) form.append(name, value);
  ws.pdfPages?.appendEdits(form);
  return form;
}

function buildJsonPayload(ws) {
  const { tool } = ws;
  const payload = {};
  for (const field of tool.fields || []) {
    if (field.type === "note" || field.type === "file") continue;
    const value = ws.values[field.name];
    if (value !== undefined) payload[field.name] = String(value);
  }
  payload.tool = tool.id;
  payload.tool_name = tool.name;
  return payload;
}

async function submitMultipart(ws, form = buildMultipart(ws), label = "", {
  endpoint = ws.tool.endpoint, signal = ws.abort?.signal,
} = {}) {
  return api.uploadXHR(endpoint, form, {
    signal,
    onProgress: (fraction) => {
      if (ws.destroyed || ws.conversionCancelling || signal?.aborted) return;
      const percent = Math.round(fraction * 100);
      const text = label + "正在上传文件… " + percent + "%";
      setStatusLine(ws.els.status, text, "busy");
      updateBusy(ws, { text });
    },
    onUploaded: () => {
      if (ws.job) ws.job.sent = true;
      if (ws.destroyed || ws.conversionCancelling || signal?.aborted) return;
      const text = label + "文件已上传，正在处理…";
      setStatusLine(ws.els.status, text, "busy");
      updateBusy(ws, { text });
    },
  });
}

async function startBackgroundTask(ws, endpoint) {
  const job = ws.job;
  if (!job.id && !job.start) {
    // Navigation stops polling only. Explicit cancellation can also stop a pending upload.
    const upload = job.upload = new AbortController();
    const form = buildMultipart(ws);
    const lease = ws.video?.preflight.claim();
    // Keep the original File for an explicit task retry. The probe ID is
    // consumed once and must never be stored as a retry parameter.
    let submission = form;
    if (lease) {
      submission = new FormData();
      for (const [key, value] of form) if (key !== "file") submission.append(key, value);
      submission.append("probe_id", lease);
      updateBusy(ws, { text: "正在提交预检文件…" });
      setStatusLine(ws.els.status, "正在提交预检文件…", "busy");
    }
    job.sent = Boolean(lease);
    job.start = submitMultipart(ws, submission, "", { endpoint, signal: upload.signal })
      .then(({ task_id: id }) => {
        if (!id) throw new Error("后端没有返回任务编号。");
        rememberTask(job, id);
        trackTask(id, form);
        return id;
      }).catch(error => {
        if (lease && error.code !== "network") ws.video.preflight.release(lease);
        throw error;
      }).finally(() => {
        job.upload = null;
        job.start = null;
      });
  }
  const id = job.id || await job.start;
  if (!ws.destroyed) ws.els.newTask.hidden = false;
  return id;
}

async function runMediaJob(ws) {
  const endpoint = ws.tool.id === "convert" ? api.CONVERSION_JOBS : ws.tool.endpoint + "/jobs";
  const taskId = await startBackgroundTask(ws, endpoint);
  const statusUrl = MEDIA_JOBS[ws.tool.id] + "/" + encodeURIComponent(taskId);
  while (!ws.destroyed) {
    let task;
    try {
      task = await api.getJSON(statusUrl, { signal: ws.abort.signal, cache: "no-store" });
    } catch (error) {
      if (!ws.destroyed && error.status === 404) rememberTask(ws.job, null);
      throw error;
    }
    if (ws.destroyed) return null;
    ws.conversionElapsed = task.elapsed_seconds;
    if (["done", "cancelled", "error"].includes(task.status)) {
      rememberTask(ws.job, null);
      if (task.status === "done") return task.result;
      if (task.status === "error") throw new Error(task.error || "转换失败，请重试。");
      ws.cancelled = true;
      throw new DOMException("Cancelled", "AbortError");
    }
    const progress = task.progress == null ? null : Math.floor(task.progress * 100);
    const text = task.status === "publishing" ? "正在保存结果，成品将保留…"
      : task.status === "cancelling" || ws.conversionCancelling ? "正在取消转换…"
      : task.stage === "preparing" ? "正在读取媒体信息…"
      : progress === null ? "正在转换 · 已处理 " + fmtSeconds(task.processed_seconds)
      : "正在转换… " + progress + "%";
    ws.els.cancelBtn.disabled = ws.conversionCancelling || task.status !== "processing";
    ws.els.busyElapsed.textContent = "已用 " + fmtSeconds(task.elapsed_seconds);
    updateBusy(ws, { text, progress, hint: "切换工具后任务仍会继续，返回此页可查看进度。" });
    setStatusLine(ws.els.status, text, "busy");
    await api.sleep(500, ws.abort.signal);
  }
  return null;
}

async function runTranscribe(ws) {
  const taskId = await startBackgroundTask(ws, ws.tool.endpoint);
  if (ws.destroyed) return null;
  try {
    const result = await api.pollTranscribe(taskId, {
      signal: ws.abort.signal,
      onUpdate: (data) => {
        if (ws.destroyed) return;
        if (Number.isFinite(data.elapsed_seconds)) {
          ws.conversionElapsed = data.elapsed_seconds;
          ws.els.busyElapsed.textContent = "已用 " + fmtSeconds(data.elapsed_seconds);
        }
        const estimate = Number(data.estimated_seconds) || 0;
        const progress = Number(data.progress) || 0;
        const percent = Math.max(0, Math.min(100, progress * 100));
        ws.els.cancelBtn.disabled = data.status !== "processing" || ws.conversionCancelling;
        if (ws.conversionCancelling || data.status === "cancelling" || data.status === "publishing" || data.stage === "queued") {
          const text = data.status === "publishing" ? "正在保存结果，成品将保留…" :
            ws.conversionCancelling || data.status === "cancelling" ? "正在取消转写…" : "正在排队，等待上一项识别完成…";
          updateBusy(ws, { text, hint: "", progress: null });
          setStatusLine(ws.els.status, text, "busy");
        } else if (data.stage === "aligning" || data.stage === "preparing") {
          const text = data.stage === "aligning" ? "正在对齐字幕…" : "正在检查组件并解码音频…";
          updateBusy(ws, { text, progress: data.measured ? percent : null, hint: "" });
          setStatusLine(ws.els.status, text, "busy");
        } else if (data.stage === "cpu_fallback") {
          updateBusy(ws, { text: "GPU 不可用，正在切换到 CPU…", progress: null, hint: "" });
        } else if (data.stage === "loading_model") {
          updateBusy(ws, {
            text: "正在加载语音模型…",
            progress: null,
            hint: "模型加载完成后会自动开始转写。",
          });
          setStatusLine(ws.els.status, "正在准备模型…", "busy");
        } else {
          const measured = data.measured ?? percent > 0;
          const text = measured ? "正在转写… " + Math.round(percent) + "%" : "正在转写音频…";
          updateBusy(ws, { text, progress: measured ? percent : null,
            hint: estimate ? "预计总耗时约 " + fmtSeconds(estimate) + "，实际用时取决于设备。" : "" });
          setStatusLine(ws.els.status, text, "busy");
        }
      },
    });
    if (!ws.destroyed) rememberTask(ws.job, null);
    return result;
  } catch (error) {
    if (!ws.destroyed && error.code === "task_cancelled") {
      ws.replaceRecording = true;
      rememberTask(ws.job, null);
      ws.cancelled = true;
      throw new DOMException("Cancelled", "AbortError");
    }
    if (!ws.destroyed && (error.status === 404 || error.code === "transcribe_failed")) {
      rememberTask(ws.job, null);
    }
    throw error;
  }
}

async function runImageQueue(ws, files, startedAt) {
  const batch = ws.imageBatch ||= { files: [], errors: new Map() };
  const single = files.length === 1 && ws.files.length === 1 && !batch.files.length;
  const values = { ...ws.values };
  let lastOutput = null;
  let completed = 0;
  for (const [index, file] of files.entries()) {
    if (ws.abort.signal.aborted || ws.destroyed) break;
    const label = single ? "" : (index + 1) + "/" + files.length + " · ";
    updateBusy(ws, { text: label + file.name, progress: index * 100 / files.length });
    try {
      const data = await submitMultipart(ws, buildMultipart(ws, [file], values), label);
      if (ws.destroyed) return;
      if (!data?.files?.length) throw new Error("没有生成输出文件。");
      batch.files.push(...data.files.map((output) => ({ ...output, batchSourceName: file.name })));
      batch.errors.delete(file);
      ws.files = ws.files.filter((queued) => queued !== file);
      lastOutput = data;
      completed += 1;
    } catch (error) {
      if (ws.destroyed) return;
      if (ws.abort.signal.aborted) break;
      batch.errors.set(file, error.message || "处理失败，请重试。");
    }
  }

  if (ws.destroyed) return;
  const elapsed = (performance.now() - startedAt) / 1000;
  if (single && lastOutput) {
    renderResult(ws, lastOutput, elapsed);
  } else if (batch.files.length) {
    renderResult(ws, { kind: "files", files: batch.files, imageBatch: true }, elapsed);
  } else if (ws.cancelled) {
    renderCancelled(ws, elapsed);
  } else {
    renderError(ws, new Error([...batch.errors.values()][0] || "没有生成输出文件。"), elapsed);
  }

  const remaining = ws.files.length;
  const counts = "本轮成功 " + completed + " 张" + (remaining ? " · 队列剩余 " + remaining + " 张" : "");
  const summary = ws.cancelled ? "队列已停止，服务器可能仍在处理当前文件。" + counts : counts;
  setStatusLine(ws.els.status, summary, completed ? "ok" : "error");
  if (ws.cancelled) toast("队列已停止，当前文件可能仍在处理。", { type: "info" });
  announce(summary);
  if (!remaining) ws.imageBatch = null;
  if (completed) {
    invalidateHistory();
    loadToolRecent(ws, { force: true });
  }
}

async function run(ws, retryFile = null) {
  if (ws.submitting || ws.destroyed) return;

  const missing = missingRequirement(ws);
  if (missing) {
    toast(missing, { type: "error" });
    focusFirstRequirement(ws);
    return;
  }
  // 数字字段越界时不发必然失败的请求（后端会 400）：就地提示并聚焦。
  if (!hasBackgroundTask(ws) && !validateNumericFields(ws)) return;

  const { tool } = ws;
  const batch = batchFor(tool.id);
  if (batch && ws.files.length > 1 && !hasBackgroundTask(ws)) {
    const params = fieldValueEntries(ws);
    if (tool.id === "transcribe") params.model = ws.speechModel;
    if (params.model === "qwen-asr" && params.qwen_output === "subtitles") params.segmentation = "pauses";
    if (batch.start(ws.files, params, ws.batchPreview?.selection())) {
      clearFiles(ws);
      resultMemory.delete(tool.id);
      renderEmptyResult(ws);
      batch.panel.scrollIntoView({ block: "nearest" });
      setStatusLine(ws.els.status, "", "");
    }
    return;
  }
  ws.submitting = true;
  ws.conversionElapsed = null;
  ws.deletedDuringRun.clear();
  ws.cancelled = false;
  ws.abort = new AbortController();
  const startedAt = ws.startedAt = performance.now();

  if (ws.els.dropzone) ws.els.dropzone.classList.add("is-disabled");
  if (ws.pdfPages) ws.pdfPages.panel.inert = true;
  setRunBusy(ws, true);
  setGlobalProgress(true);
  setStatusLine(ws.els.status, tool.upload ? "正在上传文件…" : "正在处理…", "busy");
  renderBusy(ws, {
    text: hasBackgroundTask(ws)
      ? "正在恢复任务…" : tool.upload ? "正在上传文件…" : "正在处理…",
    hint: "处理在本机完成，请保持页面打开。",
    progress: tool.custom === "transcribe" ? 0 : null,
  });
  if (!ws.job) startElapsedTimer(ws, startedAt);

  try {
    if (tool.upload?.sequential) {
      await runImageQueue(ws, retryFile ? [retryFile] : ws.files.slice(), startedAt);
      return;
    }
    let data;
    if (MEDIA_JOBS[tool.id]) {
      data = await runMediaJob(ws);
    } else if (tool.custom === "transcribe") {
      data = await runTranscribe(ws);
    } else if (tool.body === "json") {
      const payload = buildJsonPayload(ws);
      data = await api.postJSON(tool.endpoint, payload, {
        signal: ws.abort.signal,
      });
      if (tool.id === "markdown" && !ws.destroyed) {
        if (payload.text !== ws.values.text) {
          // Never replace the visible preview with a response for an older edit.
          const previous = resultMemory.get(tool.id);
          if (previous) renderResult(ws, previous.data, previous.elapsed, { focus: false });
          else {
            renderEmptyResult(ws);
            setStatusLine(ws.els.status, "输入已更改，请重新渲染预览。", "info");
          }
          return;
        }
        ws.previewSource = payload.text;
      }
    } else {
      data = await submitMultipart(ws);
    }
    if (ws.destroyed) return;

    const elapsed = ws.conversionElapsed ?? (performance.now() - startedAt) / 1000;
    let remaining = 0;
    if (tool.id === "subtitle-convert" && Array.isArray(data.converted_indices)) {
      const converted = new Set(data.converted_indices);
      ws.files = ws.files.filter((file, index) => !converted.has(index));
      remaining = ws.files.length;
      renderFileState(ws);
    }
    if (batch && ws.files.length === 1) {
      ws.completedSource = ws.files[0];
      ws.els.completedNote.hidden = false;
    }
    renderResult(ws, data, elapsed);
    const status = ws.job && ws.cancelled ? "任务已完成，成品已保留。" : remaining
      ? "已完成 · " + remaining + " 个文件待重试"
      : "已完成 · 用时 " + fmtSeconds(elapsed);
    setStatusLine(ws.els.status, status, "ok");
    if (tool.id !== "markdown") toast((data && data.__message) || "已完成", { type: "ok" });
    announce(tool.name + " 已完成");
    invalidateHistory();
    loadToolRecent(ws, { force: true });
  } catch (error) {
    if (ws.destroyed) return;
    const cancelled = error && error.name === "AbortError" && ws.cancelled;
    if (error && error.name === "AbortError" && !cancelled) return;
    const elapsed = ws.conversionElapsed ?? (performance.now() - startedAt) / 1000;
    if (cancelled) {
      const stopped = Boolean(ws.job);
      const message = stopped ? (tool.id === "transcribe" ? "转写已取消" : "转换已取消，未完成文件已清理。") : "已取消等待，服务器可能仍在处理。";
      renderCancelled(ws, elapsed, { stopped });
      setStatusLine(ws.els.status, message, "error");
      toast(message, { type: "info" });
      announce(message);
    } else {
      if (ws.job && ws.cancelled && (error.code === "network" || error.code === "desktop_unavailable")) {
        error.message = "取消状态待确认，请检查任务中心和历史记录后再提交。";
      }
      renderError(ws, error, elapsed);
      setStatusLine(ws.els.status, error.message || "处理失败", "error");
      toast(error.message || "处理失败，请重试。", { type: "error" });
    }
  } finally {
    if (!ws.destroyed) {
      ws.submitting = false;
      ws.deletedDuringRun.clear();
      ws.cancelled = false;
      ws.abort = null;
      setRunBusy(ws, false);
      setGlobalProgress(false);
      stopElapsedTimer(ws);
      if (ws.els.dropzone) ws.els.dropzone.classList.remove("is-disabled");
      if (ws.pdfPages) ws.pdfPages.panel.inert = false;
      if (tool.upload?.sequential) renderFileState(ws);
      syncRun(ws);
    }
  }
}

/* ------------------------------------------------------------------ *
 * Busy / result rendering
 * ------------------------------------------------------------------ */

function renderBusy(ws, { text, hint, progress = null }) {
  const body = ws.els.resultBody;
  if (!body) return;
  clear(body);

  const busyText = h("p", {}, text || "处理中…");
  const busyElapsed = h("p", { class: "muted" }, "已用 0.0s");
  const bar = h("div", { class: "progress", hidden: progress === null },
    h("div", { class: "progress-bar", style: { width: "0%" } }));
  const busyHint = h("p", { class: "muted" }, hint || "处理在本机完成，请保持页面打开。");

  ws.els.busyText = busyText;
  ws.els.busyElapsed = busyElapsed;
  ws.els.busyBar = bar;
  ws.els.busyBarFill = bar.firstElementChild;
  ws.els.busyHint = busyHint;

  body.appendChild(
    h("div", { class: "result-busy", role: "status", "aria-live": "polite" },
      spinner(22), busyText, busyElapsed, bar, busyHint)
  );
  updateBusy(ws, { progress });
}

function updateBusy(ws, { text, hint, progress } = {}) {
  if (text !== undefined && ws.els.busyText) ws.els.busyText.textContent = text;
  if (hint !== undefined && ws.els.busyHint) ws.els.busyHint.textContent = hint;
  if (progress !== undefined && ws.els.busyBar && ws.els.busyBarFill) {
    if (progress === null) {
      ws.els.busyBar.hidden = true;
    } else {
      ws.els.busyBar.hidden = false;
      ws.els.busyBarFill.style.width =
        Math.max(0, Math.min(100, Number(progress) || 0)).toFixed(1) + "%";
    }
  }
}

function resultTitle(ws, data) {
  const files = Array.isArray(data.files) ? data.files : [];
  const inputName = ws.files[0] ? ws.files[0].name : "";
  if (data.kind === "transcript") {
    const label = data.empty ? "未检测到语音" : data.segments?.length ? "文本与字幕" : "纯文本";
    return (data.filename || inputName || "转写结果") + " · " + label;
  }
  if (data.kind === "html") return "Markdown 渲染结果";
  if (data.kind === "fields") return "校验结果";
  if (data.kind === "text") {
    return files[0] ? files[0].name : inputName ? inputName + " · 文本" : "文本结果";
  }
  if (files.length === 1) {
    if (files[0].download_name) return files[0].download_name;
    return inputName && inputName !== files[0].name
      ? inputName + " → " + files[0].name
      : files[0].name;
  }
  if (files.length > 1) return files.length + " 个输出文件";
  return ws.tool.name + " 结果";
}

function synthMeta(data) {
  const files = Array.isArray(data.files) ? data.files : [];
  const meta = [];
  if (files.length === 1) {
    const file = files[0];
    const ext = extOf(file.name);
    if (ext) meta.push({ label: "格式", value: ext });
    if (Number.isFinite(file.size_bytes)) meta.push({ label: "大小", value: fmtBytes(file.size_bytes) });
  } else if (files.length > 1) {
    meta.push({ label: "文件", value: files.length + " 个" });
    const total = files.reduce((sum, file) => sum + (Number(file.size_bytes) || 0), 0);
    if (total) meta.push({ label: "合计", value: fmtBytes(total) });
  }
  return meta;
}

function resolvePreview(data) {
  const files = Array.isArray(data.files) ? data.files : [];
  const first = files[0] || null;
  const preview = data.preview || {};
  let type = preview.type || null;
  let url = preview.url || null;

  if (!type || type === "none" || type === "text") {
    if (first) {
      if (first.kind === "image") type = "image";
      else if (first.kind === "audio") type = "audio";
      else if (first.kind === "video") type = "video";
      else if (extOf(first.name) === "PDF") type = "pdf";
    }
    if (!type || type === "none" || type === "text") return null;
  }
  if (!url && first) url = first.inline_url || first.url;
  if (!url) return null;

  const box = h("div", { class: "result-preview" });
  if (type === "image") {
    box.appendChild(h("img", {
      src: url,
      alt: first ? first.name + " 预览" : "结果预览",
      loading: "lazy",
    }));
  } else if (type === "audio") {
    box.appendChild(h("audio", { controls: true, preload: "metadata", src: url }));
  } else if (type === "video") {
    box.appendChild(h("video", { controls: true, preload: "metadata", src: url }));
  } else if (type === "pdf") {
    box.appendChild(h("iframe", { src: url, title: "PDF 预览", loading: "lazy" }));
  } else {
    return null;
  }
  return box;
}

function buildResultFiles(files, { toolId, onDelete }) {
  if (!files || !files.length) return null;
  const wrap = h("div", { class: "result-files" });
  files.forEach((file) => {
    const name = subtitleDisplayName(file) || "文件";
    const canDelete = Boolean(onDelete && file.category && file.name);
    const row = h("div", { class: "file-row" },
      h("span", { class: "file-row-icon", "aria-hidden": "true" },
        iconEl(iconForFile(file), 18)),
      h("span", { class: "file-row-name", title: name }, file.batchSourceName || name),
      Number.isFinite(file.size_bytes)
        ? h("span", { class: "file-row-size" }, fmtBytes(file.size_bytes))
        : null,
      h("a",
        {
          class: "btn btn-secondary btn-sm",
          href: file.url || file.inline_url || "#",
          download: name,
          "aria-label": "下载 " + name,
        },
        iconEl("download", 14),
        "下载"),
      canDelete
        ? h("button",
            {
              class: "icon-btn file-row-delete",
              type: "button",
              title: "删除文件 " + name,
              "aria-label": "删除文件 " + name,
              onClick: () => onDelete(file),
            },
            iconEl("trash", 15))
        : null
    );
    const burn = subtitleBurnButton(toolId, file);
    const preview = typeof file.text_preview === "string" && file.text_preview;
    if (preview || burn) {
      wrap.append(h("div", { class: preview ? "result-file-with-preview" : null },
        row,
        burn ? h("div", { class: "result-file-actions" }, editButton(file), burn) : null,
        preview ? h("details", { class: "result-file-preview" },
          h("summary", {}, "字幕预览 · " + name),
          metaChips(file.meta || []),
          h("pre", { class: "result-text" }, preview)) : null));
    } else {
      wrap.appendChild(row);
    }
  });
  return wrap;
}

function buildToolbar(ws, data) {
  const toolbar = h("div", { class: "result-toolbar" });
  const text = typeof data.text === "string" ? data.text : "";

  if (text) {
    toolbar.appendChild(h("button",
      {
        class: "btn btn-ghost btn-sm",
        type: "button",
        onClick: () => copyWithToast(text, "已复制文本"),
      },
      iconEl("copy", 14),
      "复制文本"));
  }

  const srt = data.kind === "transcript" && !data.empty &&
    data.files?.find(file => /\.srt$/i.test(file.name) && file.url && file.available !== false);
  if (srt) {
    toolbar.appendChild(h("a",
      {
        class: "btn btn-ghost btn-sm",
        href: srt.url,
        download: subtitleDisplayName(srt),
      },
      iconEl("download", 14),
      "下载 SRT"));
  }

  if (data.imageBatch && data.files?.length) {
    const download = h("button", {
      class: "btn btn-secondary btn-sm",
      type: "button",
      "data-image-archive": "",
      disabled: ws.archivePending,
      onClick: async () => {
        if (ws.archivePending) return;
        ws.archivePending = true;
        download.disabled = true;
        download.textContent = "正在打包…";
        try {
          const result = await api.archiveImageBatch(ws.tool.id, data.files);
          const file = result.files[0];
          const link = h("a", { href: file.url, download: file.name, hidden: true });
          document.body.appendChild(link);
          link.click();
          link.remove();
          invalidateHistory();
          if (!ws.destroyed) loadToolRecent(ws, { force: true });
        } catch (error) {
          toast(error.message || "打包失败，请重试。", { type: "error" });
        } finally {
          ws.archivePending = false;
          const current = ws.els.resultBody.querySelector("[data-image-archive]");
          if (current) {
            current.disabled = false;
            current.replaceChildren(iconEl("download", 14), "下载 ZIP");
          }
        }
      },
    }, iconEl("download", 14), ws.archivePending ? "正在打包…" : "下载 ZIP");
    toolbar.appendChild(download);
  }

  return toolbar.children.length ? toolbar : null;
}

function buildSegments(data) {
  if (!Array.isArray(data.segments) || !data.segments.length) return null;
  const count = data.segments.length;
  const list = h("div", { class: "segments" });
  data.segments.forEach((segment) => {
    const text = String(segment.text || "").trim();
    list.appendChild(
      h("div", { class: "segment" },
        h("span", { class: "segment-time" }, fmtTimestamp(segment.start)),
        h("span", { class: "segment-text" }, text)
      )
    );
  });

  const toggle = h("button",
    {
      class: "btn btn-ghost btn-sm",
      type: "button",
      "aria-expanded": "true",
      onClick: () => {
        list.hidden = !list.hidden;
        toggle.setAttribute("aria-expanded", String(!list.hidden));
      },
    },
    iconEl("list", 14),
    "时间轴 · " + count + " 段");

  return h("div", { class: "result-segments-wrap" }, toggle, list);
}

function buildFieldRows(fields) {
  if (!fields || !fields.length) return null;
  const wrap = h("div", { class: "field-rows" });
  fields.forEach((field) => {
    const value = String(field.value === undefined || field.value === null ? "" : field.value);
    const label = field.label || "值";
    const row = h("div", { class: "field-row" },
      h("span", { class: "field-key" }, label),
      h("span", { class: "field-val mono" }, value),
      h("button",
        {
          class: "btn btn-ghost btn-sm",
          type: "button",
          "aria-label": "复制 " + label,
          onClick: () => copyWithToast(value, "已复制" + label),
        },
        iconEl("copy", 14),
        "复制")
    );
    wrap.appendChild(row);
  });
  return wrap;
}

function updatePreviewState(ws) {
  const card = ws.els.resultBody?.querySelector(".result-card .prose")?.closest(".result-card");
  if (!card) return;
  const stale = ws.values.text !== ws.previewSource;
  if (card.classList.contains("is-stale") === stale && !ws.els.status.classList.contains("is-busy")) return;
  card.classList.toggle("is-stale", stale);
  const badge = card.querySelector(".result-badge");
  badge.classList.toggle("is-ok", !stale);
  badge.textContent = stale ? "预览已过期" : "完成";
  setStatusLine(ws.els.status, stale ? "内容已更改，点击「渲染预览」更新结果。" : "预览已与输入一致", stale ? "info" : "ok");
}

function renderResult(ws, data, elapsed, { focus = true } = {}) {
  const body = ws.els.resultBody;
  if (!body) return;
  if (removeDeletedFiles(data, ws.deletedDuringRun) && isEmptyFileResult(data)) {
    resultMemory.delete(ws.tool.id);
    renderEmptyResult(ws);
    return;
  }
  clear(body);

  const kind = data && data.kind ? data.kind : "file";
  const files = Array.isArray(data.files) ? data.files : [];
  const isText = kind === "text" || kind === "html" || kind === "transcript";

  const card = h("div",
    {
      class: "result-card" + (isText ? " is-text" : ""),
      tabindex: "-1",
    },
    h("div", { class: "result-head" },
      h("span", { class: "result-badge is-ok" }, "完成"),
      h("span", { class: "result-title", title: resultTitle(ws, data) }, resultTitle(ws, data)),
      h("span", { class: "result-time" }, fmtSeconds(elapsed))
    )
  );

  const preview = data.imageBatch ? null : resolvePreview(data);
  if (preview) card.appendChild(preview);

  const meta = Array.isArray(data.meta) && data.meta.length ? data.meta : synthMeta(data);
  const chips = metaChips(meta);
  if (chips) card.appendChild(chips);
  if (Array.isArray(data.warnings) && data.warnings.length) {
    card.appendChild(h("ul", { class: "result-warnings", "aria-label": "处理提示" },
      data.warnings.map(message => h("li", {}, message))));
  }

  // WP4：结果文件可单独删除（磁盘文件 + 历史引用同步）。
  async function deleteResultFile(file) {
    if (!file || !file.category || !file.name) {
      toast("该文件缺少分类信息，无法删除。", { type: "error" });
      return;
    }
    const name = subtitleDisplayName(file);
    const confirmed = await confirmDialog({
      title: "删除输出文件",
      message: "确定删除「" + name + "」？文件会从磁盘移除，历史记录中的引用也会同步更新。",
      confirmLabel: "删除",
      danger: true,
    });
    if (!confirmed || ws.destroyed) return;
    try {
      await api.deleteOutputFile(file);
    } catch (error) {
      toast(error.message || "删除文件失败", { type: "error" });
      return;
    }
    if (ws.destroyed) return;
    refreshHistoryDrawer();
    toast("已删除文件：" + name, { type: "ok" });
  }

  if (kind === "html") {
    const prose = h("div", { class: "prose" });
    // 后端渲染的 Markdown HTML 不可信：先清洗再插入（禁 script/事件属性）。
    prose.innerHTML = sanitizeHtml(typeof data.html === "string" ? data.html : "");
    card.appendChild(prose);
  } else if (kind === "fields") {
    const rows = buildFieldRows(data.fields);
    if (rows) card.appendChild(rows);
  } else if (kind === "text" || kind === "transcript") {
    const text = typeof data.text === "string" ? data.text : "";
    if (text) card.appendChild(h("div", { class: "result-text" }, text));
    else if (kind === "transcript") {
      card.appendChild(h("p", { class: "muted" },
        "没有识别到语音内容。请确认音频中有人声、音量正常，或换用更大的模型重试。"));
    } else {
      card.appendChild(h("p", { class: "muted" }, "没有提取到文字内容。请确认文件包含可复制的文本层。"));
    }
    const toolbar = buildToolbar(ws, data);
    if (toolbar) card.appendChild(toolbar);
    if (kind === "transcript") {
      const segments = buildSegments(data);
      if (segments) card.appendChild(segments);
    }
    const fileList = buildResultFiles(files, { toolId: ws.tool.id, onDelete: deleteResultFile });
    if (fileList) card.appendChild(fileList);
  } else {
    const text = typeof data.text === "string" && data.text ? data.text : "";
    if (text) card.appendChild(h("div", { class: "result-text" }, text));
    const fileList = buildResultFiles(files, { toolId: ws.tool.id, onDelete: deleteResultFile });
    if (fileList) card.appendChild(fileList);
    const toolbar = buildToolbar(ws, data);
    if (toolbar) card.appendChild(toolbar);
  }

  const actions = h("div", { class: "result-actions" });
  if (files.length) {
    actions.appendChild(h("button",
      {
        class: "btn btn-ghost btn-sm",
        type: "button",
        onClick: () => copyWithToast(pathLabel(files[0]), "已复制文件路径"),
      },
      iconEl("copy", 14),
      "复制路径"));
    actions.appendChild(h("button",
      {
        class: "btn btn-ghost btn-sm",
        type: "button",
        onClick: async () => {
          try {
            await api.revealFile(files[0]);
            toast("已在文件夹中显示", { type: "ok" });
          } catch (error) {
            toast(error.message || "无法打开文件夹。", { type: "error" });
          }
        },
      },
      iconEl("folder", 14),
      "在文件夹中显示"));
  }
  actions.appendChild(h("button",
    {
      class: "btn btn-ghost btn-sm",
      type: "button",
      onClick: () => resetForAnotherRun(ws),
    },
    iconEl("refresh", 14),
    "再次使用"));
  card.appendChild(actions);

  body.appendChild(card);
  rememberResult(ws, data, elapsed);
  if (ws.tool.id === "markdown") updatePreviewState(ws);
  if (focus) {
    window.requestAnimationFrame(() => {
      if (ws.destroyed) return;
      card.focus({ preventScroll: true });
      card.scrollIntoView({ block: "nearest" });
    });
  }
}

function renderError(ws, error, elapsed) {
  const body = ws.els.resultBody;
  if (!body) return;
  clear(body);

  const message = error && error.message
    ? error.message
    : "处理失败，原因未知。请检查文件后重试。";

  const card = h("div",
    { class: "result-card is-error", tabindex: "-1", role: "alert" },
    h("div", { class: "result-head" },
      h("span", { class: "result-badge is-error" }, "失败"),
      h("span", { class: "result-title" }, "处理失败"),
      h("span", { class: "result-time" }, fmtSeconds(elapsed))
    ),
    h("p", { class: "result-error" }, message),
    h("div", { class: "result-actions" },
      h("button",
        {
          class: "btn btn-secondary btn-sm",
          type: "button",
          onClick: () => run(ws),
        },
        iconEl("refresh", 14),
        "重试"),
      h("span", { class: "muted" }, hasBackgroundTask(ws) ? "重试将继续查询原任务。" :
        ws.tool.upload && !ws.files.length ? "请重新选择文件，或从任务中心按原参数重试。" : "输入内容已保留，修复问题后可直接重试。")
    )
  );
  body.appendChild(card);
  window.requestAnimationFrame(() => {
    if (!ws.destroyed) card.focus({ preventScroll: true });
  });
}

function renderCancelled(ws, elapsed, { stopped = false } = {}) {
  const body = ws.els.resultBody;
  if (!body) return;
  clear(body);
  const card = h("div",
    { class: "result-card is-cancelled", tabindex: "-1", role: "status" },
    h("div", { class: "result-head" },
      h("span", { class: "result-badge is-cancelled" }, "已取消"),
      h("span", { class: "result-title" }, stopped ? (ws.tool.id === "transcribe" ? "转写已取消" : "转换已取消") : "已取消等待"),
      h("span", { class: "result-time" }, fmtSeconds(elapsed))
    ),
    h("p", { class: "result-cancelled" },
      stopped ? "未完成文件已清理，可以重新提交。" :
      "已停止等待，服务器可能仍在后台处理本次请求。输入与文件已保留，可以直接重试。"),
    h("div", { class: "result-actions" },
      h("button",
        {
          class: "btn btn-secondary btn-sm",
          type: "button",
          onClick: () => run(ws),
        },
        iconEl("refresh", 14),
        "重新运行")
    )
  );
  body.appendChild(card);
  window.requestAnimationFrame(() => {
    if (!ws.destroyed) card.focus({ preventScroll: true });
  });
}

function resetForAnotherRun(ws) {
  if (ws.submitting) return;
  ws.files = [];
  ws.imageBatch = null;
  ws.extra = {};
  ws.extraSlots.forEach((slot) => {
    slot.input.value = "";
    slot.button.textContent = slot.defaultLabel;
    slot.button.classList.remove("is-filled");
    slot.button.removeAttribute("title");
  });
  (ws.tool.fields || []).forEach((field) => {
    if (field.type === "note" || field.type === "file") return;
    const control = ws.controls.get(field.name);
    if (!control) return;
    const value = field.value !== undefined ? String(field.value) : "";
    control.el.value = value;
    ws.values[field.name] = value;
    if (control.refresh) control.refresh();
  });
  if (ws.els.modelSelect && ws.els.modelSelect.options.length && !ws.els.modelSelect.disabled) {
    ws.els.modelSelect.value = "";
  }
  resultMemory.delete(ws.tool.id);
  ws.previewSource = undefined;
  ws.textDraft?.changed();
  saveParams(ws);
  setStatusLine(ws.els.status, "", "");
  renderFileState(ws);
  renderEmptyResult(ws);
  if (ws.els.dropzone) ws.els.dropzone.focus();
  announce("已重置，可以重新选择文件");
}

/* ------------------------------------------------------------------ *
 * Help / recent / model options / cleanup
 * ------------------------------------------------------------------ */

function showHelp(ws) {
  const tool = ws.tool;
  const parts = [tool.desc, "引擎 " + (tool.id === "transcribe" ? "Whisper / Qwen" : tool.engine)];
  if (tool.acceptLabel) parts.push("输入 " + tool.acceptLabel);
  if (tool.outputHint) parts.push("输出 " + tool.outputHint);
  toast(parts.join(" · "), { type: "info", duration: 6000 });
}

function buildToolRecent(ws) {
  const count = h("span", { class: "group-count" }, "");
  const list = h("div", { class: "tool-recent-list" });
  const section = h("section", { class: "tool-recent", hidden: true },
    h("div", { class: "group-head" },
      h("span", { class: "group-name" }, "最近记录"),
      count,
      h("button", { class: "section-link", type: "button", onClick: openHistory }, "全部记录", iconEl("arrow-right", 16))
    ),
    list
  );
  ws.els.toolRecent = section;
  ws.els.recentList = list;
  ws.els.recentCount = count;
  return section;
}

async function loadToolRecent(ws, { force = false } = {}) {
  if (!ws.els.toolRecent) return;
  try {
    const items = force ? await getHistoryItems({ force: true }) : await getHistoryItems();
    if (ws.destroyed) return;
    const mine = items.filter((item) => item.tool === ws.tool.id).slice(0, 3);
    if (!mine.length) {
      ws.els.toolRecent.hidden = true;
      return;
    }
    ws.els.recentCount.textContent = mine.length + " 条";
    renderHistoryList(ws.els.recentList, mine, { removable: false });
    ws.els.toolRecent.hidden = false;
  } catch {
    if (ws.els.toolRecent) ws.els.toolRecent.hidden = true;
  }
}

async function loadModelOptions(ws) {
  const select = ws.els.modelSelect;
  if (!select) return;
  try {
    const data = await api.fetchModels();
    if (ws.destroyed || !select.isConnected) return;
    const models = Array.isArray(data && data.models) ? data.models : [];
    ws.modelData = { ...data, models };
    select.replaceChildren();
    select.appendChild(h("option", { value: "" }, "自动"));
    const saved = readParams(ws.tool.id);
    const savedModel = saved.model;
    models.forEach((model) => {
      const label = model.name + (model.cached
        ? " · 已缓存"
        : " · 未安装" + (model.size_mb ? " " + modelSizeLabel(model.size_mb) : ""));
      select.appendChild(h("option", { value: model.name }, label));
    });
    if (data.qwen?.length || data.qwen_ready || savedModel === "qwen-asr") {
      select.appendChild(h("option", { value: "qwen-asr" },
        "Qwen3-ASR · 0.6B" + (data.qwen_ready ? " · 可用" : " · 未安装")));
    }
    if (data.fast?.length || data.fast_ready || savedModel === "faster-base") {
      select.appendChild(h("option", { value: "faster-base" },
        "faster-whisper · base" + (data.fast_ready ? " · 可用" : " · 未安装")));
    }
    select.disabled = ws.submitting;
    if ((!savedModel || savedModel === "qwen-asr") && saved.language === "yue") {
      const lang = ws.controls.get("language").el;
      if (!lang.querySelector('[value="yue"]')) lang.add(new Option("粤语", "yue"), 2);
      ws.values.language = lang.value = "yue";
    }
    const canRestore = savedModel &&
      Array.from(select.options).some((option) => option.value === savedModel);
    select.value = canRestore ? savedModel : "";
    ws.values.model = select.value;
    syncRun(ws);
  } catch {
    if (ws.destroyed || !select.isConnected) return;
    ws.modelData = null;
    ws.modelReady = false;
    select.replaceChildren(h("option", { value: "" }, "模型列表读取失败"));
    select.disabled = true;
    ws.els.modelDetails.hidden = false;
    ws.els.modelDetails.textContent = "打开模型管理重试。";
    syncRun(ws);
  }
}

function cleanupWorkspace(ws) {
  if (ws.pdfPages) pdfDraft = ws.pdfPages.snapshot();
  if (ws.tool.upload?.sequential && ws.files.length) {
    imageQueueMemory.set(ws.tool.id, { files: ws.files, batch: ws.imageBatch, paused: ws.submitting });
    const files = ws.imageBatch?.files;
    if (ws.submitting && files?.length) {
      const data = { kind: "files", files, imageBatch: true };
      removeDeletedFiles(data, ws.deletedDuringRun);
      if (files.length) rememberResult(ws, data, (performance.now() - ws.startedAt) / 1000);
    }
  }
  ws.destroyed = true;
  if (activeWorkspace === ws) activeWorkspace = null;
  if (ws.abort) {
    try { ws.abort.abort(); } catch { /* noop */ }
    ws.abort = null;
  }
  stopElapsedTimer(ws);
  // 路由离开时 run() 的 finally 会因 ws.destroyed 跳过，这里兜底复位顶部进度条，
  // 避免 #globalProgress 常驻「进行中」（audit-r2 P2）。
  setGlobalProgress(false);
  ws.stopFns.forEach((fn) => {
    try { fn(); } catch { /* noop */ }
  });
  ws.stopFns = [];
  ws.objectUrls.forEach((url) => URL.revokeObjectURL(url));
  ws.objectUrls.clear();
  ws.thumbUrl = null;
}
