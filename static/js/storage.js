/**
 * storage.js — WP4 存储管理面板（输出文件 / 临时上传 / 历史记录）。
 *
 * 纯前端模块：
 *   * GET  /api/storage         → 统计（fields / categories / history / uploads / total）
 *   * POST /api/storage/clean   → 按 targets 清理（分类 / uploads / history / orphans）
 *   * DELETE /api/files/<category>/<name> 由 workspace.js、history.js 的单文件删除复用
 *
 * 危险操作统一走 ui.confirmDialog（Esc 关闭、焦点圈定、危险操作红色），
 * 打开后由 ui.js 的 overlay 管理器负责 inert / 焦点圈定 / 滚动锁定。
 */

import { fetchStorage, cleanStorage } from "./api.js";
import {
  h,
  iconEl,
  clear,
  toast,
  announce,
  spinner,
  openOverlay,
  closeOverlay,
  confirmDialog,
  fmtBytes,
} from "./ui.js";
import { refreshHistoryDrawer } from "./history.js";

/** 「清理全部输出」只清四类输出目录，不删历史记录与临时上传。 */
const ALL_OUTPUT_TARGETS = ["documents", "conversions", "transcriptions", "media"];

let layerEl = null;
let bodyEl = null;
let closeBtn = null;
let handle = null;
let seq = 0;
let cleaning = false;

/* ------------------------------------------------------------------ *
 * 壳层
 * ------------------------------------------------------------------ */

function ensureShell() {
  if (layerEl) return;
  const titleId = "storage-title";

  closeBtn = h("button",
    {
      class: "icon-btn",
      type: "button",
      title: "关闭存储管理",
      "aria-label": "关闭存储管理",
      onClick: () => closeStoragePanel(),
    },
    iconEl("x", 18));

  const refreshBtn = h("button",
    {
      class: "icon-btn",
      type: "button",
      title: "刷新存储信息",
      "aria-label": "刷新存储信息",
      onClick: () => refreshStorage(),
    },
    iconEl("refresh", 17));

  bodyEl = h("div", { class: "storage-body", "aria-live": "polite" });

  layerEl = h("div",
    {
      class: "storage-layer",
      role: "dialog",
      "aria-modal": "true",
      "aria-labelledby": titleId,
      hidden: true,
    },
    h("div", { class: "storage-panel" },
      h("header", { class: "storage-head" },
        h("div", { class: "storage-head-main" },
          h("h2", { class: "storage-title", id: titleId }, "存储管理 · 本机文件"),
          h("p", { class: "storage-sub" }, "输出文件 · 临时上传 · 历史记录")),
        h("div", { class: "storage-head-actions" }, refreshBtn, closeBtn)),
      bodyEl
    )
  );

  document.body.appendChild(layerEl);
}

/* ------------------------------------------------------------------ *
 * 渲染
 * ------------------------------------------------------------------ */

function humanBytes(bytes, human) {
  if (typeof human === "string" && human) return human;
  if (Number.isFinite(bytes)) return fmtBytes(bytes);
  return "—";
}

function countLabel(count) {
  return Number.isFinite(count) ? count + " 个" : "—";
}

function renderLoading() {
  if (!bodyEl) return;
  clear(bodyEl);
  bodyEl.appendChild(
    h("div", { class: "storage-loading" },
      spinner(18),
      h("span", null, "正在读取存储信息…"))
  );
}

function renderError(error) {
  if (!bodyEl) return;
  clear(bodyEl);
  const retry = h("button",
    {
      class: "btn btn-secondary btn-sm",
      type: "button",
      onClick: () => refreshStorage(),
    },
    iconEl("refresh", 14),
    "重试");
  bodyEl.appendChild(
    h("div", { class: "storage-error" },
      h("p", { class: "storage-error-text" },
        (error && error.message) || "无法读取存储信息，请稍后重试。"),
      retry)
  );
}

