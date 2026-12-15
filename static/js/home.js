/**
 * home.js — home view: hero, command search, engine system strip,
 * recent history and the grouped tool card grid.
 */

import { openEngines, toolIssue, watchEngines } from "./engines.js";
import { getTool, groupedTools, TOOL_COUNT } from "./registry.js";
import {
  h,
  iconEl,
  renderEngineStatus,
} from "./ui.js";
import { fetchCapabilities } from "./api.js";
import { getHistoryItems, renderHistoryList } from "./history.js";
import { openPalette } from "./palette.js";

let renderToken = 0;

function toolCard(tool) {
  return h("a",
    {
      class: "tool-card",
      href: "#/tool/" + tool.id,
      "data-tool": tool.id,
      title: tool.name + " — " + tool.desc,
    },
    h("span", { class: "tool-card-icon", "aria-hidden": "true" }, iconEl(tool.icon, 18)),
    h("span", { class: "tool-card-body" },
      h("span", { class: "tool-card-name" }, tool.name),
      h("span", { class: "tool-card-desc" }, tool.desc),
      h("span", { class: "engine-issue", hidden: true })
    ),
    h("span", { class: "tool-card-go", "aria-hidden": "true" }, iconEl("arrow-right", 16))
  );
}

function buildToolsGrid() {
  const section = h("section", { class: "home-tools", id: "homeTools" });
  groupedTools().forEach(({ group, tools }) => {
    const titleId = "home-group-" + group.id;
    const groupSection = h("section", { class: "tool-group", "data-group": group.id, "aria-labelledby": titleId },
      h("div", { class: "group-head" },
        h("span", { class: "group-icon", "aria-hidden": "true" }, iconEl(group.icon, 16)),
        h("h2", { class: "group-name", id: titleId }, group.name),
        h("span", { class: "group-count" }, tools.length + " 个工具")
      )
    );
    const grid = h("div", { class: "tool-grid" });
    tools.forEach((tool) => grid.appendChild(toolCard(tool)));
    groupSection.appendChild(grid);
    section.appendChild(groupSection);
  });
  return section;
}

function searchButton() {
  return h("button",
    {
      class: "home-search",
      id: "homeSearch",
      type: "button",
      "data-open-palette": "",
      "aria-label": "搜索工具（Ctrl K）",
      onClick: openPalette,
    },
    h("span", { class: "home-search-icon", "aria-hidden": "true" }, iconEl("search", 18)),
    "搜索工具、格式、功能…",
    h("kbd", { class: "home-search-kbd kbd" }, "Ctrl K")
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

/** Render the home view into #view. Returns a cleanup function. */
export function renderHome(container) {
  const token = ++renderToken;
  let disposed = false;

  const strip = h("div", { class: "system-strip", id: "systemStrip", "aria-label": "引擎状态" });
  const engineNote = h("p", { class: "muted", hidden: true });
  renderEngineStatus(strip, null, { variant: "strip", mode: "probing" });

  const recent = recentSection();

  const home = h("section", { class: "home" },
    h("header", { class: "home-hero" },
      h("div", { class: "home-intro" },
        h("h1", { class: "home-title" }, "本机媒体工作台"),
        h("p", { class: "home-lede" }, TOOL_COUNT + " 个工具，处理字幕、音视频、文档、图片和文本。"),
        searchButton()
      ),
      h("div", { class: "home-engines" },
        h("div", { class: "engine-heading" },
          h("h2", { class: "home-engines-title" }, "引擎状态"),
          h("button", { class: "engine-link", type: "button", onClick: openEngines }, "管理引擎")),
        strip,
        engineNote
      )
    ),
    recent.section,
    buildToolsGrid()
  );

  container.replaceChildren(home);

  function update(data) {
    if (disposed) return;
    renderEngineStatus(strip, data.engines, { variant: "strip" });
    engineNote.hidden = true;
    home.querySelectorAll(".tool-card").forEach(card => {
      const issue = card.querySelector(".engine-issue");
      issue.textContent = toolIssue(getTool(card.dataset.tool), data);
      issue.hidden = !issue.textContent;
    });
  }
  const unsubscribe = watchEngines(update);
  fetchCapabilities().then(update).catch(() => {
    if (disposed) return;
    renderEngineStatus(strip, null, { variant: "strip", mode: "error" });
    engineNote.hidden = false;
    engineNote.textContent = "检测失败，请打开引擎管理重试。";
  });
  loadRecent(recent, token);

  return () => {
    unsubscribe();
    disposed = true;
    renderToken += 1;
  };
}
