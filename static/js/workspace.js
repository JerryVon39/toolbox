/**
 * workspace.js — the generic tool workbench: dropzone + file queue +
 * registry-driven fields + run button + result rendering.
 *
 * Everything is driven by one registry entry (docs/TOOLS.md); no per-tool
 * page code except the transcription polling flow (`custom: "transcribe"`).
 */

import { getTool, getGroup } from "./registry.js";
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
  downloadSrt,
  iconForFile,
  confirmDialog,
} from "./ui.js";
import { closeHistory, getHistoryItems, renderHistoryList, invalidateHistory, refreshHistoryDrawer } from "./history.js";
import { sanitizeHtml } from "./sanitize.js";
import { getPreference, savePreference } from "./preferences.js";
import { SUBTITLE_SELECTED_EVENT, subtitleBurnButton, subtitleDisplayName, takeSelectedSubtitle } from "./subtitle-handoff.js";

const MAX_FILE_BYTES = 500 * 1024 * 1024;
const MAX_QUEUE = 50;
const RESULT_MEMORY_LIMIT = 20;

/** 工具页结果在一次页面会话内保留，路由来回切换后仍可见（P2-14）。 */
const resultMemory = new Map();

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
  return accept.split(",").some((raw) => {
    const rule = raw.trim().toLowerCase();
    if (!rule) return false;
    if (rule.startsWith(".")) return name.endsWith(rule);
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
  savePreference("params." + ws.tool.id, fieldValueEntries(ws));
}

function applySavedParams(ws) {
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
  resultMemory.set(id, { data, elapsed });
  while (resultMemory.size > RESULT_MEMORY_LIMIT) {
    resultMemory.delete(resultMemory.keys().next().value);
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
  const ws = {
    tool,
    group: getGroup(tool.group),
    files: [],
    extra: subtitle ? { srt: subtitle } : {},
    values: {},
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

  for (const field of tool.fields || []) {
    if (field.type === "note" || field.type === "file") continue;
    ws.values[field.name] = field.value !== undefined ? String(field.value) : "";
  }

  const root = buildView(ws);
  container.replaceChildren(root);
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

  if (tool.fields && tool.fields.some((field) => field.optionsSource === "models")) {
    loadModelOptions(ws);
  }
  loadToolRecent(ws);

  const remembered = resultMemory.get(tool.id);
  if (remembered) {
    renderResult(ws, remembered.data, remembered.elapsed, { focus: false });
  }

  return () => cleanupWorkspace(ws);
}

function buildView(ws) {
  const { tool, group } = ws;
  const root = h("section", { class: "tool-view", "data-tool": tool.id });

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
      h("p", { class: "eyebrow" },
        h("span", { class: "eyebrow-code" }, group ? group.code : "TOOL"),
        " " + (group ? group.name : "") + " / " + (group ? group.en : "")
      ),
      h("div", { class: "tool-title-row" },
        h("h1", { class: "tool-title", tabindex: "-1" }, tool.name),
        helpBtn
      ),
      h("p", { class: "tool-desc" }, tool.desc),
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
    specItem("引擎", tool.engine),
  ];
  (tool.extraSpecs || []).forEach((spec) => specs.push(specItem(spec.label, spec.value)));
  specs.push(specItem("上限", tool.upload ? fmtBytes(tool.upload.maxBytes || MAX_FILE_BYTES) : "—"));
  return specs;
}

function buildInputPanel(ws) {
  const { tool } = ws;
  const body = h("div", { class: "panel-body" });

  if (tool.upload) {
    body.appendChild(buildDropzone(ws));
  } else {
    body.appendChild(
      h("p", { class: "field-note" },
        "这个工具不需要文件，填写下面的内容后即可开始。结果会显示在右侧，并记录到历史中。")
    );
  }

  if (tool.fields && tool.fields.length) {
    body.appendChild(buildFields(ws));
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
    "取消");

  const runHint = h("span", { class: "run-hint" },
    (tool.outputHint ? "输出到 " + tool.outputHint : "结果不写入磁盘") +
    " · Ctrl/⌘+Enter 运行");

  const status = h("p", { class: "status-line", "data-status": "", hidden: true });

  ws.els.runBtn = runBtn;
  ws.els.cancelBtn = cancelBtn;
  ws.els.status = status;

  body.append(h("div", { class: "run-bar" }, runBtn, cancelBtn, runHint), status);

  return h("section", { class: "panel panel-input" },
    h("header", { class: "panel-head" },
      h("h2", { class: "panel-title" }, "输入"),
      h("span", { class: "panel-tag" }, "INPUT")
    ),
    body
  );
}

function buildResultPanel(ws) {
  const body = h("div", { class: "panel-body", "data-result": "" });
  ws.els.resultBody = body;
  renderEmptyResult(ws);
  return h("section", { class: "panel panel-result" },
    h("header", { class: "panel-head" },
      h("h2", { class: "panel-title" }, "结果"),
      h("span", { class: "panel-tag" }, "RESULT")
    ),
    body
  );
}

function renderEmptyResult(ws) {
  if (!ws.els.resultBody) return;
  clear(ws.els.resultBody);
  const hasUpload = Boolean(ws.tool.upload);
  const text = hasUpload
    ? "选择文件并开始处理，结果会显示在这里，可在「历史」中找回。"
    : "填写内容并开始处理，结果会显示在这里，可在「历史」中找回。";
  ws.els.resultBody.appendChild(
    emptyState({ icon: ws.tool.icon, title: "还没有结果", text })
  );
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
    "还可继续添加文件，或拖拽排序");
  ws.els.queue = queue;
  ws.els.queueNote = note;
  ws.els.multiple = true;

  return h("div", { class: "dropzone-multi" }, dropzone, queue, note);
}

function handleFiles(ws, list) {
  if (ws.submitting || ws.destroyed) return;
  const incoming = (list || []).filter(Boolean);
  if (!incoming.length) return;
  if (!ws.tool.upload) return;

  const { multiple, maxBytes = MAX_FILE_BYTES, maxFiles = MAX_QUEUE } = ws.tool.upload;
  const accepted = [];

  for (const file of incoming) {
    if (file.size > maxBytes) {
      toast("「" + file.name + "」超过 " + fmtBytes(maxBytes) + " 上限。", { type: "error" });
      continue;
    }
    if (!acceptsFile(file, ws.tool.accept)) {
      toast("不支持「" + file.name + "」：该工具接受 " + (ws.tool.acceptLabel || "指定格式") + "。", { type: "error" });
      continue;
    }
    accepted.push(file);
  }
  if (!accepted.length) return;

  if (!multiple) {
    ws.files = [accepted[0]];
    if (accepted.length > 1) {
      toast("该工具一次只处理一个文件，已使用第一个文件。", { type: "info" });
    }
  } else {
    ws.files.push(...accepted);
    if (ws.files.length > maxFiles) {
      ws.files = ws.files.slice(0, maxFiles);
      toast("一次最多添加 " + maxFiles + " 个文件，多余文件已忽略。", { type: "error" });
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
  }

  syncRun(ws);
}

function buildQueueItem(ws, file, index) {
  const remove = h("button",
    {
      class: "file-queue-remove icon-btn",
      type: "button",
      title: "移除 " + file.name,
      "aria-label": "移除 " + file.name,
      onClick: (event) => {
        event.stopPropagation();
        if (ws.submitting) return;
        ws.files.splice(index, 1);
        renderFileState(ws);
      },
    },
    iconEl("x", 14));

  const item = h("li",
    {
      class: "file-queue-item",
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
        if (ws.submitting || from === null || from === undefined || from === index) return;
        const [moved] = ws.files.splice(from, 1);
        ws.files.splice(index, 0, moved);
        renderFileState(ws);
      },
    },
    h("span", { class: "file-queue-name" }, file.name),
    h("span", { class: "file-queue-size" }, fmtBytes(file.size)),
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

    return h("div", { class: "field" },
      h("label", { class: "field-label", for: id }, field.label),
      select,
      fieldNote(field)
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
    textarea.addEventListener("input", () => {
      ws.values[field.name] = textarea.value;
      saveParams(ws);
      syncRun(ws);
    });
    ws.controls.set(field.name, { el: textarea, field });

    return h("div", { class: "field" },
      h("label", { class: "field-label", for: id }, field.label),
      textarea,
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
    if (file.size > MAX_FILE_BYTES) {
      toast("「" + file.name + "」超过 500 MB 上限，请压缩后再试。", { type: "error" });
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
    h("label", { class: "field-label", for: id }, field.label),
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
  if (tool.upload && !ws.files.length) {
    return "请先选择要处理的文件。";
  }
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
  const button = ws.els.runBtn;
  if (!button) return;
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
    if (!mod || event.key !== "Enter") return;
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
  ws.cancelled = true;
  if (ws.els.cancelBtn) ws.els.cancelBtn.disabled = true;
  try {
    ws.abort.abort();
  } catch {
    /* 已经结束的请求无需处理。 */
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

function buildMultipart(ws) {
  const { tool } = ws;
  const form = new FormData();
  const fieldName = tool.upload.field;
  if (tool.upload.multiple) {
    ws.files.forEach((file) => form.append(fieldName, file, file.name));
  } else if (ws.files[0]) {
    form.append(fieldName, ws.files[0], ws.files[0].name);
  }

  for (const field of tool.fields || []) {
    if (field.type === "note") continue;
    if (field.type === "file") {
      const extra = ws.extra[field.name];
      if (extra instanceof File) {
        form.append(field.name, extra, extra.name);
      } else if (extra) {
        form.append(field.name + "_category", extra.category);
        form.append(field.name + "_name", extra.name);
      }
      continue;
    }
    const value = ws.values[field.name];
    if (value !== undefined && String(value).trim() !== "") {
      form.append(field.name, String(value));
    }
  }

  form.append("tool", tool.id);
  form.append("tool_name", tool.name);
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

async function submitMultipart(ws) {
  return api.uploadXHR(ws.tool.endpoint, buildMultipart(ws), {
    signal: ws.abort ? ws.abort.signal : undefined,
    onProgress: (fraction) => {
      if (ws.destroyed) return;
      const percent = Math.round(fraction * 100);
      setStatusLine(ws.els.status, "正在上传文件… " + percent + "%", "busy");
      updateBusy(ws, { text: "正在上传文件… " + percent + "%" });
    },
    onUploaded: () => {
      if (ws.destroyed) return;
      setStatusLine(ws.els.status, "文件已上传，正在处理…", "busy");
      updateBusy(ws, { text: "文件已上传，正在处理…" });
    },
  });
}

async function runTranscribe(ws) {
  const { tool } = ws;
  const form = new FormData();
  form.append(tool.upload.field, ws.files[0], ws.files[0].name);
  const model = ws.values.model;
  if (model && String(model).trim()) form.append("model", String(model));
  form.append("tool", tool.id);
  form.append("tool_name", tool.name);

  updateBusy(ws, { text: "正在上传文件…", progress: 0 });
  const start = await api.uploadXHR(tool.endpoint, form, {
    signal: ws.abort ? ws.abort.signal : undefined,
    onProgress: (fraction) => {
      if (ws.destroyed) return;
      const percent = Math.round(fraction * 100);
      setStatusLine(ws.els.status, "正在上传文件… " + percent + "%", "busy");
      updateBusy(ws, { text: "正在上传文件… " + percent + "%", progress: percent });
    },
    onUploaded: () => {
      if (!ws.destroyed) updateBusy(ws, { text: "已上传，正在准备模型…", progress: 1 });
    },
  });

  const taskId = start && start.task_id;
  if (!taskId) throw new Error("后端没有返回任务编号，无法查询转写进度，请重试。");

  const estimate = Number(start.estimated_seconds) || 0;
  updateBusy(ws, {
    text: "正在准备 Whisper 模型…",
    progress: 2,
    hint: estimate
      ? "预计约 " + fmtSeconds(estimate) + "，首次使用未缓存模型需要先下载。请保持页面打开。"
      : "首次使用未缓存模型需要先下载。请保持页面打开。",
  });
  setStatusLine(ws.els.status, "正在准备模型…", "busy");

  return api.pollTranscribe(taskId, {
    signal: ws.abort ? ws.abort.signal : undefined,
    onUpdate: (data) => {
      if (ws.destroyed) return;
      const progress = Number(data.progress) || 0;
      const percent = Math.max(0, Math.min(100, progress * 100));
      if (data.stage === "loading_model") {
        updateBusy(ws, {
          text: "正在准备 Whisper 模型（首次使用需下载）…",
          progress: 0,
        });
        setStatusLine(ws.els.status, "正在准备模型…", "busy");
      } else {
        updateBusy(ws, {
          text: "正在转写音频… " + Math.round(percent) + "%",
          progress: percent,
        });
        setStatusLine(ws.els.status, "正在转写… " + Math.round(percent) + "%", "busy");
      }
    },
  });
}

async function run(ws) {
  if (ws.submitting || ws.destroyed) return;

  const missing = missingRequirement(ws);
  if (missing) {
    toast(missing, { type: "error" });
    focusFirstRequirement(ws);
    return;
  }
  // 数字字段越界时不发必然失败的请求（后端会 400）：就地提示并聚焦。
  if (!validateNumericFields(ws)) return;

  const { tool } = ws;
  ws.submitting = true;
  ws.cancelled = false;
  ws.abort = new AbortController();
  const startedAt = performance.now();

  if (ws.els.dropzone) ws.els.dropzone.classList.add("is-disabled");
  setRunBusy(ws, true);
  setGlobalProgress(true);
  setStatusLine(ws.els.status, tool.upload ? "正在上传文件…" : "正在处理…", "busy");
  renderBusy(ws, {
    text: tool.upload ? "正在上传文件…" : "正在处理…",
    hint: "处理在本机完成，请保持页面打开。",
    progress: tool.custom === "transcribe" ? 0 : null,
  });
  startElapsedTimer(ws, startedAt);

  try {
    let data;
    if (tool.custom === "transcribe") {
      data = await runTranscribe(ws);
    } else if (tool.body === "json") {
      data = await api.postJSON(tool.endpoint, buildJsonPayload(ws), {
        signal: ws.abort.signal,
      });
    } else {
      data = await submitMultipart(ws);
    }
    if (ws.destroyed) return;

    const elapsed = (performance.now() - startedAt) / 1000;
    let remaining = 0;
    if (tool.id === "subtitle-convert" && Array.isArray(data.converted_indices)) {
      const converted = new Set(data.converted_indices);
      ws.files = ws.files.filter((file, index) => !converted.has(index));
      remaining = ws.files.length;
      renderFileState(ws);
    }
    renderResult(ws, data, elapsed);
    const status = remaining
      ? "已完成 · " + remaining + " 个文件待重试"
      : "已完成 · 用时 " + fmtSeconds(elapsed);
    setStatusLine(ws.els.status, status, "ok");
    toast((data && data.__message) || "已完成", { type: "ok" });
    announce(tool.name + " 已完成");
    invalidateHistory();
    loadToolRecent(ws, { force: true });
  } catch (error) {
    if (ws.destroyed) return;
    const cancelled = error && error.name === "AbortError" && ws.cancelled;
    if (error && error.name === "AbortError" && !cancelled) return;
    const elapsed = (performance.now() - startedAt) / 1000;
    if (cancelled) {
      renderCancelled(ws, elapsed);
      setStatusLine(ws.els.status, "已取消等待，服务器可能仍在处理。", "error");
      toast("已取消等待，服务器可能仍在处理。", { type: "info" });
      announce("已取消等待");
    } else {
      renderError(ws, error, elapsed);
      setStatusLine(ws.els.status, error.message || "处理失败", "error");
      toast(error.message || "处理失败，请重试。", { type: "error" });
    }
  } finally {
    if (!ws.destroyed) {
      ws.submitting = false;
      ws.cancelled = false;
      ws.abort = null;
      setRunBusy(ws, false);
      setGlobalProgress(false);
      stopElapsedTimer(ws);
      if (ws.els.dropzone) ws.els.dropzone.classList.remove("is-disabled");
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
    return (data.filename || inputName || "转写结果") + " · 文本与字幕";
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
      h("span", { class: "file-row-name", title: name }, name),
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
        burn ? h("div", { class: "result-file-actions" }, burn) : null,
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

  if (data.kind === "transcript" && Array.isArray(data.segments) && data.segments.length) {
    const filename = (data.filename ? String(data.filename).replace(/\.[^.]+$/, "") : "transcript") + ".srt";
    toolbar.appendChild(h("button",
      {
        class: "btn btn-ghost btn-sm",
        type: "button",
        onClick: () => downloadSrt(data.segments, filename),
      },
      iconEl("download", 14),
      "下载 SRT"));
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

function renderResult(ws, data, elapsed, { focus = true } = {}) {
  const body = ws.els.resultBody;
  if (!body) return;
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

  const preview = resolvePreview(data);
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
    const list = Array.isArray(data.files) ? data.files : [];
    const index = list.indexOf(file);
    if (index > -1) list.splice(index, 1);
    data.files = list;
    const deletedUrl = file.inline_url || file.url || "";
    if (data.preview && deletedUrl && data.preview.url === deletedUrl) data.preview = null;
    refreshHistoryDrawer();
    renderResult(ws, data, elapsed, { focus: false });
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
      h("span", { class: "muted" }, "输入内容已保留，修复问题后可直接重试。")
    )
  );
  body.appendChild(card);
  window.requestAnimationFrame(() => {
    if (!ws.destroyed) card.focus({ preventScroll: true });
  });
}

function renderCancelled(ws, elapsed) {
  const body = ws.els.resultBody;
  if (!body) return;
  clear(body);
  const card = h("div",
    { class: "result-card is-cancelled", tabindex: "-1", role: "status" },
    h("div", { class: "result-head" },
      h("span", { class: "result-badge is-cancelled" }, "已取消"),
      h("span", { class: "result-title" }, "已取消等待"),
      h("span", { class: "result-time" }, fmtSeconds(elapsed))
    ),
    h("p", { class: "result-cancelled" },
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
  const parts = [tool.desc, "引擎 " + tool.engine];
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
      count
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
    const current = data && data.current ? data.current : "";
    select.replaceChildren();
    select.appendChild(h("option", { value: "" },
      current ? "自动（当前 " + current + "）" : "自动（首次转写时加载）"));
    models.forEach((model) => {
      const label = model.name + (model.cached
        ? " · 已缓存"
        : " · 需下载" + (model.size_mb ? " " + modelSizeLabel(model.size_mb) : ""));
      select.appendChild(h("option", { value: model.name }, label));
    });
    select.disabled = false;
    const savedModel = readParams(ws.tool.id).model;
    const canRestore = savedModel &&
      Array.from(select.options).some((option) => option.value === savedModel);
    select.value = canRestore ? savedModel : "";
    ws.values.model = select.value;
    syncRun(ws);
  } catch {
    if (ws.destroyed || !select.isConnected) return;
    select.replaceChildren(h("option", { value: "" }, "自动（模型列表读取失败）"));
    ["tiny", "base", "small", "medium", "large-v3", "turbo"].forEach((name) => {
      select.appendChild(h("option", { value: name }, name));
    });
    select.disabled = false;
    select.value = "";
    syncRun(ws);
  }
}

function cleanupWorkspace(ws) {
  ws.destroyed = true;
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
