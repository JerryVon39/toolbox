/** QR and Markdown inputs are session-only unless the user opts in per tool. */
import { h, confirmDialog } from "./ui.js";
import { draftPreferences, writeDraft } from "./preferences.js";

const drafts = new Map();
const hasPending = () => [...drafts.values()].some(d => d.pending || d.failed);
let notified = false;
function notifyHost() {
  const pending = hasPending();
  if (notified === pending) return;
  notified = pending;
  window.chrome?.webview?.postMessage({ kind: pending ? "text-pending" : "text-clear" });
}

function createDraft(key, initial) {
  const { saved, browser } = draftPreferences(key);
  const enabled = saved?.remember_text === "1";
  const legacy = [...new Set([enabled ? null : saved?.text, browser?.text]
    .filter(text => typeof text === "string" && text.length))];
  return { key, enabled, legacy, text: enabled ? saved.text : initial, notice: "", failed: false,
    pending: false, revision: 0, chain: Promise.resolve(), refresh: () => {} };
}

function save(draft, immediate = false) {
  clearTimeout(draft.timer);
  const revision = ++draft.revision;
  draft.pending = true;
  notifyHost();
  draft.failed = false;
  draft.notice = draft.enabled ? "正在保存…" : "正在清除本机副本…";
  draft.refresh();
  const flush = () => {
    draft.timer = null;
    draft.chain = draft.chain.then(async () => {
      if (revision !== draft.revision) return;
      try {
        await writeDraft(draft.key, draft.enabled ? { remember_text: "1", text: draft.text } : {});
        if (revision !== draft.revision) return;
        draft.legacy = [];
        draft.notice = draft.enabled ? "已保存到本机。" : "已清除本机副本，当前输入仍在本页。";
      } catch (error) {
        if (revision !== draft.revision) return;
        draft.failed = true;
        draft.notice = (draft.enabled ? "未保存。" : "未确认清除，旧稿可能仍在。") +
          (error instanceof TypeError ? "无法连接本机服务，请重试。" : error.message);
      } finally {
        if (revision === draft.revision) {
          draft.pending = false;
          notifyHost();
          draft.refresh();
        }
      }
    });
  };
  if (immediate) flush();
  else draft.timer = setTimeout(flush, 450);
}

window.addEventListener("beforeunload", event => {
  if (!hasPending()) return;
  event.preventDefault();
  event.returnValue = true;
});

export function bindTextDraft(tool, input, update) {
  if (!drafts.has(tool)) drafts.set(tool, createDraft("params." + tool, input.value));
  const draft = drafts.get(tool);
  const checkbox = h("input", { type: "checkbox" });
  const message = h("span", { role: "status", class: "field-note" });
  const button = (label, onClick) => h("button", { class: "btn btn-ghost btn-sm", type: "button", onClick }, label);
  const retry = button("重试", () => save(draft, true));
  const clear = button("清除已存正文", async () => {
    if (!await confirmDialog({ title: "清除已存正文？", message: "移除本工具在本机和当前浏览器保存的正文，关闭记忆。当前输入保留。",
      confirmLabel: "清除", danger: true })) return;
    draft.enabled = false;
    save(draft, true);
  });
  const old = h("div", { class: "bench-actions" }, h("span", { class: "field-note" }, "发现旧版保存的正文。"),
    draft.legacy.map((text, i) => button("恢复旧稿" + (draft.legacy.length > 1 ? " " + (i + 1) : ""), async () => {
      if (input.value && input.value !== initial && !await confirmDialog({ title: "恢复旧稿？",
        message: "恢复后将替换当前输入。", confirmLabel: "恢复" })) return;
      input.value = text;
      changed();
    })));
  const panel = h("div", { class: "text-draft" }, old,
    h("div", { class: "bench-actions" }, h("label", {}, checkbox, " 记住正文"), clear, retry), message);
  const initial = input.value;
  function refresh() {
    checkbox.checked = draft.enabled;
    old.hidden = !draft.legacy.length;
    clear.hidden = !draft.enabled && !draft.legacy.length && !draft.failed;
    retry.hidden = !draft.failed;
    message.textContent = draft.notice || (draft.enabled ? "正文保存在本机数据目录。" : "正文只在本页保留，刷新或退出后清空。");
  }
  function changed() {
    draft.text = input.value;
    update(draft.text);
    if (draft.enabled) save(draft);
  }
  checkbox.onchange = async () => {
    if (checkbox.checked && draft.legacy.length && !await confirmDialog({ title: "用当前输入替换旧稿？",
      message: "开启记忆会将当前正文保存到本机，并移除旧版副本。", confirmLabel: "替换并记住" })) {
      refresh();
      return;
    }
    draft.enabled = checkbox.checked;
    save(draft, true);
  };
  draft.refresh = refresh;
  input.value = draft.text;
  input.addEventListener("input", changed);
  refresh();
  return { panel, changed, dispose() {
    if (draft.refresh === refresh) draft.refresh = () => {};
    if (draft.timer) save(draft, true);
  } };
}
