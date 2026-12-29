/**
 * history.js — server-side history: drawer, reusable lists (home / tool page).
 *
 * Data: GET /api/history?limit=N → {items, total}
 * Items follow docs/API.md §4.
 */

import { fetchHistory, deleteHistoryItem, clearHistory, deleteOutputFile } from "./api.js";
import {
  h,
  iconEl,
  clear,
  toast,
  spinner,
  openOverlay,
  closeOverlay,
  confirmDialog,
  announce,
  fmtBytes,
  fmtDate,
  iconForFile,
} from "./ui.js";
import { getTool } from "./registry.js";
import { editButton } from "./subtitle-editor.js";
import { subtitleBurnButton, subtitleDisplayName } from "./subtitle-handoff.js";

const DRAWER_PAGE = 30;
const CACHE_TTL = 5000;

let drawerEls = null;
let drawerHandle = null;
let drawerLoading = false;
let drawerItems = [];
let visibleCount = DRAWER_PAGE;

const cache = { items: null, total: 0, at: 0 };

export function invalidateHistory() {
  cache.items = null;
  cache.total = 0;
  cache.at = 0;
}

/** 存储面板/结果区删除文件后：让缓存失效，并刷新已打开的历史抽屉。 */
export function refreshHistoryDrawer() {
  invalidateHistory();
  if (drawerHandle) loadDrawer(true);
}

/** Load history items (cached for 5s). Returns [] when the API is unavailable. */
export async function getHistoryItems({ force = false, limit = 100 } = {}) {
  const now = Date.now();
  if (!force && cache.items && now - cache.at < CACHE_TTL) return cache.items;
  const data = await fetchHistory(limit);
  const items = Array.isArray(data && data.items) ? data.items : [];
  cache.items = items;
  cache.total = data && Number.isFinite(data.total) ? data.total : items.length;
  cache.at = Date.now();
  return items;
}

function toolHref(item) {
  const tool = getTool(item && item.tool);
  return tool ? "#/tool/" + tool.id : "#/";
}

function itemIcon(item) {
  const tool = getTool(item && item.tool);
  if (tool) return tool.icon;
  return iconForFile(item && item.files && item.files[0]);
}

function availableFiles(item) {
  return Array.isArray(item.files) ? item.files.filter(file => file && file.available !== false) : [];
}

export function warningDetails(warnings) {
  if (!Array.isArray(warnings) || !warnings.length) return null;
  return h("details", { class: "conversion-warnings" },
    h("summary", {}, warnings.length + " 条处理提示"),
    warnings.map(message => h("p", {}, String(message))));
}

function itemTitle(item, outputs = []) {
  // The drawer already prints the full output names below the source.
  if (item.title && outputs.length === 1) {
    const suffix = " → " + subtitleDisplayName(outputs[0]);
    if (item.title.endsWith(suffix) && item.title.length > suffix.length) {
      return item.title.slice(0, -suffix.length);
    }
  }
  if (item.title) return item.title;
  const first = item.files && item.files[0];
  if (first) return first.name;
  return item.tool_name || "处理结果";
}

/**
 * Navigate to a tool from history. If we are already on that exact route the
 * hash does not change, so give explicit visible feedback instead of silence.
 */
function navigateFromHistory(tool) {
  const target = tool ? "#/tool/" + tool.id : "#/";
  if (window.location.hash === target) {
    toast(
      "已在" + (tool ? "「" + tool.name + "」页面" : "首页") + "，可直接重新处理。",
      { type: "info" }
    );
    document.getElementById("view")?.focus?.({ preventScroll: true });
    return;
  }
  window.location.hash = target;
}

const INFORMATIVE_META_LABELS = [
  "页数", "张数", "帧数", "行数", "列数", "尺寸", "语言", "编码", "模型",
  "压缩比", "比例", "片段", "文件数", "字数",
];

const NOISY_META_LABELS = ["大小", "文件大小", "耗时", "格式", "文件", "名称"];

function informativeMeta(item, firstFile) {
  const meta = Array.isArray(item.meta) ? item.meta : [];
  const fileSize = firstFile && Number.isFinite(firstFile.size_bytes)
    ? fmtBytes(firstFile.size_bytes)
    : "";
  for (const entry of meta) {
    if (!entry || !entry.label) continue;
    const label = String(entry.label);
    if (NOISY_META_LABELS.includes(label)) continue;
    const value = String(entry.value === undefined || entry.value === null ? "" : entry.value);
    if (!value || value === fileSize) continue;
    if (!INFORMATIVE_META_LABELS.includes(label)) continue;
    return label + " " + value;
  }
  return "";
}

