/** Live task summaries. The server owns lifecycle; input Files live only in this tab. */
import * as api from "./api.js";
import { getTool } from "./registry.js";
import { h, iconEl, fmtSeconds, toast } from "./ui.js";

const sources = new Map();
const phases = { aligning: "字幕对齐", queued: "排队中", preparing: "准备中", loading_model: "加载模型", transcribing: "识别中",
  cpu_fallback: "回退到 CPU", converting: "转换中", cancelling: "正在取消", publishing: "保存中",
  done: "已完成", cancelled: "已取消", error: "失败", deleted: "结果已删除", partial: "部分结果已删除" };
const terminal = task => ["done", "cancelled", "error"].includes(task.status);
const button = (label, handler) => h("button", { type: "button", class: "btn btn-secondary btn-sm", onClick: handler }, label);
let refresh = () => {};

export function trackTask(id, form) {
  sources.set(id, [...form].filter(([, value]) => value instanceof File));
  while (sources.size > 20) sources.delete(sources.keys().next().value);
  refresh();
}

export function taskURL(tool, id) {
  const prefix = tool === "transcribe" ? "/api/transcribe" :
    tool === "convert" ? api.CONVERSION_JOBS : "/api/media/jobs";
  return prefix + "/" + encodeURIComponent(id);
}

export function cancelTask(tool, id) {
  return api.requestJSON(taskURL(tool, id), { method: "DELETE" });
}

function retryPanel(task, jump) {
  const tool = getTool(task.tool);
  const form = h("form", { class: "task-retry" });
  const original = new Map(task.result_state === "deleted" ? [] : sources.get(task.task_id));
  const fields = [["file", "源文件", tool.accept]];
  const stored = task.params.srt_name;
  if (task.tool === "burn-subtitles") {
    fields.push(["srt", "字幕", tool.fields.find(field => field.name === "srt").accept]);
  }
  const inputs = fields.map(([name, label, accept]) => {
    const file = original.get(name);
    const input = h("input", { type: "file", name, accept, required: !file, "aria-label": label });
    const title = h("span", {}, label + (file ? " · 复用 " + file.name + "，也可更换" : " · 请重新选择"));
    form.append(h("label", {}, title, input));
    if (name === "srt" && stored) {
      form.setSubtitleAvailable = available => {
        input.required = !available;
        title.textContent = available ? "字幕 · 复用 " + stored + "，也可更换" : "原字幕已删除，请重新选择字幕";
      };
      form.setSubtitleAvailable(task.subtitle_available !== false);
    }
    return input;
  });
  const run = h("button", { type: "submit", class: "btn btn-primary btn-sm" }, "确认重试");
  const note = h("span", { role: "status" });
  form.append(run, button("返回", () => form.remove()), note);
  form.onsubmit = async event => {
    event.preventDefault();
    if (run.disabled) return;
    const data = new FormData();
    for (const input of inputs) {
      const file = input.files[0] || original.get(input.name);
      if (file) data.append(input.name, file);
    }
    for (const [key, value] of Object.entries(task.params)) {
      if (data.has("srt") && (key === "srt_name" || key === "srt_category")) continue;
      data.append(key, value);
    }
    data.append("tool", tool.id);
    data.append("tool_name", tool.name);
    run.disabled = true;
    form.querySelector('button[type="button"]').disabled = true;
    note.textContent = "正在提交…";
    try {
      const url = tool.endpoint + (task.tool === "transcribe" ? "" : "/jobs");
      const result = await api.uploadXHR(url, data);
      trackTask(result.task_id, data);
      form.remove();
      jump(task.tool, result.task_id);
    } catch (error) {
      if (error.code === "file_not_found" && stored) form.setSubtitleAvailable?.(false);
      note.textContent = error.message;
      run.disabled = false;
      form.querySelector('button[type="button"]').disabled = false;
    }
  };
  return form;
}

