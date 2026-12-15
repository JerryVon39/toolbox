/**
 * main.js — bootstrap: shell icon hydration, sidebar nav + engine rail,
 * topbar crumb, hash router, theme, shortcuts, mobile drawer, overlays
 * and the last-resort error boundary.
 */

import { GROUPS, TOOLS, getTool, groupedTools } from "./registry.js";
import {
  h,
  iconEl,
  clear,
  hydrateIcons,
  setIcon,
  toast,
  initOverlays,
  renderEngineStatus,
  closeOverlay,
  openOverlay,
  closeAllOverlays,
} from "./ui.js";
import { fetchCapabilities } from "./api.js";
import { watchEngines } from "./engines.js";
import { renderHome } from "./home.js";
import { renderWorkspace } from "./workspace.js";
import { initHistory, openHistory, closeHistory, isHistoryOpen } from "./history.js";
import { initPalette, openPalette, closePalette, isPaletteOpen } from "./palette.js";
import { migratePreferences, savePreference } from "./preferences.js";
import {
  openStoragePanel,
  closeStoragePanel,
  isStorageOpen,
} from "./storage.js";

const THEME_COLORS = { light: "#F2F4F7", dark: "#10141B" };
const MOBILE_QUERY = "(max-width: 860px)";

const mobileMedia = window.matchMedia(MOBILE_QUERY);
const recentErrorToasts = new Map();

let currentCleanup = null;
let initialRender = true;
let navHandle = null;
let connectErrorShown = false;

/* ------------------------------------------------------------------ *
 * Theme
 * ------------------------------------------------------------------ */

function currentTheme() {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

function applyTheme(theme, { persist = false } = {}) {
  document.documentElement.dataset.theme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLORS[theme] || THEME_COLORS.light);
  if (persist) {
    savePreference("theme", theme);
  }
  syncThemeButtons();
}

function syncThemeButtons() {
  const theme = currentTheme();
  const iconName = theme === "dark" ? "sun" : "moon";
  const label = theme === "dark" ? "切换为浅色主题" : "切换为深色主题";
  document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
    button.title = label;
    button.setAttribute("aria-label", label);
    const slot = button.querySelector("[data-icon]");
    if (slot) setIcon(slot, iconName, 18);
  });
}

function toggleTheme() {
  applyTheme(currentTheme() === "dark" ? "light" : "dark", { persist: true });
}

/* ------------------------------------------------------------------ *
 * Toasts with de-duplication (error boundary + connection failures)
 * ------------------------------------------------------------------ */

function toastErrorOnce(message) {
  const now = Date.now();
  const last = recentErrorToasts.get(message) || 0;
  if (now - last < 4000) return;
  recentErrorToasts.set(message, now);
  toast(message, { type: "error" });
}

/* ------------------------------------------------------------------ *
 * Sidebar navigation + engine rail
 * ------------------------------------------------------------------ */

function renderSideNav() {
  const nav = document.getElementById("sideNav");
  if (!nav) return;
  clear(nav);
  groupedTools().forEach(({ group, tools }) => {
    const groupEl = h("div", { class: "nav-group", "data-nav-group": group.id },
      h("div", { class: "nav-group-head" },
        h("span", { class: "nav-group-name" }, group.name),
        h("span", { class: "nav-group-count" }, String(tools.length))
      )
    );
    tools.forEach((tool) => {
      groupEl.appendChild(
        h("a",
          {
            class: "nav-item",
            href: "#/tool/" + tool.id,
            "data-nav-tool": tool.id,
            title: tool.name + " — " + tool.desc,
          },
          h("span", { class: "nav-item-icon", "aria-hidden": "true" }, iconEl(tool.icon, 18)),
          h("span", { class: "nav-item-label" }, tool.name)
        )
      );
    });
    nav.appendChild(groupEl);
  });
}

