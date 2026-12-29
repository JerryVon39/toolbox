/** One sequential batch per tool and tab. Never persist source files or resume an uncertain POST. */
import * as api from "./api.js";
import { h, toast, copyWithToast, downloadText } from "./ui.js";
import { editButton } from "./subtitle-editor.js";
import { subtitleBurnButton } from "./subtitle-handoff.js";
import { getTool } from "./registry.js";
import { trackTask, taskURL } from "./tasks.js";
import { invalidateHistory, warningDetails } from "./history.js";
import { assess, planDetails, probeURL, reasons } from "./batch-preflight.js";
import { release, withDeadline } from "./media-preflight.js";

const queues = new Map();
const titles = { convert: "批量转换", transcribe: "批量转写", checksum: "批量校验" };

export function batchFor(tool) {
  return queues.get(tool);
}

// A broken response (including WebView2 losing the pipe after submission)
// gives no evidence that the backend rejected the job. Never retry it blindly.
async function submitJob(send, uploadSignal) {
  try {
    const response = await send();
    if (typeof response?.task_id === "string" && response.task_id.trim()) return response;
  } catch (error) {
    if ((error.name === "AbortError" && uploadSignal?.aborted) || (error.status >= 400 && error.status < 500) ||
        ["too_many_tasks", "engine_missing"].includes(error.code)) throw error;
    throw new api.ApiError("提交状态未知", { code: "network", cause: error });
  }
  throw new api.ApiError("提交状态未知", { code: "network" });
}

