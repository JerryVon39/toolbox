/** Home catalog. The registry owns the tools, the hash owns the category. */
import { toolIssue, watchEngines } from "./engines.js";
import { getTool, getGroup, GROUPS, TOOLS, toolsInGroup } from "./registry.js";
import { h, iconEl, ICONS } from "./ui.js";
import { fetchCapabilities } from "./api.js";
import { getHistoryItems, renderHistoryList } from "./history.js";
import { getPreference, savePreference } from "./preferences.js";

let renderToken = 0;
const defaults = ["pdf-merge", "image-convert", "checksum"];
const captions = { "pdf-merge": "整理多份文档", "image-convert": "快速切换格式", checksum: "核对文件完整性" };

export function favorites() {
  const ids = getPreference("favorites");
  return Array.isArray(ids) ? [...new Set(ids.filter(getTool))] : defaults;
}

// Only registry icons and static paths are used in these illustrations.
function illustration(tool) {
  let art;
  if (tool.id.startsWith("pdf-")) {
    art = '<rect x="24" y="20" width="64" height="78" rx="8" fill="#e88b65" transform="rotate(-12 56 59)"/>' +
      '<rect x="38" y="18" width="64" height="78" rx="8" fill="white"/>' +
      '<path d="M53 36h33M53 46h22" stroke="#eeae94" stroke-width="4"/>' +
      '<rect x="24" y="57" rx="5" width="61" height="26" fill="#de5a31"/>' +
      '<text x="36" y="76" fill="white" font-weight="800" font-size="17">PDF</text>';
  } else if (tool.group === "image") {
    art = '<rect x="20" y="27" width="81" height="64" rx="9" fill="#72c4af" transform="rotate(-12 60 64)"/>' +
      '<rect x="27" y="23" width="83" height="66" rx="8" fill="white"/>' +
      '<rect x="34" y="30" width="69" height="52" rx="4" fill="#c3ede4"/>' +
      '<circle cx="85" cy="44" r="7" fill="#f8a840"/><path d="M34 82V69L57 45 89 82" fill="#258c78"/>' +
      '<path d="M57 82 87 56 103 72V82" fill="#45b698"/>';
  } else {
    art = '<rect x="16" y="26" rx="12" width="85" height="72" fill="currentColor" opacity=".26" transform="rotate(-10 70 54)"/>' +
      '<rect x="26" y="20" rx="12" width="83" height="72" fill="white"/>' +
      '<svg x="42" y="31" width="50" height="50" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.6" fill="none">' +
      ICONS[tool.icon] + '</svg>';
  }
  return h("span", { class: "card-art", "aria-hidden": "true", html: '<svg viewBox="0 0 125 110">' + art + '</svg>' });
}

function tile(tool, pinned, issue, quick = false) {
  const label = (pinned ? "取消收藏" : "收藏") + tool.name;
  return h("article", { class: "tile", "data-group": tool.group },
    h("a", { class: quick ? "shortcut" : "tool-card", href: "#/tool/" + tool.id, "data-tool": tool.id },
      h("span", { class: "tile-icon" }, iconEl(tool.icon, 19)),
      h("span", { class: "tile-copy" },
        h("strong", {}, tool.name),
        h("span", { class: "tile-desc" }, quick ? captions[tool.id] || getGroup(tool.group).name : tool.desc),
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
      count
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
  const featured = h("section", { class: "featured" }, h("h2", {}, "常用工具"), quick);
  const only = h("button", { type: "button", id: "onlyReady", disabled: true, "aria-pressed": "false",
    onClick: () => { onlyReady = !onlyReady; render(); } }, "仅看可用");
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