function itemMeta(item, outputs, grouped) {
  const parts = [];
  if (Array.isArray(item.files) && item.files.length > outputs.length) {
    parts.push(outputs.length ? "部分结果已删除" : "结果已删除");
  }
  if (item.tool_name) parts.push(item.tool_name);
  const first = outputs[0];
  if (outputs.length > 1) parts.push(outputs.length + " 个文件");
  else if (!grouped && outputs.length && Number.isFinite(outputs[0].size_bytes)) parts.push(fmtBytes(outputs[0].size_bytes));
  const extra = informativeMeta(item, first);
  if (extra) parts.push(extra);
  if (item.created_at) {
    const date = fmtDate(item.created_at);
    parts.push(grouped ? date.split(" ").at(-1) : date);
  }
  return parts.join(" · ");
}

function downloadAnchor(file) {
  const name = subtitleDisplayName(file);
  const anchor = h("a",
    {
      class: "btn btn-secondary btn-sm",
      "aria-label": "下载 " + (name || "文件"),
      href: file.url || file.inline_url || "#",
      download: name || "",
      title: "下载 " + (name || "文件"),
      onClick: (event) => event.stopPropagation(),
    },
    iconEl("download", 14),
    "下载"
  );
  return anchor;
}

/**
 * 逐个文件的元信息行 + 删除按钮（仅抽屉）。
 * 删除走 confirmDialog + DELETE /api/files/<category>/<name>。
 */
function buildHistoryFileRows(item, files, onChanged) {
  const wrap = h("div", { class: "history-file-list" });
  files.forEach((file) => {
    const name = file && file.name ? subtitleDisplayName(file) : "文件";
    const del = h("button",
      {
        class: "icon-btn history-file-delete",
        type: "button",
        title: "删除文件 " + name,
        "aria-label": "删除文件 " + name,
        onClick: async (event) => {
          event.stopPropagation();
          if (!file || !file.category) {
            toast("该文件缺少分类信息，无法删除。", { type: "error" });
            return;
          }
          const confirmed = await confirmDialog({
            title: "删除输出文件",
            message: "确定删除「" + name + "」？文件会从磁盘移除，历史记录中的引用也会同步更新。",
            confirmLabel: "删除",
            danger: true,
          });
          if (!confirmed) return;
          del.disabled = true;
          try {
            await deleteOutputFile(file);
            const index = files.indexOf(file);
            if (index > -1) files.splice(index, 1);
            if (Array.isArray(item.files)) item.files = files;
            invalidateHistory();
            toast("已删除文件：" + name, { type: "ok" });
            announce("已删除文件 " + name);
            if (onChanged) onChanged(item);
          } catch (err) {
            del.disabled = false;
            toast(err.message || "删除文件失败", { type: "error" });
          }
        },
      },
      iconEl("trash", 14));
    wrap.appendChild(
      h("div", { class: "history-file-row" },
        h("span", { class: "history-file-name", title: name }, name),
        Number.isFinite(file && file.size_bytes)
          ? h("span", { class: "history-file-size" }, fmtBytes(file.size_bytes))
          : null,
        item.meta?.some?.((field) => field?.label === "提示" && field?.value === "未识别到语音内容")
          ? null : [editButton(file), subtitleBurnButton(item.tool, file)],
        (file.url || file.inline_url) && downloadAnchor(file),
        del
      )
    );
  });
  return wrap;
}

/**
 * Render a `.history-list` into container (container is cleared first).
 * options.removable  — show delete buttons (drawer only)
 * options.onDelete   — called with item.id after a successful delete; when set,
 *                      the owner re-renders the list (keeps paging counts honest)
 * options.onFileChanged — called after one output file was deleted (drawer re-renders)
 * options.onMutate   — called after a successful delete/clear mutation
 */