function buildStats(fields, data) {
  const stats = h("div", { class: "storage-stats" });
  const list = Array.isArray(fields) ? fields : [];

  if (list.length) {
    list.forEach((item) => {
      const label = item && item.label ? String(item.label) : "—";
      const value = item && item.value != null ? String(item.value) : "—";
      stats.appendChild(
        h("div", { class: "storage-stat" },
          h("span", { class: "storage-stat-label" }, label),
          h("span", { class: "storage-stat-value", title: value }, value))
      );
    });
    return stats;
  }

  // 兜底：后端字段缺失时用 total / history / uploads 拼出主要指标。
  const total = (data && data.total) || {};
  const history = (data && data.history) || {};
  const uploads = (data && data.uploads) || {};
  [
    ["输出文件", countLabel(total.files)],
    ["占用空间", humanBytes(total.bytes, total.human)],
    ["历史记录", countLabel(history.count)],
    ["临时上传", countLabel(uploads.files)],
  ].forEach(([label, value]) => {
    stats.appendChild(
      h("div", { class: "storage-stat" },
        h("span", { class: "storage-stat-label" }, label),
        h("span", { class: "storage-stat-value", title: value }, value))
    );
  });
  return stats;
}

function buildCategoryRow(category, previewId) {
  const id = category && category.id ? String(category.id) : "";
  const label = (category && category.label) || id || "分类";
  const files = category && Number.isFinite(category.files) ? category.files : 0;
  const size = humanBytes(category && category.bytes, category && category.human);

  return h("div", { class: "storage-category", role: "listitem" },
    h("span", { class: "storage-category-name" }, label),
    h("span", { class: "storage-category-count" }, countLabel(files)),
    h("span", { class: "storage-category-size" }, size),
    h("button",
      {
        class: "btn btn-ghost btn-sm",
        type: "button",
        disabled: files === 0,
        title: files ? "清理「" + label + "」中的输出文件" : "该分类没有可清理的文件",
        onClick: () => requestClean([id], {
          previewId,
          title: "清理「" + label + "」",
          message: "确定清理「" + label + "」中的 " + files +
            " 个文件（" + size + "）？只删除本次统计中未变化的文件，保留历史记录。删除后无法撤销。",
          confirmLabel: "清理",
        }),
      },
      iconEl("trash", 14),
      "清理"));
}

function buildNotes(data) {
  const notes = h("div", { class: "storage-notes" });
  const history = data && data.history;
  const uploads = data && data.uploads;

  if (history) {
    const missing = Number.isFinite(history.missing) ? history.missing : 0;
    notes.appendChild(
      h("span", { class: "storage-note" },
        "历史记录 " + countLabel(history.count) +
        (missing ? "（" + missing + " 条引用的文件已缺失）" : ""))
    );
  }
  if (uploads) {
    notes.appendChild(
      h("span", { class: "storage-note" },
        "临时上传 " + countLabel(uploads.files) + " · " +
        humanBytes(uploads.bytes, uploads.human))
    );
  }
  return notes.children.length ? notes : null;
}

function buildActions(data) {
  const actions = h("div", { class: "storage-actions" });
  const total = (data && data.total) || {};
  const totalFiles = Number.isFinite(total.files) ? total.files : 0;
  const totalSize = humanBytes(total.bytes, total.human);
  const orphans = Array.isArray(data && data.orphans) ? data.orphans : [];

  actions.appendChild(h("button",
    {
      class: "btn btn-secondary btn-sm",
      type: "button",
      onClick: () => requestClean(["uploads"], {
        title: "清理临时上传",
        message: "清理已遗留的临时上传。正在上传、排队或处理中的文件会保留。",
        confirmLabel: "清理",
        danger: false,
      }),
    },
    iconEl("trash", 14),
    "清理临时上传"));

  actions.appendChild(h("button",
    {
      class: "btn btn-secondary btn-sm",
      type: "button",
      disabled: !orphans.length,
      onClick: () => requestClean(["orphans"], {
        title: "清理未完成的输出",
        message: "删除已结束的工具箱进程遗留的 " + countLabel(orphans.length) + "未完成文件。",
        details: h("ul", { class: "confirm-file-list", tabindex: "0", "aria-label": "待删除文件" },
          orphans.map(file => h("li", {}, file.name + " · " + humanBytes(file.size_bytes)))),
        orphanIds: orphans.map(file => file.id),
        confirmLabel: "清理未完成的输出",
      }),
    },
    iconEl("trash", 14),
    "清理未完成的输出"));

  actions.appendChild(h("button",
    {
      class: "btn btn-ghost btn-sm",
      type: "button",
      onClick: () => requestClean(["history"], {
        title: "清空历史记录",
        message: "确定清空全部历史记录？output/ 中的输出文件会保留，仍可手动找回。",
        confirmLabel: "清空历史",
      }),
    },
    iconEl("history", 14),
    "清空历史"));

  actions.appendChild(h("button",
    {
      class: "btn btn-danger btn-sm",
      type: "button",
      onClick: () => requestClean(ALL_OUTPUT_TARGETS, {
        previewId: data.preview_id,
        title: "清理全部输出",
        message: "这会删除「文档 / 格式转换 / 语音转写 / 音视频」中的全部输出文件（共 " +
          totalFiles + " 个 · " + totalSize + "），操作不可撤销。" +
          "只删除本次统计中未变化的文件，保留历史记录。确定继续吗？",
        confirmLabel: "全部清理",
      }),
    },
    iconEl("alert", 14),
    "清理全部输出"));

  return actions;
}

