/** Read-only overview for the current selection. Conversion checks each file again at the queue head. */
import * as api from "./api.js";
import { report, release, validatePlan, withDeadline } from "./media-preflight.js";
import { h, iconEl, toast } from "./ui.js";

export const probeURL = "/api/ffmpeg/preflight";
const labels = { pending: "待检查", checking: "预检中", ready: "可转换", review: "需确认",
  blocked: "无法转换", error: "检查失败" };

export function assess(data, format, options) {
  validatePlan(data, format, options);
  return data.blocking.length ? "blocked" : data.review_reasons.length ? "review" : "ready";
}

export function reasons(data) {
  return data.blocking.length ? data.blocking : data.review_reasons;
}

export function planDetails(data, name, open = false) {
  const details = h("details", { class: "batch-plan" },
    h("summary", {}, "查看轨道与预计输出"));
  details.open = open;
  const fill = () => {
    if (details.open && !details.querySelector(".probe-summary")) {
      details.append(...report(data, name));
    }
  };
  details.addEventListener("toggle", fill);
  fill();
  return details;
}

export function batchPreflight(ws, updateRun, queue) {
  const button = (attr, text, fn) => h("button", { type: "button", class: "btn btn-secondary btn-sm",
    [attr]: "", onClick: fn }, text);
  const guarded = h("input", { type: "checkbox", "data-preflight-queue": "" });
  const hint = h("p", { class: "field-note", role: "status" });
  const inspect = button("data-batch-preflight", "批量预检", begin);
  inspect.prepend(iconEl("search", 15));
  const stop = button("data-inspect-stop", "停止后续", () => { stopping = true; draw(); });
  const resume = button("data-inspect-resume", "继续预检", () => scan());
  const close = button("data-inspect-close", "关闭报告", () => {
    clear();
    hint.textContent = "已关闭报告并恢复全部文件。开始后将按当前选项处理。";
  });
  const retry = button("data-inspect-retry", "重试检查失败项", () => {
    for (const row of rows) if (row.state === "error") row.format = null;
    scan();
  });
  const jump = button("data-inspect-view", "查看报告", () => {
    list.focus({ preventScroll: true });
    panel.scrollIntoView({ block: "start" });
  });
  const controls = h("section", { class: "probe-controls batch-inspect-controls", hidden: true,
    "aria-label": "批量预检与转换" },
    h("div", { class: "bench-actions" }, inspect, jump, stop, resume, close),
    h("label", {}, guarded, "转换前逐项预检，遇到风险暂停确认"), hint);
  const heading = h("strong");
  const progress = h("progress", { "aria-label": "整批预检进度" });
  const summary = h("div", { class: "batch-counts", role: "status" });
  const list = h("ol", { class: "batch-inspect-list", tabindex: "0", "aria-label": "逐项预检结果" });
  const selectSafe = button("data-inspect-safe", "只选无风险项", () => select(false));
  const selectAll = button("data-inspect-all", "全选可转换项", () => select(true));
  const panel = h("section", { class: "batch-inspect", hidden: true,
    "aria-label": "批量预检报告", "data-batch-report": "" },
    heading, progress, summary, h("div", { class: "bench-actions" }, selectSafe, selectAll, retry), list);
  let rows = [], epoch = 0, active = null, stopping = false, phase = "idle";
  const currentFormat = () => ws.values.format;
  const eligible = row => row.state === "ready" || row.state === "review";
  const included = row => eligible(row) && row.selected;

  function select(withRisks) {
    for (const row of rows) row.selected = row.state === "ready" || (withRisks && row.state === "review");
    draw();
  }
  function describe(row) {
    if (row.error) return row.error;
    if (!row.data || (!eligible(row) && row.state !== "blocked")) return "";
    const { output, source } = row.data;
    const size = output.display_width && output.display_height
      ? output.display_width + " × " + output.display_height : "";
    const audio = !output.video_codec && Number.isFinite(output.audio_duration_seconds);
    const duration = audio ? output.audio_duration_seconds : output.duration_seconds;
    const time = Number.isFinite(duration)
      ? (audio ? "有效音频 " : "") + Number(duration.toFixed(3)) + " 秒" : "时长未知";
    return [(source.format || "未知").toUpperCase() + " → " + output.format?.toUpperCase(), size, time].filter(Boolean).join(" · ");
  }
  function line(row, index) {
    const choice = h("input", { type: "checkbox", checked: included(row), disabled: !eligible(row),
      "aria-label": "选择第 " + (index + 1) + " 项 " + row.file.name,
      onChange() { row.selected = choice.checked; updateCounts(); } });
    const el = h("li", { "data-batch-entry": "", dataset: { state: row.state } },
      h("div", { class: "batch-plan-heading" }, choice,
        h("strong", { title: row.file.name }, (index + 1) + ". " + row.file.name),
        h("span", { class: "batch-plan-badge" }, labels[row.state])),
      h("p", { class: "batch-plan-desc" }, describe(row)));
    if (row.data && (eligible(row) || row.state === "blocked")) {
      const notes = reasons(row.data);
      if (notes.length) el.append(h("div", { class: "batch-plan-reasons" }, notes.map(note => h("p", {}, note))));
      const details = planDetails(row.data, row.file.name, row.open);
      details.addEventListener("toggle", () => { if (details.isConnected) row.open = details.open; });
      el.append(details);
    }
    return el;
  }
  function updateCounts() {
    const running = phase === "checking";
    const complete = phase === "ready";
    const selected = rows.filter(included).length;
    const checked = rows.filter(r => r.format === currentFormat()).length;
    heading.textContent = "批量预检 · " + currentFormat().toUpperCase() + " · " + checked + "/" + rows.length +
      (phase === "paused" ? " 已暂停" : " 已检查");
    progress.max = Math.max(rows.length, 1);
    progress.value = checked;
    summary.replaceChildren(...["ready", "review", "blocked", "error"].map(state =>
      h("span", { dataset: { state } }, labels[state] + " " + rows.filter(r => r.state === state).length)));
    hint.textContent = running ? (stopping ? "当前文件检查完成后暂停。" : "只检查，不转换。每项读完即释放原文件副本。")
      : phase === "paused" ? "预检已暂停。继续检查或关闭报告后再开始转换。"
      : complete ? "已选 " + selected + "/" + rows.length + " 项。未选项将跳过，保留原序号。" +
        (guarded.checked ? "开始时逐项重新读取并确认风险。" : "已关闭逐项复核，开始后直接转换所选项。")
      : guarded.checked ? "开始后每次只检查一个文件。无风险时自动转换，有风险时等待你选择。"
      : "批量预检只生成整批报告。也可勾选逐项预检，边检查边转换。";
    inspect.hidden = phase !== "idle";
    close.hidden = jump.hidden = phase === "idle";
    stop.hidden = !running || stopping;
    resume.hidden = phase !== "paused";
    retry.hidden = !complete || !rows.some(r => r.state === "error");
    selectSafe.hidden = selectAll.hidden = !complete || !rows.some(eligible);
    guarded.disabled = running || phase === "paused";
    if (!ws.destroyed) updateRun();
  }
  function draw() {
    panel.hidden = phase === "idle";
    panel.dataset.state = phase;
    const top = list.scrollTop;
    list.replaceChildren(...rows.map(line));
    list.scrollTop = top;
    updateCounts();
  }
  function clear() {
    ++epoch;
    if (active && !active.sent) active.controller.abort();
    active = null;
    for (const row of rows) release(row.data?.summary_id);
    rows = [];
    stopping = false;
    phase = "idle";
    draw();
  }
  function begin() {
    if (phase !== "idle" || ws.files.length < 2 || ws.submitting) return;
    if (queue.busy) return toast("请先处理或清空当前转换队列。", { type: "info" });
    guarded.checked = true;
    rows = ws.files.map(file => ({ file, state: "pending", selected: true }));
    scan();
  }
  async function scan() {
    if (active || !rows.length || ws.destroyed) return;
    const generation = epoch;
    phase = "checking";
    stopping = false;
    while (generation === epoch && !stopping) {
      const format = currentFormat();
      const row = rows.find(entry => entry.format !== format);
      if (!row) break;
      const id = row.data?.summary_id;
      const upload = active = { controller: new AbortController(), sent: false };
      row.state = "checking";
      row.error = "";
      draw();
      let data;
      try {
        if (id) {
          data = await withDeadline(30_000,
            signal => api.postJSON(probeURL, { summary_id: id, format }, { signal }), upload.controller);
        } else {
          const form = new FormData();
          form.append("file", row.file);
          form.append("summary_only", "1");
          form.append("format", format);
          data = await withDeadline(90_000, (signal, touch) => api.uploadXHR(probeURL, form, {
            signal, onProgress: touch, onUploaded: () => { upload.sent = true; touch(); },
          }), upload.controller, late => release(late?.summary_id || late?.probe_id));
        }
        if (generation !== epoch) {
          // A reordered row may still use the same summary. Only drop new
          // snapshots created by a now-abandoned upload.
          if (!id) release(data?.summary_id || data?.probe_id);
          return;
        }
        row.state = assess(data, format, { summary: true, id });
        row.data = data;
      } catch (error) {
        if (generation !== epoch) return;
        if (!id) release(data?.summary_id || data?.probe_id);
        if (error.status === 410) row.data = null;
        if (error.code === "request_timeout") stopping = true;
        row.state = "error";
        row.error = error.message || "读取失败，请重试。";
      }
      row.format = format;
      if (format !== currentFormat()) row.state = "pending";
      active = null;
    }
    if (generation !== epoch) return;
    phase = rows.every(r => r.format === currentFormat()) ? "ready" : "paused";
    draw();
  }
  function refresh() {
    controls.hidden = ws.files.length < 2;
    if (controls.hidden) {
      guarded.checked = false;
      if (rows.length) clear();
      return;
    }
    if (!rows.length || (rows.length === ws.files.length && rows.every((r, i) => r.file === ws.files[i]))) {
      updateCounts();
      return;
    }
    // Reordering or removing files must not undo the user's exclusions.
    // File identity, not its display name, determines which report to reuse.
    ++epoch;
    if (active && !active.sent) active.controller.abort();
    active = null;
    const previous = rows.slice();
    rows = ws.files.map(file => {
      const idx = previous.findIndex(row => row.file === file);
      if (idx < 0) return { file, state: "pending", selected: true };
      const [row] = previous.splice(idx, 1);
      if (row.state === "checking") row.state = "pending";
      return row;
    });
    for (const row of previous) release(row.data?.summary_id);
    stopping = false;
    phase = rows.every(row => row.format === currentFormat()) ? "ready" : "paused";
    draw();
  }
  guarded.addEventListener("change", updateCounts);
  ws.controls.get("format").el.addEventListener("change", () => {
    if (!rows.length) return;
    for (const row of rows) {
      if (row.state === "error" && !row.data) {
        row.format = currentFormat();
        continue;
      }
      if (row.state !== "checking") row.state = "pending";
      row.format = null;
    }
    if (phase === "paused" || active) draw();
    else scan();
  });
  window.addEventListener("pagehide", clear);
  ws.stopFns.push(() => { window.removeEventListener("pagehide", clear); clear(); });
  return {
    controls, panel, refresh,
    get selectionLabel() {
      return phase === "ready" ? "已选 " + rows.filter(included).length + "/" + rows.length + " 项" : "";
    },
    get issue() {
      if (phase === "checking" || phase === "paused") return "请先完成预检或关闭报告。";
      if (phase === "ready" && !rows.some(included)) return "没有可转换的已选文件，请调整格式或勾选文件。";
      return "";
    },
    selection() {
      return { guarded: guarded.checked, included: rows.length ? rows.map(included) : null };
    },
  };
}
