import { h, iconEl, toast } from "./ui.js";
import { uploadXHR } from "./api.js";
import { subtitleBurnButton, subtitleDisplayName } from "./subtitle-handoff.js";
import { closeHistory, refreshHistoryDrawer } from "./history.js";

const endpoint = "/api/media/subtitles/edit";
const drafts = new Map();
let notified = false;
function notifyDrafts() {
  const dirty = [...drafts.values()].some(draft => draft.unsaved());
  if (dirty === notified) return;
  notified = dirty;
  window.chrome?.webview?.postMessage({ kind: dirty ? "draft-pending" : "draft-clear" });
}
window.addEventListener("beforeunload", event => {
  if (![...drafts.values()].some(draft => draft.unsaved())) return;
  event.preventDefault();
  event.returnValue = true;
});
const btn = (name, fn, kind = "secondary") =>
  h("button", { type: "button", class: "btn btn-sm btn-" + kind, onClick: fn }, name);

function toMillis(text) {
  const m = /^(\d{1,5}):([0-5]\d):([0-5]\d)[,.](\d{3})$/.exec(text.trim());
  return m ? (((+m[1] * 60 + +m[2]) * 60 + +m[3]) * 1000 + +m[4]) : NaN;
}

function timestamp(ms) {
  return [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
    .map(n => String(n).padStart(2, "0")).join(":") + "," + String(ms % 1000).padStart(3, "0");
}

export function editButton(file) {
  if (!/\.(srt|vtt)$/i.test(file?.name || "") || file.available === false) return null;
  return btn("校订字幕", event => {
    event.stopPropagation();
    closeHistory({ restoreFocus: false });
    openEditor(file);
  }, "ghost");
}

export function editorLauncher(getEncoding) {
  const input = h("input", { type: "file", accept: ".srt,.vtt", hidden: true,
    onChange() {
      if (input.files.length) openEditor(input.files[0], getEncoding());
      input.value = "";
    } });
  const resume = h("div", { class: "editor-drafts" });
  const root = h("div", { class: "editor-launch" }, input, btn("打开 SRT / WebVTT 校订", () => input.click()), resume);
  function update() {
    resume.replaceChildren(...[...drafts.values()].map(d => btn("继续校订 · " + d.name, () => d.open(), "ghost")));
  }
  update();
  root.updateDrafts = update;
  return root;
}

async function openEditor(source, encoding = "auto") {
  const local = source instanceof File;
  const key = local ? source : source.category + "/" + source.name;
  if (drafts.has(key)) return drafts.get(key).open();
  const name = local ? source.name : subtitleDisplayName(source);
  try {
    const data = new FormData();
    data.append("encoding", encoding);
    if (local) data.append("file", source);
    else {
      const response = await fetch(source.inline_url, { cache: "no-store" });
      if (!response.ok) throw new Error("字幕文件已不存在，请重新选择。");
      data.append("file", await response.blob(), name);
    }
    const { cues, lossy } = await uploadXHR(endpoint, data);
    if (!drafts.has(key)) drafts.set(key, createEditor(key, name, cues, lossy));
    drafts.get(key).open();
  } catch (error) { toast(error.message, { type: "error" }); }
}

export function editLocal(file, encoding) { return openEditor(file, encoding); }

function createEditor(key, name, cues, lossy) {
  let index = 0, mediaUrl, dirty = false, saving = false;
  const undo = [];
  const search = h("input", { class: "control", type: "search", placeholder: "查找字幕文字", "aria-label": "查找字幕文字" });
  const count = h("span", { class: "editor-count", role: "status" });
  const list = h("div", { class: "cue-list", "aria-label": "字幕条目" });
  const title = h("strong");
  const start = h("input", { class: "control", "aria-label": "开始时间", spellcheck: "false" });
  const end = h("input", { class: "control", "aria-label": "结束时间", spellcheck: "false" });
  const text = h("textarea", { class: "control", rows: "4", "aria-label": "字幕正文" });
  const feedback = h("p", { role: "status", class: "cue-feedback" });
  const player = h("video", { controls: true, hidden: true, preload: "metadata" });
  const file = h("input", { type: "file", hidden: true, accept: "audio/*,video/*", onChange() {
    if (!file.files.length) return;
    if (mediaUrl) URL.revokeObjectURL(mediaUrl);
    mediaUrl = URL.createObjectURL(file.files[0]);
    player.hidden = false;
    player.src = mediaUrl;
    file.value = "";
  } });
  player.onloadedmetadata = validate;
  player.onerror = () => { feedback.textContent = "浏览器无法播放此媒体，仍可校订字幕。"; };
  const listen = btn("试听本条", async () => {
    if (!mediaUrl) { file.click(); return; }
    if (!validate()) return;
    try {
      player.currentTime = toMillis(start.value) / 1000;
      await player.play();
    } catch { feedback.textContent = "无法定位此时间，请检查媒体文件和时间。"; }
  });
  player.ontimeupdate = () => {
    if (!player.paused && player.currentTime >= toMillis(end.value) / 1000) player.pause();
  };
  const merge = btn("合并下一条", () => {
    if (!validate()) return;
    const current = cues[index], next = cues[index + 1];
    if (!next || issue(index + 1)) { feedback.textContent = "请先修正下一条的时间和正文。"; return; }
    remember(2);
    cues.splice(index, 2, { ...current, start: timestamp(Math.min(toMillis(current.start), toMillis(next.start))),
      end: timestamp(Math.max(toMillis(current.end), toMillis(next.end))), text: current.text + "\n" + next.text });
    changed();
  });
  const split = btn("从光标拆分", () => {
    const at = text.selectionStart;
    const a = text.value.slice(0, at).trimEnd(), b = text.value.slice(at).trimStart();
    if (!a.trim() || !b.trim() || /[\uD800-\uDBFF]$/.test(a)) {
      feedback.textContent = "请将光标放在要分开的两段文字之间。";
      text.focus();
      return;
    }
    if (!validate()) return;
    const left = toMillis(start.value), right = toMillis(end.value);
    if (right - left < 2) { feedback.textContent = "时间太短，无法拆分。"; return; }
    const boundary = timestamp(Math.max(left + 1, Math.min(right - 1, left + Math.round((right-left) * at / text.value.length))));
    remember(1, 2);
    const cue = cues[index];
    cues.splice(index, 1, { ...cue, end: boundary, text: a }, { ...cue, start: boundary, text: b });
    changed();
  });
  const back = btn("撤销", () => {
    const action = undo.pop();
    if (!action) return;
    index = action.index;
    cues.splice(index, action.remove, ...action.rows);
    changed();
    text.focus({ preventScroll: true });
  });
  const output = h("div", { class: "bench-actions editor-output", role: "status" });
  const save = btn("另存 SRT", async () => {
    if (saving) return;
    const invalid = cues.findIndex((_, i) => issue(i));
    if (invalid >= 0) { search.value = ""; renderList(); select(invalid); return; }
    const rows = cues.map((c, i) => (i + 1) + "\n" + c.start.trim() + " --> " + c.end.trim() +
      c.suffix + "\n" + c.text);
    const data = new FormData();
    data.append("mode", "save");
    data.append("count", String(rows.length));
    data.append("file", new Blob([rows.join("\n\n") + "\n"], { type: "text/plain" }), name.replace(/\.vtt$/i, ".srt"));
    saving = save.disabled = true;
    notifyDrafts();
    form.inert = true;
    try {
      const result = await uploadXHR(endpoint, data);
      const saved = result.files[0];
      dirty = false;
      refreshHistoryDrawer();
      output.replaceChildren(h("span", {}, "已另存"), h("a", { href: saved.url, download: saved.name }, "下载 SRT"),
        subtitleBurnButton("subtitle-convert", saved));
    } catch (error) { feedback.textContent = error.message; }
    finally { saving = save.disabled = form.inert = false; notifyDrafts(); }
  }, "primary");

  const discard = btn("放弃草稿", () => {
    if (!dirty || discard.textContent === "确认放弃") {
      dirty = false;
      dialog.close();
    } else {
      discard.textContent = "确认放弃";
    }
  }, "ghost");
  const form = h("div", { class: "cue-fields" }, title,
    lossy && h("p", { class: "cue-feedback" }, "WebVTT 的复杂样式和定位无法完整保留。请核对后另存 SRT。"),
    h("div", { class: "cue-times" }, h("label", {}, "开始", start), h("label", {}, "结束", end)),
    h("label", {}, "字幕正文", text), feedback, h("div", { class: "bench-actions" }, back, split, merge, discard),
    h("div", { class: "bench-actions" }, file, btn("选择本地音视频", () => file.click()), listen),
    player, output);
  const dialog = h("dialog", { class: "bench-dialog subtitle-editor", "aria-label": "字幕校订" },
    h("header", {}, h("h2", {}, "字幕校订"), h("span", { class: "cue-name", title: name }, name),
      h("button", { class: "icon-btn", "aria-label": "关闭字幕校订", onClick: () => dialog.close() }, iconEl("x", 18))),
    h("div", { class: "editor-grid" }, h("section", { class: "cue-rail" }, search, count, list), form),
    h("footer", {}, h("span", {}, "切换工具保留未保存的草稿，刷新后清空。"), save));
  function issue(i) {
    const c = cues[i], a = toMillis(c.start), b = toMillis(c.end);
    if (!Number.isFinite(a + b) || a >= b) return "请使用 00:00:00,000 格式，结束时间须晚于开始。";
    if (!c.text.trim() || c.text.split("\n").some(line => !line.trim())) return "正文不能为空或含空行。";
    return "";
  }
  function validate() {
    if (text.disabled) return false;
    let warnings = 0;
    let lastEnd = 0;
    for (const cue of cues) {
      const a = toMillis(cue.start), b = toMillis(cue.end);
      if (a < lastEnd || b > player.duration * 1000) warnings++;
      lastEnd = Math.max(lastEnd, b || 0);
    }
    const error = issue(index);
    feedback.textContent = error ? "第 " + (index+1) + " 条 · " + error :
      warnings ? "有 " + warnings + " 条字幕重叠、倒序或超出媒体时长，请核对。另存会保留原时间。" : "";
    return !error;
  }
  function remember(n = 1, remove = 1) {
    undo.push({ index, remove, rows: cues.slice(index, index+n).map(row => ({ ...row })) });
    if (undo.length > 80) undo.shift();
  }
  function mark() {
    dirty = true;
    notifyDrafts();
    discard.textContent = "放弃草稿";
    back.disabled = false;
    output.replaceChildren();
  }
  function changed() {
    mark();
    search.value = "";
    renderList();
    select(index);
  }
  function renderList() {
    const term = search.value.trim().toLowerCase();
    const visible = [];
    cues.forEach((cue, i) => {
      if (!cue.text.toLowerCase().includes(term)) return;
      visible.push(h("button", { class: "cue-line", type: "button", dataset: { index: i }, tabindex: "-1",
        "aria-current": i === index ? "true" : "false", onClick: () => select(i) },
        h("small", {}, (i+1) + " · " + cue.start), h("span", {}, cue.text)));
    });
    count.textContent = term ? visible.length + " 条匹配" : "共 " + cues.length + " 条";
    list.replaceChildren(...visible);
    const target = list.querySelector('[aria-current="true"]') || list.firstElementChild;
    start.disabled = end.disabled = text.disabled = split.disabled = listen.disabled = !target;
    if (!target) {
      player.pause();
      merge.disabled = true;
      start.value = end.value = text.value = "";
      title.textContent = "没有匹配的字幕";
      feedback.textContent = "请更换关键词或清空搜索。";
      return;
    }
    target.tabIndex = 0;
    return Number(target.dataset.index);
  }
  function select(i) {
    if (i === undefined || text.disabled) return;
    player.pause();
    index = i;
    const c = cues[i];
    title.textContent = "第 " + (i+1) + " 条";
    start.value = c.start;
    end.value = c.end;
    text.value = c.text;
    merge.disabled = !list.querySelector('[data-index="' + (i+1) + '"]');
    merge.title = merge.disabled && i < cues.length-1 ? "请清空搜索，核对下一条后再合并。" : "";
    back.disabled = !undo.length;
    const previous = list.querySelector('[aria-current="true"]');
    if (previous) previous.setAttribute("aria-current", "false");
    const tab = list.querySelector('[tabindex="0"]');
    if (tab) tab.tabIndex = -1;
    const active = list.querySelector('[data-index="' + i + '"]');
    active?.setAttribute("aria-current", "true");
    if (active) active.tabIndex = 0;
    active?.scrollIntoView({ block: "nearest" });
    validate();
  }
  for (const [input, field] of [[start, "start"], [end, "end"], [text, "text"]]) {
    let previous = null;
    input.onfocus = () => { previous = null; };
    input.oninput = event => {
      if (previous !== cues[index]) remember();
      previous = cues[index];
      previous[field] = input.value;
      mark();
      const row = list.querySelector('[data-index="' + index + '"]');
      if (row) {
        row.firstChild.textContent = (index+1) + " · " + start.value;
        row.lastChild.textContent = text.value;
      }
      if (field === "text" && !event.isComposing) keepEditedCueVisible();
      validate();
    };
  }
  list.onkeydown = event => {
    if (!["ArrowUp", "ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === "ArrowUp" ? event.target.previousElementSibling : event.target.nextElementSibling;
    if (next) { next.focus(); select(Number(next.dataset.index)); }
  };
  function keepEditedCueVisible() {
    const term = search.value.trim().toLowerCase();
    if (!term || text.value.toLowerCase().includes(term)) return;
    // Editing the matched phrase must never redirect the next keystroke
    // to a different cue. Keep the caret and show its unfiltered context.
    search.value = "";
    renderList();
    merge.disabled = index === cues.length - 1;
    merge.title = "";
    list.querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest" });
  }
  text.addEventListener("compositionend", keepEditedCueVisible);
  let composing = false;
  search.addEventListener("compositionstart", () => { composing = true; });
  search.addEventListener("compositionend", () => { composing = false; select(renderList()); });
  search.oninput = event => {
    if (!composing && !event.isComposing) select(renderList());
  };
  const close = () => dialog.close();
  dialog.onclose = () => {
    player.pause();
    window.removeEventListener("hashchange", close);
    if (!dirty && !saving) {
      drafts.delete(key);
      if (mediaUrl) URL.revokeObjectURL(mediaUrl);
      dialog.remove();
    }
    notifyDrafts();
    document.querySelector(".editor-launch")?.updateDrafts();
  };
  return { name, unsaved: () => dirty || saving, open() {
    if (dialog.open) return;
    discard.textContent = "放弃草稿";
    document.body.append(dialog);
    dialog.showModal();
    window.addEventListener("hashchange", close);
    select(renderList());
  } };
}