function renderPanel(data) {
  if (!bodyEl) return;
  clear(bodyEl);

  bodyEl.appendChild(buildStats(data && data.fields, data || {}));

  const categories = Array.isArray(data && data.categories) ? data.categories : [];
  const section = h("section", { class: "storage-section" },
    h("div", { class: "storage-section-head" },
      h("h3", { class: "storage-section-title" }, "输出分类"),
      h("span", { class: "storage-note" }, "可单独清理")));

  if (categories.length) {
    const list = h("div", { class: "storage-categories", role: "list" });
    categories.forEach((category) => list.appendChild(buildCategoryRow(category, data.preview_id)));
    section.appendChild(list);
  } else {
    section.appendChild(h("div", { class: "storage-empty" }, "还没有输出文件。"));
  }
  bodyEl.appendChild(section);

  const notes = buildNotes(data);
  if (notes) bodyEl.appendChild(notes);

  bodyEl.appendChild(buildActions(data || {}));
}

/* ------------------------------------------------------------------ *
 * 数据
 * ------------------------------------------------------------------ */

export async function refreshStorage() {
  if (!layerEl) return;
  seq += 1;
  const current = seq;
  renderLoading();
  try {
    const data = await fetchStorage();
    if (current !== seq || !layerEl) return;
    renderPanel(data || {});
  } catch (error) {
    if (current !== seq || !layerEl) return;
    renderError(error);
  }
}

function cleanSummary(data) {
  const fields = Array.isArray(data && data.fields) ? data.fields : [];
  const find = (label) => {
    const hit = fields.find((item) => item && item.label === label);
    return hit && hit.value != null ? String(hit.value) : "";
  };
  const removed = find("删除文件");
  const freed = find("释放空间");
  if (removed && freed) return "已清理 · 删除 " + removed + " 个文件 · 释放 " + freed;
  if (removed) return "已清理 · 删除 " + removed + " 个文件";
  return "已清理 · 存储空间已更新";
}

async function requestClean(targets, { title, message, details, orphanIds, previewId, confirmLabel = "清理", danger = true }) {
  if (cleaning || !targets || !targets.length) return;
  const confirmed = await confirmDialog({ title, message, details, confirmLabel, danger });
  if (!confirmed) return;

  cleaning = true;
  try {
    const data = await cleanStorage(targets, orphanIds, previewId);
    const summary = cleanSummary(data) + (data.skipped_outputs ? " · 跳过 " + data.skipped_outputs + " 个已变化或无法删除的文件" : "");
    toast(summary, { type: "ok", duration: 4200 });
    announce(summary);
    refreshHistoryDrawer();
    await refreshStorage();
  } catch (error) {
    toast((error && error.message) || "清理失败，请稍后重试。", { type: "error" });
    if (error?.code === "preview_expired") await refreshStorage();
  } finally {
    cleaning = false;
  }
}

/* ------------------------------------------------------------------ *
 * 对外 API
 * ------------------------------------------------------------------ */

export function openStoragePanel() {
  ensureShell();
  if (handle) return;
  handle = openOverlay({
    el: layerEl,
    initialFocus: closeBtn,
    onClose: () => {
      handle = null;
    },
  });
  refreshStorage();
}

export function closeStoragePanel({ restoreFocus = true } = {}) {
  if (!handle) return;
  const current = handle;
  handle = null;
  closeOverlay(current, { restoreFocus });
}

export function isStorageOpen() {
  return Boolean(handle);
}

/** 结果区 / 历史抽屉删除文件后，若面板正开着则同步刷新。 */
export function refreshStoragePanel() {
  if (handle) refreshStorage();
}