function createQueue(tool) {
  const speech = tool === "transcribe";
  const checks = tool === "checksum";
  const title = titles[tool];
  const key = tool === "convert" ? "toolbox.conversion-batch" : "toolbox.batch." + tool;
  const statusOf = id => withDeadline(15_000, signal => api.getJSON(taskURL(tool, id), { cache: "no-store", signal }));
  const cancel = id => withDeadline(15_000, signal => api.requestJSON(taskURL(tool, id), { method: "DELETE", signal }));
  const labels = { pending: "待处理", uploading: "上传中", running: "处理中", cancelled: "已取消",
    checking: "正在预检", review: "等待确认", blocked: "无法转换", expired: "预检已过期", skipped: "已跳过",
    releasing: "正在释放预检文件",
    disconnected: "查询中断，可继续查询原任务",
    error: "失败", missing: "请重新选择文件", done: "已完成", unknown: "提交状态未知，请检查任务中心" };
  let items = [], params = {}, paused = false, active = false, guarded = false;
  const waiting = ["review", "blocked", "expired"];
  const inProgress = [...waiting, "checking", "releasing", "running", "uploading"];
  const busy = () => active || items.some(i => ["pending", "missing", "error", "unknown", "disconnected"].includes(i.state));
  const panel = h("section", { class: "batch-panel", hidden: true, "aria-label": title });
  const action = (label, onClick) => h("button", { type: "button", class: "btn btn-secondary btn-sm", onClick }, label);
  function save() {
    try {
      if (!items.length) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, JSON.stringify({ params, guarded, items: items.map(
        ({ name, id, state, afterRelease, leaving, error, size, digests, names, downloadNames, warnings }) =>
          ({ name, id, state: leaving ? "checking" : afterRelease || state, error, size, digests, names, downloadNames, warnings })) }));
    } catch { /* Session storage may be disabled. */ }
  }
  function downloadManifest() {
    const rows = items.map((item, i) => ({
      index: i + 1, filename: item.name, bytes: item.size,
      status: item.digests ? "success" : item.state === "error" ? "failed" :
        item.state === "cancelled" ? "skipped" : "incomplete",
      md5: item.digests?.md5 || null, sha256: item.digests?.sha256 || null,
      reason: item.digests ? null : item.error || labels[item.state],
    }));
    downloadText(JSON.stringify(rows, null, 2), "checksums.json", "application/json");
  }

  async function archive(event) {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await api.postJSON("/api/transcribe/archive", {
        items: items.map(i => ({ name: i.name, files: i.names || [] })),
      });
      invalidateHistory();
      const file = result.files[0];
      const link = h("a", { href: file.url, download: file.name }, "下载 ZIP");
      button.replaceWith(link);
      if (result.warnings?.length) {
        panel.append(h("ul", { class: "result-warnings" }, result.warnings.map(n => h("li", {}, n))));
      }
      link.click();
    } catch (error) {
      toast(error.message, { type: "error" });
      button.disabled = false;
    }
  }

  function reviewBox(item) {
    const data = item.plan;
    const respond = (choice, label, attr, primary = false) => {
      const decide = item.decide;
      return h("button", { type: "button", [attr]: "", class: "btn btn-sm " + (primary ? "btn-primary" : "btn-secondary"),
        onClick: () => decide?.(choice) }, label);
    };
    return h("section", { class: "batch-review", dataset: { decision: item.state }, "aria-label": "转换确认" },
      h("strong", { role: "status" }, labels[item.state] + " · " + (items.indexOf(item) + 1) + ". " + item.name),
      item.state === "expired" ? h("p", {}, "临时副本已失效。重新读取本项后才能继续。") :
        h("div", { class: "batch-plan-reasons" }, reasons(data).map(t => h("p", {}, t))),
      h("div", { class: "bench-actions" },
        item.state === "review" && respond("confirm", "确认转换", "data-review-confirm", true),
        item.state === "expired" && respond("retry", "重新预检", "data-review-retry", true),
        respond("skip", "跳过此项", "data-review-skip")),
      data && item.state !== "expired" && planDetails(data, item.name));
  }

  function show() {
    save();
    panel.hidden = !items.length;
    if (!items.length) return panel.replaceChildren();
    const current = items.find(i => inProgress.includes(i.state));
    const controls = h("div", { class: "bench-actions" });
    if (current) {
      if (!paused) controls.append(action("停止后续", () => { paused = true; show(); }));
      if (current.state !== "releasing" && !current.cancelling && !current.saving && !(checks && current.sent)) controls.append(action("取消当前", async () => {
        current.cancelling = true;
        show();
        try {
          if (current.decide) current.decide("cancel");
          else if (current.id) await cancel(current.id);
          else if (!current.sent) current.upload?.abort();
        } catch (error) {
          current.cancelling = false;
          toast(error.message, { type: "error" });
          show();
        }
      }));
    } else {
      if (items.some(i => i.state === "disconnected")) {
        controls.append(action("继续查询", () => run("disconnected")));
      } else {
        if (items.some(i => i.state === "pending")) controls.append(action("继续队列", () => run("pending")));
        if (items.some(i => i.state === "error" && i.file)) controls.append(action("重试失败项", () => run("error")));
      }
      if (checks) {
        controls.append(action("导出校验清单", downloadManifest));
        for (const alg of ["md5", "sha256"]) {
          const done = items.filter(i => i.digests);
          if (done.length) controls.append(action("复制 " + alg.toUpperCase(), () =>
            copyWithToast(done.map(i => i.digests[alg] + "  " + i.name).join("\n"))));
        }
      }
      if (speech && items.some(i => i.outputs?.length)) controls.append(action("打包成功项", archive));
      controls.append(action("清空队列", () => { items = []; show(); }));
    }
    const summary = checks ? "" : speech ? [params.model, params.device, params.language,
      params.model === "qwen-asr" && params.qwen_output === "subtitles" ? "按停顿 · 含字幕" : params.segmentation === "pauses" ? "按停顿" : "整段"].filter(Boolean).join(" / ") :
      (params.format || "").toUpperCase();
    const warned = items.filter(item => item.warnings?.length).length;
    const skipped = items.filter(item => item.state === "skipped").length;
    const deciding = current && waiting.includes(current.state);
    panel.replaceChildren(h("strong", {}, title + (summary ? " · " + summary : "") + " · " +
      items.filter(i => i.state === "done").length + "/" + items.length + " 已完成" +
      (guarded ? " · 逐项预检" : "") + (skipped ? " · 跳过 " + skipped + " 项" : "") +
      (warned ? " · " + warned + " 项有提示" : "") + (paused ? " · 已暂停" : "")), controls,
      ...(deciding ? [reviewBox(current)] : []),
      h("ol", {}, items.map((item, index) => {
        const label = item.cancelling && inProgress.includes(item.state) ? "正在取消" : labels[item.state];
        const line = h("li", { dataset: { state: item.state } }, h("span", {}, (index + 1) + ". " + item.name),
          item.status = h("span", { class: "batch-state" }, item.error || label));
        if (checks) {
          line.append(h("small", {}, item.size + " B"));
          for (const [key, digest] of Object.entries(item.digests || {})) {
            line.append(h("button", { type: "button", class: "batch-digest", title: "复制 " + key,
              onClick: () => copyWithToast(digest) }, key.toUpperCase() + "  " + digest));
          }
        }
        for (const file of item.outputs || []) {
          const ext = file.name.split(".").pop();
          const name = file.download_name || file.name;
          line.append(h("a", { href: file.url, download: name, title: name }, speech ? ext.toUpperCase() : "下载"));
          if (speech && ext === "srt") line.append(editButton(file), subtitleBurnButton("transcribe", file));
        }
        const details = warningDetails(item.warnings);
        if (details) {
          details.open = Boolean(item.showWarnings);
          details.ontoggle = () => { item.showWarnings = details.open; };
          line.append(details);
        }
        if (!current && (["missing", "cancelled", "skipped", "error"].includes(item.state) || item.outputs?.length === 0)) {
          const input = h("input", { type: "file", hidden: true, accept: getTool(tool).accept, onChange: () => {
            const file = input.files[0];
            if (!file) return;
            if (file.size > api.MAX_UPLOAD_BYTES) return toast("单个文件不能超过 500 MiB。", { type: "error" });
            item.size = file.size;
            item.file = file;
            item.name = file.name;
            item.state = "pending";
            item.leaving = false;
            item.error = "";
            item.id = null;
            item.names = item.downloadNames = item.outputs = item.warnings = item.digests = undefined;
            show();
          } });
          line.append(input, action("重选", () => input.click()));
        }
        return line;
      })));
    if (current) {
      const list = panel.lastElementChild;
      const row = list.children[items.indexOf(current)];
      if (row && list.scrollHeight > list.clientHeight) {
        list.scrollTop = row.offsetTop - list.firstElementChild.offsetTop;
      }
    }
  }

  function decide(item, state, data = null) {
    item.state = state;
    item.plan = data;
    return new Promise(resolve => {
      let timer;
      const answer = choice => {
        if (item.decide !== answer) return;
        item.decide = null;
        clearTimeout(timer);
        item.plan = null;
        item.state = "checking";
        resolve(choice);
      };
      item.decide = answer;
      if (state === "review") timer = setTimeout(() => answer("expired"), data.expires_in * 1000);
      show();
      if (!panel.isConnected) toast("批量转换等待确认，请返回格式转换查看。", { type: "info" });
    });
  }

  async function releaseCurrent(item, id) {
    const state = item.state;
    item.afterRelease = ["cancelled", "skipped"].includes(state) ? state : "checking";
    item.state = "releasing";
    show();
    try {
      const reply = await withDeadline(5_000, signal => release(id, signal));
      if (!reply?.ok) throw new Error();
    } catch {
      toast("暂时无法确认预检文件已释放，服务会在过期后清理。", { type: "info" });
    } finally {
      item.state = state;
      delete item.afterRelease;
    }
  }

  // Only this function holds a conversion lease. Summary IDs never authorize
  // conversion. Don't advance to another file until this decision is resolved.
  async function checkedSubmission(item, original) {
    let expired = false;
    while (true) {
      let id;
      try {
        if (expired) {
          const choice = await decide(item, "expired");
          if (choice !== "retry") {
            item.state = choice === "cancel" ? "cancelled" : "skipped";
            return null;
          }
          expired = false;
        }
        item.state = "checking";
        item.sent = false;
        item.upload = new AbortController();
        show();
        const data = await withDeadline(90_000, (signal, touch) => api.uploadXHR(probeURL, original, {
          signal,
          onProgress: fraction => {
            touch();
            if (!item.cancelling) item.status.textContent = "预检 · " + Math.floor(fraction * 100) + "%";
          },
          onUploaded: () => { item.sent = true; touch(); },
        }), item.upload, late => release(late?.probe_id));
        item.upload = null;
        id = data?.probe_id || data?.summary_id;
        if (item.cancelling) { item.state = "cancelled"; return null; }
        const state = assess(data, params.format);
        if (state !== "ready") {
          if (state === "blocked") {
            await releaseCurrent(item, id);
            id = null;
            if (item.cancelling) { item.state = "cancelled"; return null; }
          }
          const choice = await decide(item, state, data);
          if (choice === "expired") { expired = true; continue; }
          if (choice !== "confirm" || state !== "review") {
            item.state = choice === "cancel" ? "cancelled" : "skipped";
            if (item.state === "skipped") item.warnings = reasons(data);
            return null;
          }
        }
        item.state = "uploading";
        item.sent = true;
        show();
        item.status.textContent = "正在提交…";
        try {
          const response = await submitJob(() => withDeadline(30_000, signal => api.postJSON(api.CONVERSION_JOBS, {
            ...params, batch_index: original.get("batch_index"), probe_id: id,
          }, { signal })));
          id = null;
          return response;
        } catch (error) {
          if (error.code === "preflight_expired") {
            if (item.cancelling) { item.state = "cancelled"; return null; }
            expired = true;
            continue;
          }
          // A lost acknowledgement may already have created a real job.
          if (error.code === "network") id = null;
          throw error;
        }
      } finally {
        if (id) await releaseCurrent(item, id);
      }
    }
  }

  async function processItem(item) {
    if (!item.id) {
      const form = new FormData();
      form.append("file", item.file);
      if (!checks) form.append("batch_index", String(items.indexOf(item) + 1));
      for (const [name, value] of Object.entries(params)) form.append(name, value);
      let response;
      if (guarded) {
        response = await checkedSubmission(item, form);
        if (!response) return;
      } else {
        item.upload = new AbortController();
        item.state = "uploading";
        show();
        const endpoint = tool === "convert" ? api.CONVERSION_JOBS : getTool(tool).endpoint;
        const send = () => withDeadline(90_000, (signal, touch) => api.uploadXHR(endpoint, form, {
          signal, onProgress: touch,
          onUploaded: () => { touch(); item.sent = true; if (checks) { show(); item.status.textContent = "校验中"; } },
        }), item.upload);
        response = await (checks ? send() : submitJob(send, item.upload.signal));
        item.upload = null;
      }
      if (checks) {
        if (!/^[a-f0-9]{32}$/.test(response.digests?.md5) || !/^[a-f0-9]{64}$/.test(response.digests?.sha256)
            || response.size_bytes !== item.size) throw new Error("摘要缺失或字节数不符");
        item.digests = response.digests;
        item.file = null;
        item.state = "done";
        return;
      }
      item.id = response.task_id;
      trackTask(item.id, form);
    }
    // If cancellation raced the POST, persist the acknowledged ID before
    // awaiting DELETE so a refresh continues polling instead of resubmitting.
    item.state = "running";
    show();
    if (item.cancelling) await cancel(item.id).catch(error => {
      item.cancelling = false;
      toast(error.message || "取消失败，请重试。", { type: "error" });
      show();
    });
    let failures = 0;
    while (true) {
      let task;
      try {
        task = await statusOf(item.id);
        if (!["processing", "cancelling", "publishing", "done", "cancelled", "error"].includes(task?.status) ||
            (task.status === "done" && !Array.isArray(task.result?.files))) throw new Error("任务状态不完整");
        failures = 0;
      } catch (error) {
        if (error.status === 404 || error.code === "transcribe_failed" || error.status === 400) throw error;
        if (++failures >= 3) {
          item.state = "disconnected";
          paused = true;
          return;
        }
        item.status.textContent = "正在重新连接…";
        await api.sleep(2000);
        continue;
      }
      if (task.status === "done") {
        item.outputs = task.result.files;
        item.warnings = task.result.warnings;
        item.names = item.outputs.map(file => file.name);
        item.downloadNames = item.outputs.map(file => file.download_name);
        item.file = null;
        item.state = "done";
        invalidateHistory();
        return;
      }
      if (task.status === "cancelled") {
        item.state = "cancelled";
        return;
      }
      if (task.status === "error") throw new Error(task.error);
      if (task.status === "publishing" && !item.saving) { item.saving = true; show(); }
      const stage = { aligning: "字幕对齐", queued: "等待推理", loading_model: "加载模型", transcribing: "识别中", cpu_fallback: "回退 CPU" };
      item.status.textContent = item.saving ? "保存中" : item.cancelling || task.status === "cancelling" ? "正在取消" :
        speech && !task.measured ? stage[task.stage] || "准备中" :
        task.progress == null ? "转换中" : Math.floor(task.progress * 100) + "%";
      await api.sleep(450);
    }
  }

  async function run(state) {
    if (active) return;
    active = true;
    paused = false;
    const pollOnly = state === "running" || state === "disconnected";
    const selected = items.filter(item => item.state === state && (pollOnly ? item.id : item.file));
    try {
      for (const item of selected) {
        if (paused) break;
        if (!pollOnly) item.id = null;
        Object.assign(item, { cancelling: false, saving: false, sent: false });
        item.error = "";
        try {
          await processItem(item);
        } catch (error) {
          const checking = item.state === "checking";
          item.state = error.name === "AbortError" || (checking && item.cancelling) ? "cancelled" :
            !checks && !checking && error.code === "network" ? "unknown" : "error";
          item.error = item.state === "error" ? error.message : "";
          if (item.state === "unknown" || error.code === "request_timeout") paused = true;
        } finally {
          item.upload = null;
          if (["cancelled", "skipped", "unknown"].includes(item.state)) item.file = null;
        }
      }
    } finally {
      active = false;
      show();
      toast(paused ? "后续处理已暂停" : "本轮" + title + "结束，请查看各项结果。", { type: "info" });
    }
  }

  function start(files, target, inspection) {
    if (busy()) {
      toast("已有批次，请先完成或清空当前队列。", { type: "info" });
      return false;
    }
    params = { ...target };
    guarded = tool === "convert" && Boolean(inspection?.guarded);
    items = files.map((file, i) => {
      const skip = inspection?.included?.[i] === false;
      return { file: skip ? null : file, name: file.name, size: file.size, state: skip ? "skipped" : "pending" };
    });
    run("pending");
    return true;
  }
  if (tool === "convert") window.addEventListener("pagehide", () => {
    if (!guarded || !active) return;
    paused = true;
    const current = items.find(item => item.decide || item.state === "checking");
    if (!current) return;
    current.leaving = true;
    current.cancelling = true;
    if (current.decide) current.decide("cancel");
    else if (!current.sent) current.upload?.abort();
  });

  function updateOutputs(item, files) {
    item.outputs = files;
    item.error = !files.length ? "结果已删除" : files.length < item.names?.length ? "部分结果已删除" : "";
  }

  window.addEventListener(api.OUTPUT_FILES_DELETED, ({ detail }) => {
    for (const item of items) {
      if (item.outputs?.some(o => detail.some(f => f.name === o.name && f.category === o.category))) {
        updateOutputs(item, item.outputs.filter(o => !detail.some(f => f.name === o.name && f.category === o.category)));
        show();
      }
    }
  });

  async function restoreOutputs(item) {
    try {
      const task = await statusOf(item.id);
      item.warnings = task.result.warnings ?? item.warnings;
      updateOutputs(item, task.result.files);
    } catch (error) {
      if (error.code === "file_not_found") {
        updateOutputs(item, []);
      } else if (error.code === "task_not_found" && item.names?.length) {
        // Tasks and history can expire independently of their files. Never
        // resubmit a source or trust a URL restored from session storage.
        const category = speech ? "transcriptions" : "conversions";
        const files = [];
        for (const [i, name] of item.names.entries()) {
          const url = "/api/files/" + category + "/" + encodeURIComponent(name);
          const response = await fetch(url, { method: "HEAD", cache: "no-store" });
          if (response.status === 404) continue;
          if (!response.ok) throw error;
          files.push({ category, name, download_name: item.downloadNames?.[i], inline_url: url, url: url + "?download=1" });
        }
        updateOutputs(item, files);
      } else throw error;
    }
  }

  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (saved && Array.isArray(saved.items) && saved.items.length <= 20) {
      params = saved.params || { format: saved.format };
      guarded = tool === "convert" && saved.guarded === true;
      items = saved.items.map(({ name, id, state, error, size, digests, names, downloadNames, warnings }) => {
        if (checks && ["uploading", "running", "unknown"].includes(state)) {
          // The checksum endpoint is synchronous. An interrupted response has
          // no task ID to poll and no digest until the user selects a file.
          state = "missing";
          error = "校验未完成，请重新选择文件";
        } else if (guarded && (state === "checking" || waiting.includes(state))) {
          state = "missing";
          error = "尚未提交，请重选文件后重新预检";
        } else if (state === "pending") state = "missing";
        else if (state === "uploading") state = id ? "running" : "unknown";
        else if ((state === "running" || state === "disconnected") && !id) state = "unknown";
        return { name, id, error, size, digests, names, downloadNames, warnings, state };
      });
    }
  } catch { /* No usable session. */ }
  if (items.length) {
    for (const item of items.filter(i => i.state === "done" && i.id)) {
      restoreOutputs(item).catch(() => { item.error = "暂时无法检查结果，请稍后刷新"; }).finally(show);
    }
    if (items.some(i => i.state === "running")) run("running");
    else show();
  }
  return { panel, start, get busy() { return busy(); } };
}

for (const id of Object.keys(titles)) queues.set(id, createQueue(id));
