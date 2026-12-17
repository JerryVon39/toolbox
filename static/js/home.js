/** Home catalog. The registry owns the tools, the hash owns the category. */
import { toolIssue, watchEngines } from "./engines.js";
import { getTool, getGroup, GROUPS, TOOLS, toolsInGroup } from "./registry.js";
import { h, iconEl, ICONS } from "./ui.js";
import { fetchCapabilities } from "./api.js";
import { getHistoryItems, openHistory, renderHistoryList } from "./history.js";
import { getPreference, savePreference } from "./preferences.js";

let renderToken = 0;
const defaults = ["pdf-merge", "image-convert", "checksum"];
const captions = { "pdf-merge": "整理多份文档", "image-convert": "快速切换格式", checksum: "核对文件完整性" };

export function favorites() {
  const ids = getPreference("favorites");
  return Array.isArray(ids) ? [...new Set(ids.filter(getTool))] : defaults;
}

// Artwork is static SVG. Only the trusted tool registry supplies icon paths.
function illustration(tool) {
  const card = '<rect x="26" y="17" width="82" height="82" rx="16" fill="white"/>';
  let art;
  if (tool.id.startsWith("pdf-")) {
    art = `<g transform="rotate(7 68 60)">
      <path d="M43 10H85L106 31V100Q106 107 99 107H43Q33 107 33 97V20Q33 10 43 10" fill="white"/>
      <path d="M85 10V24Q85 31 92 31H106" fill="#ffc6ad"/>
      <path d="M47 40H89M47 49H75M47 93H88" stroke="#efc3b1" stroke-width="4" stroke-linecap="round"/>
      </g><rect x="15" y="56" width="70" height="30" rx="6" fill="#e65d30"/>
      <text x="50" y="77" text-anchor="middle" fill="white" font-size="19" font-weight="800">PDF</text>`;
  } else if (tool.group === "image") {
    art = `<g transform="rotate(8 71 61)">
      <rect x="19" y="19" width="103" height="83" rx="10" fill="white"/>
      <rect x="26" y="26" width="89" height="66" rx="5" fill="#c6f2e8"/>
      <circle cx="92" cy="43" r="9" fill="#ffb450"/>
      <path d="M26 87V75L55 44L99 92H31Q26 92 26 87" fill="#258c78"/>
      <path d="M54 92L91 56L115 79V87Q115 92 110 92" fill="#55bfa3"/></g>`;
  } else if (tool.id === "checksum") {
    art = `<g transform="rotate(8 67 58)">${card}
      <path d="M67 28L95 39V55Q95 76 67 89Q39 76 39 55V39Z" fill="#e6e1ff"/>
      <path d="M67 28L95 39V55Q95 76 67 89Z" fill="#cec7ff"/>
      <path d="M55 56L64 65L81 47" fill="none" stroke="#6253be" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/></g>`;
  } else {
    art = `<g transform="rotate(7 67 58)">${card}<svg x="43" y="34" width="48" height="48" viewBox="0 0 24 24"
      stroke="currentColor" stroke-linejoin="round" stroke-linecap="round" stroke-width="1.65" fill="none">${ICONS[tool.icon]}</svg></g>`;
  }
  return h("span", { class: "card-art", "aria-hidden": "true", html:
    `<svg viewBox="0 0 138 124" fill="none">
      <rect x="15" y="21" width="85" height="83" rx="13" fill="currentColor" opacity=".34" transform="rotate(-14 57 62)"/>
      ${art}</svg>` });
}

function tile(tool, pinned, issue, quick = false) {
  const label = (pinned ? "取消收藏" : "收藏") + tool.name;
  return h("article", { class: "tile", "data-group": tool.group },
    h("a", { class: quick ? "shortcut" : "tool-card", href: "#/tool/" + tool.id, "data-tool": tool.id },
      quick ? h("span", { class: "shortcut-category" }, iconEl(tool.icon, 16), getGroup(tool.group).name)
        : h("span", { class: "tile-icon" }, iconEl(tool.icon, 21)),
      h("span", { class: "tile-copy" },
        h("strong", {}, tool.name),
        h("span", { class: "tile-desc" }, quick ? captions[tool.id] || "打开工具" : tool.desc, quick && iconEl("arrow-right", 15)),
        h("span", { class: "engine-issue", hidden: !issue }, issue)
      ),
      quick ? illustration(tool) : null
    ),
    h("button", { class: "pin", type: "button", "data-pin": tool.id, title: label,
      "aria-label": label, "aria-pressed": String(pinned) }, iconEl("star", 17))
  );
}

function recentSection() {
  const list = h("div", { class: "home-recent-list" });
  const count = h("span", { class: "group-count" }, "");
  const section = h("section",
    { class: "home-section home-recent", id: "homeRecent", hidden: true },
    h("div", { class: "group-head" },
      h("h2", { class: "group-name" }, "最近记录"),
      count,
      h("button", { class: "section-link", type: "button", onClick: openHistory }, "全部记录", iconEl("arrow-right", 16))
    ),
    list
  );
  return { section, list, count };
}