export function renderHistoryList(container, items, {
  removable = false,
  onDelete = null,
  onFileChanged = null,
  onMutate = null,
} = {}) {
  if (!container) return;
  clear(container);

  if (!items || !items.length) {
    const action = onMutate ? "处理过的文件会出现在这里。" : "处理完成后可以在这里找回结果。";
    container.appendChild(
      h("div", { class: "history-empty" },
        h("span", { class: "empty-icon", "aria-hidden": "true" }, iconEl("history", 28)),
        h("p", { class: "empty-title" }, "还没有历史记录"),
        h("p", { class: "empty-text" }, action)
      )
    );
    return;
  }

  const list = h("div", { class: "history-list", role: "list" });

  let previousDay;
  items.forEach((item) => {
    if (removable) {
      const day = item.created_at ? fmtDate(item.created_at).split(" ")[0] : "更早";
      if (day !== previousDay) {
        list.append(h("div", { class: "history-day", role: "presentation" }, day));
        previousDay = day;
      }
    }
    const tool = getTool(item && item.tool);
    const files = availableFiles(item);
    const first = files[0] || null;

    const actions = h("div", { class: "history-item-actions" });
    if (!removable && (first?.url || first?.inline_url)) actions.appendChild(downloadAnchor(first));

    const again = h("button",
      {
        class: "icon-btn",
        type: "button",
        title: "再次使用" + (tool ? " " + tool.name : ""),
        "aria-label": "再次使用" + (tool ? " " + tool.name : ""),
        onClick: (event) => {
          event.stopPropagation();
          if (drawerHandle) closeHistory();
          navigateFromHistory(tool);
        },
      },
      iconEl("refresh", 16));
    actions.appendChild(again);

    if (removable) {
      const del = h("button",
        {
          class: "icon-btn history-remove",
          type: "button",
          title: "删除这条记录，保留文件",
          "aria-label": "删除这条记录",
          onClick: async (event) => {
            event.stopPropagation();
            del.disabled = true;
            try {
              await deleteHistoryItem(item.id);
              toast("已删除该条历史记录", { type: "ok" });
              if (onDelete) {
                onDelete(item.id);
              } else {
                const index = items.indexOf(item);
                if (index > -1) items.splice(index, 1);
                renderHistoryList(container, items, { removable, onMutate });
              }
              if (onMutate) onMutate();
            } catch (err) {
              del.disabled = false;
              toast(err.message || "删除失败", { type: "error" });
            }
          },
        },
        iconEl("trash", 16));
      actions.appendChild(del);
    }

    const main = h("div", { class: "history-item-main" },
      h("a",
        {
          class: "history-item-name",
          href: toolHref(item),
          title: itemTitle(item),
          onClick: (event) => {
            event.preventDefault();
            if (drawerHandle) closeHistory({ restoreFocus: false });
            navigateFromHistory(tool);
          },
        },
        itemTitle(item, removable ? files : [])),
      h("span", { class: "history-item-meta" }, itemMeta(item, files, removable)),
      warningDetails(item.warnings)
    );

    const row = h("div",
      {
        class: "history-item",
        role: "listitem",
        dataset: { id: item.id || "", group: tool?.group },
      },
      h("span", { class: "history-item-icon", "aria-hidden": "true" }, iconEl(itemIcon(item), 18)),
      main,
      actions,
      removable && files.length > 0 && buildHistoryFileRows(item, files, onFileChanged)
    );
    list.appendChild(row);
  });

  container.appendChild(list);
}

/* ------------------------------------------------------------------ *
 * Drawer
 * ------------------------------------------------------------------ */

function drawerBody() {
  return drawerEls ? drawerEls.body : null;
}

function updateDrawerSub(matchCount) {
  const sub = drawerEls && drawerEls.sub;
  if (!sub) return;
  const total = cache.total || drawerItems.length;
  if (!drawerItems.length) {
    sub.textContent = "最近的处理结果";
    return;
  }
  if (drawerEls.search.value.trim()) {
    sub.textContent = "找到 " + matchCount + " 条 · 共 " + total + " 条";
    return;
  }
  const shown = Math.min(visibleCount, drawerItems.length);
  sub.textContent = "显示最近 " + shown + " 条 / 共 " + total + " 条";
}

function renderDrawerLoading() {
  const body = drawerBody();
  if (!body) return;
  clear(body);
  body.appendChild(
    h("div", { class: "history-empty" },
      spinner(20),
      h("p", { class: "empty-text" }, "正在读取历史记录…")
    )
  );
}

function renderDrawerError(error) {
  const body = drawerBody();
  if (!body) return;
  clear(body);
  const retry = h("button",
    {
      class: "btn btn-ghost btn-sm",
      type: "button",
      onClick: () => loadDrawer(true),
    },
    "重试");
  body.appendChild(
    h("div", { class: "history-empty" },
      h("span", { class: "empty-icon", "aria-hidden": "true" }, iconEl("alert", 28)),
      h("p", { class: "empty-title" }, "无法读取历史记录"),
      h("p", { class: "empty-text" }, error.message || "后端服务不可用，请稍后重试。"),
      retry
    )
  );
}

