/**
 * palette.js — Ctrl/Cmd+K command palette.
 *
 * Fuzzy search over name / description / keywords / formats / engine,
 * ↑↓ Enter Esc, grouped results, focus trapped by ui.js overlay manager.
 */

import { GROUPS, TOOLS, getGroup } from "./registry.js";
import { h, iconEl, clear, openOverlay, closeOverlay } from "./ui.js";
import { openStoragePanel } from "./storage.js";

let els = null;
let handle = null;
let state = { query: "", results: [], activeIndex: 0 };

/**
 * System command row（非工具命令）：命令面板里可直接打开「存储管理」。
 * 只在搜索词命中时出现在工具结果之前。
 */
const STORAGE_COMMAND = {
  id: "__storage",
  name: "存储管理",
  icon: "drive",
  desc: "查看输出文件占用、清理临时上传与孤儿文件",
  keywords: "存储 存储管理 清理 空间 输出 文件 storage clean",
  acceptLabel: "",
  hint: "系统",
  command: "storage",
};

function fuzzyIndex(haystack, needle) {
  let pos = -1;
  for (const ch of needle) {
    pos = haystack.indexOf(ch, pos + 1);
    if (pos === -1) return -1;
  }
  return pos;
}

function scoreTool(tool, query) {
  const q = query.trim().toLowerCase();
  if (!q) return 1;

  const group = getGroup(tool.group);
  const name = tool.name.toLowerCase();
  const desc = (tool.desc || "").toLowerCase();
  const keywords = (tool.keywords || "").toLowerCase();
  const accept = (tool.acceptLabel || "").toLowerCase();
  const engine = (tool.engine || "").toLowerCase();
  const groupName = group ? group.name.toLowerCase() : "";

  let total = 0;
  for (const token of q.split(/\s+/).filter(Boolean)) {
    let tokenScore = 0;
    if (name === token) tokenScore = 220;
    else if (name.startsWith(token)) tokenScore = 170;
    else if (name.includes(token)) tokenScore = 140;
    else if (keywords.includes(token)) tokenScore = 110;
    else if (accept.includes(token)) tokenScore = 90;
    else if (engine.includes(token)) tokenScore = 80;
    else if (groupName.includes(token)) tokenScore = 70;
    else if (desc.includes(token)) tokenScore = 60;
    else {
      const index = fuzzyIndex(name + " " + keywords + " " + desc, token);
      if (index >= 0) tokenScore = Math.max(12, 40 - index);
    }
    if (!tokenScore) return 0;
    total += tokenScore;
  }
  if (name.includes(q)) total += 30;
  return total;
}

function computeResults() {
  const query = state.query;
  const scored = [];
  TOOLS.forEach((tool, order) => {
    const score = scoreTool(tool, query);
    if (score > 0) scored.push({ tool, score, order });
  });

  const filtered = query.trim()
    ? scored.sort((a, b) => b.score - a.score || a.order - b.order)
    : scored.sort((a, b) => a.order - b.order);

  // Group while preserving a meaningful group order.
  const byGroup = new Map();
  filtered.forEach((entry) => {
    if (!byGroup.has(entry.tool.group)) byGroup.set(entry.tool.group, []);
    byGroup.get(entry.tool.group).push(entry.tool);
  });

  const groupOrder = query.trim()
    ? Array.from(byGroup.keys()).sort((a, b) => {
        const bestA = Math.max(...byGroup.get(a).map((tool) => scoreTool(tool, query)));
        const bestB = Math.max(...byGroup.get(b).map((tool) => scoreTool(tool, query)));
        return bestB - bestA;
      })
    : GROUPS.map((group) => group.id).filter((id) => byGroup.has(id));

  const flat = [];
  groupOrder.forEach((groupId) => {
    const group = getGroup(groupId);
    const tools = byGroup.get(groupId) || [];
    if (!tools.length) return;
    flat.push({ kind: "group", group, count: tools.length });
    tools.forEach((tool) => flat.push({ kind: "tool", tool, group }));
  });

  // 系统命令：命中时置顶（空查询下也展示，便于发现）。
  if (scoreTool(STORAGE_COMMAND, query) > 0) {
    flat.unshift({ kind: "tool", tool: STORAGE_COMMAND, group: null });
  }
  return flat;
}

function paletteRows() {
  return state.results.filter((entry) => entry.kind === "tool");
}

function activeRow() {
  return paletteRows()[state.activeIndex] || null;
}