async function loadRecent(recent, token) {
  try {
    const items = await getHistoryItems();
    if (token !== renderToken) return;
    const latest = items.slice(0, 4);
    if (!latest.length) {
      recent.section.hidden = true;
      return;
    }
    recent.count.textContent = latest.length + " 条";
    renderHistoryList(recent.list, latest, { removable: false });
    recent.section.hidden = false;
  } catch {
    if (token === renderToken) recent.section.hidden = true;
  }
}

export function renderHome(container, group = "all") {
  const token = ++renderToken;
  const search = document.getElementById("homeSearch");
  search.value = "";
  let ids = favorites();
  let data;
  let onlyReady = false;
  const recent = recentSection();
  const count = h("span", { class: "group-count", role: "status" });
  const grid = h("div", { class: "tool-grid" });
  const quick = h("div", { class: "quick-grid" });
  const featured = h("section", { class: "featured" }, h("div", { class: "catalog-heading" },
    h("h2", {}, "常用工具"),
    h("a", { class: "section-link", href: "#/group/favorites" }, "我的收藏", iconEl("arrow-right", 16))), quick);
  const only = h("button", { type: "button", id: "onlyReady", disabled: true, "aria-pressed": "false",
    onClick: () => { onlyReady = !onlyReady; render(); } }, h("span", { class: "ready-switch", "aria-hidden": "true" }), "仅看可用");
  const title = getGroup(group)?.name || (group === "favorites" ? "我的收藏" : "全部工具");
  const picker = h("select", { class: "category-picker", "aria-label": "选择工具分类",
    onChange: () => { location.hash = picker.value === "all" ? "#/" : "#/group/" + picker.value; } },
    ...[{ id: "all", name: "全部工具" }, { id: "favorites", name: "我的收藏" }, ...GROUPS]
      .map(item => h("option", { value: item.id, selected: item.id === group }, item.name)));
  const home = h("section", { class: "home" },
    h("h1", { class: "sr-only" }, "工具箱 · " + title),
    featured,
    h("section", { class: "home-tools" },
      h("div", { class: "catalog-heading" }, h("h2", {}, title), picker, count, only),
      grid
    ),
    recent.section
  );
  container.replaceChildren(home);

  function reset() {
    search.value = "";
    onlyReady = false;
    render();
    search.focus();
  }

  function render() {
    const query = search.value.trim().toLowerCase();
    const issue = tool => toolIssue(tool, data);
    const matches = tool => (!onlyReady || !issue(tool)) &&
      [tool.name, tool.id, tool.desc, tool.keywords, tool.engine].join(" ").toLowerCase().includes(query);
    const pinned = ids.map(getTool);
    const tools = group === "all" ? TOOLS : group === "favorites" ? pinned : toolsInGroup(group);
    const visible = tools.filter(matches);
    if (group === "all") visible.sort((a, b) => Number(!!issue(a)) - Number(!!issue(b)));
    const shortcuts = pinned.filter(matches).slice(0, 3);
    featured.hidden = group !== "all" || !!query || !shortcuts.length;
    quick.replaceChildren(...shortcuts.map(tool => tile(tool, true, issue(tool), true)));
    only.setAttribute("aria-pressed", String(onlyReady));
    count.textContent = visible.length + " 项";
    grid.replaceChildren(...visible.map(tool => tile(tool, ids.includes(tool.id), issue(tool))));
    if (!visible.length) {
      const empty = group === "favorites" && !ids.length;
      grid.append(h("div", { class: "catalog-empty" },
        h("p", {}, empty ? "还没有收藏。点击工具旁的星标，即可固定到首页。" : "当前分类下没有符合条件的工具。"),
        empty ? h("a", { href: "#/" }, "浏览全部工具") : h("button", { type: "button", onClick: reset }, "清除筛选")));
    }
  }

  home.addEventListener("click", event => {
    const button = event.target.closest("[data-pin]");
    if (!button) return;
    const id = button.dataset.pin;
    const scope = quick.contains(button) ? quick : grid;
    ids = ids.includes(id) ? ids.filter(key => key !== id) : [id, ...ids];
    savePreference("favorites", ids);
    document.querySelector('[data-nav-group="favorites"] .nav-count').textContent = ids.length;
    render();
    (scope.querySelector('[data-pin="' + id + '"]') || scope.querySelector(".pin") ||
      grid.querySelector("a") || search).focus({ preventScroll: true });
  });
  function update(result) {
    if (token !== renderToken || result === data) return;
    data = result;
    only.disabled = false;
    only.removeAttribute("title");
    const active = document.activeElement;
    const target = active?.dataset.pin ? "data-pin" : "data-tool";
    const scope = quick.contains(active) ? quick : grid;
    const id = active && scope.contains(active) && active.getAttribute(target);
    render();
    if (id) scope.querySelector("[" + target + '="' + id + '"]')?.focus({ preventScroll: true });
  }
  search.addEventListener("input", render);
  const unsubscribe = watchEngines(update);
  render();
  fetchCapabilities().then(update).catch(() => {
    only.title = "检测失败，请打开引擎管理重试";
  });
  if (group === "all") loadRecent(recent, token);
  return () => {
    search.removeEventListener("input", render);
    unsubscribe();
    renderToken += 1;
  };
}