function renderDrawerItems(items) {
  drawerItems = Array.isArray(items) ? items : [];
  const body = drawerBody();
  if (!body) return;

  const query = drawerEls.search.value.trim().toLowerCase();
  const matches = query ? drawerItems.filter(item => [
    itemTitle(item), item.tool_name, getTool(item.tool)?.name,
    ...availableFiles(item).map(subtitleDisplayName),
  ].some(value => String(value ?? "").toLowerCase().includes(query))) : drawerItems;

  if (query && !matches.length && drawerItems.length) {
    body.replaceChildren(h("div", { class: "history-empty" },
      iconEl("search", 24),
      h("p", {}, "没有找到匹配的记录"),
      h("button", { type: "button", class: "btn btn-secondary", onClick: () => {
        drawerEls.search.value = "";
        filterHistory();
        drawerEls.search.focus();
      } }, "清除搜索")));
    drawerEls.clearBtn.disabled = true;
    updateDrawerSub(0);
    return;
  }
  renderHistoryList(body, matches.slice(0, visibleCount), {
    removable: true,
    onDelete: (id) => {
      // Drawer renders a *page* of items; mutate the full list, never the slice.
      drawerItems = drawerItems.filter((entry) => entry.id !== id);
      cache.items = drawerItems;
      cache.total = Math.max(0, cache.total - 1);
      cache.at = Date.now();
      renderDrawerItems(drawerItems);
    },
    onFileChanged: (item) => {
      // 单个文件删除后：条目 files 为空则整条历史已由后端移除。
      if (!item.files || !item.files.length) {
        drawerItems = drawerItems.filter((entry) => entry !== item);
        cache.total = Math.max(0, cache.total - 1);
      }
      cache.items = drawerItems;
      cache.at = Date.now();
      renderDrawerItems(drawerItems);
    },
  });

  if (matches.length > visibleCount) {
    const remaining = matches.length - visibleCount;
    body.appendChild(
      h("button",
        {
          class: "btn btn-secondary history-more",
          type: "button",
          onClick: () => {
            visibleCount = Math.min(matches.length, visibleCount + DRAWER_PAGE);
            renderDrawerItems(drawerItems);
          },
        },
        "加载更多（还有 " + remaining + " 条）")
    );
  }

  if (drawerEls.clearBtn) drawerEls.clearBtn.disabled = !drawerItems.length || Boolean(query);
  updateDrawerSub(matches.length);
}

function filterHistory() {
  visibleCount = DRAWER_PAGE;
  drawerEls.body.scrollTop = 0;
  renderDrawerItems(drawerItems);
}

async function loadDrawer(force = false) {
  if (drawerLoading) return;
  drawerLoading = true;
  drawerEls.search.disabled = true;
  drawerEls.clearBtn.disabled = true;
  renderDrawerLoading();
  try {
    const items = await getHistoryItems({ force });
    drawerEls.search.disabled = false;
    renderDrawerItems(items);
  } catch (err) {
    renderDrawerError(err);
  } finally {
    drawerLoading = false;
  }
}

async function onClearAll() {
  const count = cache.items ? cache.items.length : 0;
  if (!count) {
    toast("历史记录已经是空的。", { type: "info" });
    return;
  }
  const confirmed = await confirmDialog({
    title: "清空历史记录",
    message: "确定清空 " + count + " 条历史记录？输出文件仍保留在 output/ 目录中，可以手动找回。",
    confirmLabel: "清空",
    danger: true,
  });
  if (!confirmed) return;

  if (drawerEls.clearBtn) drawerEls.clearBtn.disabled = true;
  try {
    const data = await clearHistory();
    invalidateHistory();
    cache.items = [];
    cache.at = Date.now();
    visibleCount = DRAWER_PAGE;
    renderDrawerItems([]);
    toast("已清空 " + ((data && data.cleared) ?? count) + " 条历史记录", { type: "ok" });
    announce("历史记录已清空");
  } catch (err) {
    toast(err.message || "清空历史失败", { type: "error" });
    if (drawerEls.clearBtn) drawerEls.clearBtn.disabled = !drawerItems.length || Boolean(drawerEls.search.value.trim());
  }
}

/** Wire the fixed drawer shell from templates/index.html. */
export function initHistory({ drawer, body, sub, closeBtn, clearBtn }) {
  const search = drawer.querySelector("#historySearch");
  drawerEls = { drawer, body, sub, closeBtn, clearBtn, search };
  search.addEventListener("input", filterHistory);
  if (closeBtn) closeBtn.addEventListener("click", closeHistory);
  if (clearBtn) clearBtn.addEventListener("click", onClearAll);
}

export function openHistory() {
  if (!drawerEls || drawerHandle) return;
  visibleCount = DRAWER_PAGE;
  drawerEls.search.value = "";
  drawerEls.body.scrollTop = 0;
  drawerHandle = openOverlay({
    el: drawerEls.drawer,
    initialFocus: drawerEls.closeBtn,
    onClose: () => {
      drawerHandle = null;
    },
  });
  loadDrawer(true);
}

export function closeHistory({ restoreFocus = true } = {}) {
  if (drawerHandle) {
    const handle = drawerHandle;
    drawerHandle = null;
    closeOverlay(handle, { restoreFocus });
  }
}

export function isHistoryOpen() {
  return Boolean(drawerHandle);
}