function markActiveNav(toolId) {
  document.querySelectorAll(".nav-item").forEach((item) => {
    const active = Boolean(toolId) && item.getAttribute("data-nav-tool") === toolId;
    item.classList.toggle("is-active", active);
    if (active) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
}

async function loadEngineRail() {
  const rail = document.getElementById("engineRail");
  if (!rail) return;
  watchEngines(data => renderEngineStatus(rail, data.engines));
  renderEngineStatus(rail, null, { variant: "rail", mode: "probing" });
  try {
    const data = await fetchCapabilities();
    renderEngineStatus(rail, data && data.engines, { variant: "rail" });
  } catch {
    renderEngineStatus(rail, null, { variant: "rail", mode: "error" });
    if (!connectErrorShown) {
      connectErrorShown = true;
      toastErrorOnce("无法连接后端服务，请确认 app.py 已启动。");
    }
  }
}

/* ------------------------------------------------------------------ *
 * Topbar crumb
 * ------------------------------------------------------------------ */

function renderCrumb(route) {
  const crumb = document.getElementById("crumb");
  if (!crumb) return;
  clear(crumb);
  const home = h("a", { href: "#/" }, "工具箱");
  if (route.name === "tool") {
    const tool = getTool(route.id);
    crumb.append(home, h("span", { class: "crumb-sep" }, "/"), h("span", {}, tool ? tool.name : "工具"));
  } else if (route.name === "history") {
    crumb.append(home, h("span", { class: "crumb-sep" }, "/"), h("span", {}, "历史记录"));
  } else {
    crumb.append(home);
  }
}

/* ------------------------------------------------------------------ *
 * Router
 * ------------------------------------------------------------------ */

function parseRoute() {
  const raw = (window.location.hash || "").replace(/^#\/?/, "");
  const path = raw.replace(/\/+$/, "");
  if (!path) return { name: "home" };
  if (path.startsWith("tool/")) {
    let id = "";
    try {
      id = decodeURIComponent(path.slice("tool/".length));
    } catch {
      // 非法 % 转义等损坏的链接：不要白屏，回首页并给出提示。
      return { name: "invalid" };
    }
    return getTool(id) ? { name: "tool", id } : { name: "unknown", target: "工具 " + id };
  }
  if (path === "history") return { name: "history" };
  return { name: "unknown", target: path };
}

function closeMobileNav({ silent = false } = {}) {
  if (!navHandle) return;
  const handle = navHandle;
  navHandle = null;
  closeOverlay(handle, { restoreFocus: !silent });
}

function renderRoute() {
  const view = document.getElementById("view");
  if (!view) return;
  const route = parseRoute();

  if (currentCleanup) {
    try { currentCleanup(); } catch (error) { console.error(error); }
    currentCleanup = null;
  }
  if (isPaletteOpen()) closePalette({ restoreFocus: false });
  if (isHistoryOpen()) closeHistory({ restoreFocus: false });
  if (isStorageOpen()) closeStoragePanel({ restoreFocus: false });
  closeMobileNav({ silent: true });
  // 兜底关闭确认弹窗等其余浮层：hashchange（含浏览器前进/后退）时
  // 浮层不能跨路由存活，否则会覆盖新页面、锁住滚动并泄漏到下一页（audit-r2 P1）。
  closeAllOverlays({ restoreFocus: false });
  clear(view);

  if (route.name === "tool") {
    const tool = getTool(route.id);
    currentCleanup = renderWorkspace(view, route.id);
    document.title = tool.name + " · 工具箱";
    markActiveNav(route.id);
    renderCrumb(route);
  } else {
    currentCleanup = renderHome(view);
    document.title = "工具箱 · 本机媒体工作台";
    markActiveNav(null);
    renderCrumb(route.name === "history" ? route : { name: "home" });
    if (route.name === "history") {
      window.requestAnimationFrame(() => openHistory());
    } else if (route.name === "unknown") {
      toast("找不到该页面：" + route.target + "，已返回首页。", { type: "error" });
      try { window.history.replaceState(null, "", "#/"); } catch { /* noop */ }
    } else if (route.name === "invalid") {
      toast("链接格式有误，已返回首页。", { type: "error" });
      try { window.history.replaceState(null, "", "#/"); } catch { /* noop */ }
    }
  }

  const main = document.querySelector(".app-main");
  if (main && typeof main.scrollTo === "function") {
    main.scrollTo({ top: 0, left: 0, behavior: "auto" });
  }
  window.scrollTo(0, 0);
  if (!initialRender) {
    view.focus({ preventScroll: true });
  }
  initialRender = false;
}

/* ------------------------------------------------------------------ *
 * Mobile sidebar drawer
 * ------------------------------------------------------------------ */

function isMobile() {
  return mobileMedia.matches;
}

function setSidebarState(sidebar, open) {
  sidebar.classList.toggle("is-open", open);
  sidebar.setAttribute("aria-hidden", open ? "false" : "true");
  if (open) sidebar.removeAttribute("inert");
  else sidebar.setAttribute("inert", "");
}

function syncNavA11y() {
  const sidebar = document.getElementById("sidebar");
  const toggle = document.getElementById("navToggle");
  if (!sidebar) return;
  if (isMobile()) {
    if (!navHandle) setSidebarState(sidebar, false);
  } else {
    if (navHandle) closeMobileNav({ silent: true });
    sidebar.removeAttribute("aria-hidden");
    sidebar.removeAttribute("inert");
    if (toggle) toggle.setAttribute("aria-expanded", "false");
  }
}

function openMobileNav() {
  const sidebar = document.getElementById("sidebar");
  const toggle = document.getElementById("navToggle");
  if (!sidebar || navHandle) return;
  sidebar.classList.add("is-open");
  sidebar.removeAttribute("inert");
  navHandle = openOverlay({
    el: sidebar,
    initialFocus: () => sidebar.querySelector(".nav-item, .search-trigger") || sidebar,
    onClose: () => {
      navHandle = null;
      setSidebarState(sidebar, false);
      if (toggle) toggle.setAttribute("aria-expanded", "false");
    },
  });
  sidebar.setAttribute("aria-hidden", "false");
  if (toggle) toggle.setAttribute("aria-expanded", "true");
}

function toggleMobileNav() {
  if (navHandle) closeMobileNav();
  else openMobileNav();
}

/* ------------------------------------------------------------------ *
 * Global events
 * ------------------------------------------------------------------ */

function bindShellEvents() {
  initOverlays(document.getElementById("scrim"));

  initPalette({
    palette: document.getElementById("palette"),
    input: document.getElementById("paletteInput"),
    list: document.getElementById("paletteList"),
    empty: document.getElementById("paletteEmpty"),
  });

  initHistory({
    drawer: document.getElementById("historyDrawer"),
    body: document.getElementById("historyBody"),
    sub: document.getElementById("historySub"),
    closeBtn: document.getElementById("historyClose"),
    clearBtn: document.getElementById("historyClear"),
  });

  const navToggle = document.getElementById("navToggle");
  if (navToggle) navToggle.addEventListener("click", toggleMobileNav);

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!target || typeof target.closest !== "function") return;

    const paletteTrigger = target.closest("[data-open-palette], #searchTrigger, #homeSearch");
    if (paletteTrigger) {
      event.preventDefault();
      openPalette();
      return;
    }

    const historyTrigger = target.closest("#historyBtn");
    if (historyTrigger) {
      event.preventDefault();
      if (isHistoryOpen()) closeHistory();
      else openHistory();
      return;
    }

    const storageTrigger = target.closest("[data-storage-open]");
    if (storageTrigger) {
      event.preventDefault();
      if (isStorageOpen()) closeStoragePanel();
      else openStoragePanel();
      return;
    }

    const navItem = target.closest(".nav-item");
    if (navItem) {
      const href = navItem.getAttribute("href") || "";
      if (href && window.location.hash === href) {
        // Same route: no hashchange fires, so flash the row instead of silence.
        event.preventDefault();
        navItem.classList.remove("is-flash");
        void navItem.offsetWidth;
        navItem.classList.add("is-flash");
        window.setTimeout(() => navItem.classList.remove("is-flash"), 700);
        if (mobileMedia.matches) closeMobileNav();
      }
      return;
    }

    const themeTrigger = target.closest("[data-theme-toggle]");
    if (themeTrigger) {
      event.preventDefault();
      toggleTheme();
    }
  });

  document.addEventListener("keydown", (event) => {
    const mod = event.ctrlKey || event.metaKey;
    const key = (event.key || "").toLowerCase();

    if (mod && !event.altKey && key === "k") {
      event.preventDefault();
      if (isPaletteOpen()) closePalette();
      else openPalette();
      return;
    }
  });

  if (typeof mobileMedia.addEventListener === "function") {
    mobileMedia.addEventListener("change", syncNavA11y);
  }
  syncNavA11y();

  window.addEventListener("hashchange", renderRoute);

  // Last-resort error boundary: never leave a dead page.
  window.addEventListener("error", (event) => {
    const message = event && event.message ? event.message : "页面发生未知错误";
    toastErrorOnce("页面出错：" + message);
  });
  window.addEventListener("unhandledrejection", (event) => {
    const reason = event.reason;
    if (reason && reason.name === "AbortError") {
      event.preventDefault();
      return;
    }
    const message = reason && reason.message ? reason.message : String(reason || "未知错误");
    toastErrorOnce("操作失败：" + message);
  });
}

/* ------------------------------------------------------------------ *
 * Boot
 * ------------------------------------------------------------------ */

function init() {
  migratePreferences(TOOLS.map(tool => tool.id));
  hydrateIcons(document);
  applyTheme(currentTheme(), { persist: false });
  renderSideNav();
  bindShellEvents();
  loadEngineRail();
  renderRoute();
  syncNavA11y();

  // Small debug surface for QA / manual checks; production pages never expose it.
  if (new URLSearchParams(window.location.search).get("debug") === "1") {
    window.__toolbox = {
      groups: GROUPS,
      tools: TOOLS,
      get route() { return parseRoute(); },
      navigate(hash) { window.location.hash = hash; },
      openPalette,
      closePalette,
      openHistory,
      closeHistory,
      toggleTheme,
    };
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init, { once: true });
} else {
  init();
}