function setActive(index, { scroll = true } = {}) {
  const rows = paletteRows();
  if (!rows.length) {
    state.activeIndex = 0;
    // 列表为空时活动项已不存在，必须清掉引用，否则读屏器指向已移除节点（audit-r2 P2）。
    if (els && els.input) els.input.removeAttribute("aria-activedescendant");
    return;
  }
  state.activeIndex = Math.max(0, Math.min(rows.length - 1, index));
  const items = els.list.querySelectorAll(".palette-item");
  items.forEach((item, i) => {
    item.classList.toggle("is-active", i === state.activeIndex);
    item.setAttribute("aria-selected", i === state.activeIndex ? "true" : "false");
  });
  const active = activeRow();
  const activeItem = items[state.activeIndex];
  if (activeItem && scroll) activeItem.scrollIntoView({ block: "nearest" });
  if (els.input) {
    if (active && activeItem) {
      if (!activeItem.id) activeItem.id = "palette-opt-" + state.activeIndex;
      els.input.setAttribute("aria-activedescendant", activeItem.id);
    } else {
      els.input.removeAttribute("aria-activedescendant");
    }
  }
}

function choose(index = state.activeIndex) {
  const row = paletteRows()[index];
  if (!row) return;
  closePalette({ restoreFocus: false });
  if (row.tool.command === "storage") {
    openStoragePanel();
    return;
  }
  const target = "#/tool/" + row.tool.id;
  if (window.location.hash === target) {
    // Same route: no hashchange will fire, so confirm visibly instead of silence.
    toast("已在「" + row.tool.name + "」页面，可直接使用。", { type: "info" });
    document.getElementById("view")?.focus?.({ preventScroll: true });
  } else {
    window.location.hash = target;
  }
}

function render() {
  if (!els) return;
  state.results = computeResults();
  clear(els.list);

  state.results.forEach((entry) => {
    if (entry.kind === "group") {
      els.list.appendChild(
        h("div", { class: "palette-group-label", role: "presentation" },
          entry.group.name + " · " + entry.count)
      );
      return;
    }
    const tool = entry.tool;
    const formats = (tool.acceptLabel || "无需文件").replace(/\s*·\s*最大\s*\d+\s*MB\s*$/, "");
    const hint = tool.hint || formats;
    const item = h("button",
      {
        class: "palette-item",
        type: "button",
        role: "option",
        id: "palette-opt-" + tool.id,
        "aria-selected": "false",
        title: tool.name + " — " + tool.desc,
        onClick: () => {
          const index = paletteRows().indexOf(entry);
          choose(index >= 0 ? index : state.activeIndex);
        },
        onMouseenter: () => {
          const index = paletteRows().indexOf(entry);
          if (index >= 0) setActive(index, { scroll: false });
        },
      },
      h("span", { class: "palette-item-icon", "aria-hidden": "true" }, iconEl(tool.icon, 18)),
      h("span", { class: "palette-item-name" }, tool.name),
      h("span", { class: "palette-item-hint" }, hint)
    );
    els.list.appendChild(item);
  });

  const hasResults = paletteRows().length > 0;
  if (els.empty) els.empty.hidden = hasResults;
  if (els.list) els.list.hidden = !hasResults;
  setActive(0, { scroll: false });
}

function onInput() {
  state.query = els.input.value;
  render();
}

function onKeydown(event) {
  if (!els) return;
  // 输入法组词时的 Enter / 方向键属于候选选择，交给 IME 处理。
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key === "ArrowDown") {
    event.preventDefault();
    setActive(state.activeIndex + 1);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    setActive(state.activeIndex - 1);
  } else if (event.key === "Home") {
    event.preventDefault();
    setActive(0);
  } else if (event.key === "End") {
    event.preventDefault();
    setActive(paletteRows().length - 1);
  } else if (event.key === "Enter") {
    event.preventDefault();
    choose();
  } else if (event.key === "Tab") {
    // Keep focus on the search field: the palette is a single-input dialog.
    event.preventDefault();
  }
}

/** Wire the fixed palette shell from templates/index.html. */
export function initPalette({ palette, input, list, empty }) {
  els = { palette, input, list, empty };
  if (input) {
    input.addEventListener("input", onInput);
    input.addEventListener("keydown", onKeydown);
  }
  if (palette) {
    palette.addEventListener("mousedown", (event) => {
      // Clicking the backdrop (outside .palette-box) closes the palette.
      if (event.target === palette) closePalette();
    });
  }
}

export function openPalette() {
  if (!els) return;
  if (handle) {
    els.input.focus();
    els.input.select();
    return;
  }
  state.query = "";
  state.activeIndex = 0;
  els.input.value = "";
  handle = openOverlay({
    el: els.palette,
    initialFocus: els.input,
    onClose: () => {
      handle = null;
    },
  });
  render();
}

export function closePalette({ restoreFocus = true } = {}) {
  if (!handle) return;
  const current = handle;
  handle = null;
  closeOverlay(current, { restoreFocus });
}

export function isPaletteOpen() {
  return Boolean(handle);
}