export function initTasks(openWorkspace) {
  const trigger = document.getElementById("tasksBtn");
  const badge = trigger.querySelector("strong");
  const list = h("div", { class: "task-list" });
  const message = h("p", { class: "task-note", role: "status" });
  const dialog = h("dialog", { class: "bench-dialog task-center", "aria-label": "任务中心" },
    h("header", {}, h("h2", {}, "任务中心"), h("button", { class: "icon-btn", "aria-label": "关闭任务中心",
      onClick: () => dialog.close() }, iconEl("x", 18))), message, list);
  document.body.append(dialog);
  const jump = (tool, id) => {
    dialog.close();
    openWorkspace(tool, id);
  };
  function makeRow(task) {
    const title = h("strong", {}, task.filename);
    const status = h("span", { class: "task-state" });
    const detail = h("span", { class: "task-detail" });
    const bar = h("progress", { max: "1", "aria-label": task.filename });
    const open = button("查看", () => jump(task.tool, task.task_id));
    const stop = button("取消任务", async () => {
      stop.disabled = true;
      try { await cancelTask(task.tool, task.task_id); }
      catch (error) { message.textContent = error.message; }
      refresh();
    });
    const retry = button("重试", () => {
      if (!row.querySelector("form")) row.append(retryPanel(task, jump));
      row.querySelector("input")?.focus();
    });
    const row = h("article", { class: "task-item", dataset: { task: task.task_id } },
      h("div", { class: "task-caption" }, getTool(task.tool).name, status), title, bar, detail,
      h("div", { class: "bench-actions" }, open, retry, stop));
    row.update = t => {
      task = t;
      const done = terminal(t);
      const deleted = t.result_state === "deleted";
      const partial = t.result_state === "partial";
      const phase = deleted || partial ? t.result_state : t.status === "processing" ? t.stage : t.status;
      row.dataset.phase = phase;
      const measured = t.progress != null && (t.tool !== "transcribe" || t.processed_seconds > 0);
      status.textContent = (phases[phase] || "处理中") +
        (!done && measured ? " · " + Math.floor(t.progress * 100) + "%" : "");
      bar.hidden = done;
      if (measured) bar.value = t.progress;
      else bar.removeAttribute("value");
      detail.textContent = (t.error ? t.error + " · " : "") + "已用 " + fmtSeconds(t.elapsed_seconds);
      stop.hidden = done;
      stop.disabled = t.status !== "processing";
      stop.textContent = phase === "publishing" ? "保存中，保留结果" : "取消任务";
      retry.hidden = !deleted && !["cancelled", "error"].includes(t.status);
      retry.textContent = deleted ? "重选源文件" : "重试";
      open.hidden = !retry.hidden;
      open.textContent = partial ? "查看剩余结果" : done ? "查看结果" : "查看进度";
      const form = row.querySelector("form");
      if (form && retry.hidden) form.remove();
      else form?.setSubtitleAvailable?.(t.subtitle_available !== false);
    };
    return row;
  }
  let timer, pending = false;
  refresh = async () => {
    if (pending) return;
    pending = true;
    clearTimeout(timer);
    try {
      const { items } = await api.getJSON("/api/tasks", { cache: "no-store" });
      const running = items.filter(t => !terminal(t)).length;
      for (const [id] of sources) {
        const state = items.find(task => task.task_id === id);
        if (state?.status === "done") sources.delete(id);
      }
      badge.textContent = String(running);
      badge.hidden = !running;
      trigger.title = "任务中心 · " + running + " 项进行中";
      if (dialog.open) {
        message.textContent = items.length ? "本次运行 · " + running + " 项进行中，已结束任务最多保留 1 小时。"
          : "暂无任务。转写、转码、GIF 和字幕烧录任务会显示在这里。";
        const previous = new Map([...list.children].map(row => [row.dataset.task, row]));
        items.forEach((task, index) => {
          const row = previous.get(task.task_id) || makeRow(task);
          previous.delete(task.task_id);
          row.update(task);
          if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
        });
        for (const row of previous.values()) row.remove();
      }
    } catch (error) {
      if (dialog.open) message.textContent = error.message + " 正在重新连接…";
    } finally {
      pending = false;
      timer = setTimeout(refresh, dialog.open ? 900 : badge.hidden ? 8000 : 2200);
    }
  };
  trigger.onclick = () => { dialog.showModal(); refresh(); };
  dialog.onclose = () => list.replaceChildren();
  window.addEventListener(api.OUTPUT_FILES_DELETED, refresh);
  window.addEventListener("hashchange", () => dialog.close());
  refresh();
}
