/** One private upload per explicit inspection. Only the server plans the streams. */
import { h, iconEl } from "./ui.js";
import { ApiError, uploadXHR, postJSON } from "./api.js";

const endpoint = "/api/ffmpeg/preflight";
const actions = { copy: "保留", transcode: "转码", omit: "省略", unknown: "待确认", block: "不支持" };
const kinds = { video: "视频", cover: "封面", audio: "音轨", subtitle: "字幕", attachment: "附件",
  data: "数据", unknown: "其他" };
const trims = { none: "完整文件", exact: "精确裁剪", keyframe: "关键帧裁剪" };
const number = value => Number.isFinite(value) ? Number(value.toFixed(3)).toString() : "未知";
const seconds = value => Number.isFinite(value) ? number(value) + " 秒" : "时长未知";
const size = media => media.display_width && media.display_height
  ? media.display_width + " × " + media.display_height : null;

/** An incomplete response must never authorize automatic conversion. */
export function validatePlan(data, format, { summary = false, id = null } = {}) {
  const key = summary ? data?.summary_id : data?.probe_id;
  const messages = list => Array.isArray(list) && list.every(t => typeof t === "string" && t.trim());
  const stream = row => row && Object.hasOwn(kinds, row.type) && Object.hasOwn(actions, row.action) &&
    Number.isInteger(row.index) && Number.isInteger(row.number) && row.number > 0 &&
    typeof row.reason === "string";
  const expectedKey = summary ? /^summary_[0-9a-f]{32}$/ : /^[0-9a-f]{32}$/;
  if (typeof key !== "string" || !expectedKey.test(key) || (id != null && id !== key) ||
      (summary ? data.probe_id : data.summary_id) || !Number.isFinite(data.expires_in) || data.expires_in <= 0 ||
      typeof data.source?.format !== "string" || data.output?.format !== format ||
      !Object.hasOwn(trims, data.output?.trim) ||
      !Array.isArray(data.streams) || !data.streams.length || !data.streams.every(stream) ||
      !Array.isArray(data.audio) || !data.audio.every(t => t?.type === "audio" && stream(t)) ||
      data.audio.length !== data.streams.filter(t => t.type === "audio").length ||
      !messages(data.blocking) || !messages(data.warnings) || !messages(data.review_reasons) ||
      data.warnings.some(note => !data.review_reasons.includes(note))) {
    throw new Error("预检结果不完整或与当前设置不符，请重新检查。");
  }
  return data;
}

/** Restart the idle deadline on upload progress. A late response can still own a lease. */
export async function withDeadline(ms, action, controller = new AbortController(), onLate = null) {
  let timer, touch, expired = false, finished = false;
  const deadline = new Promise((_, reject) => {
    touch = () => {
      if (finished || expired) return;
      clearTimeout(timer);
      timer = setTimeout(() => {
        expired = true;
        reject(new ApiError("请求等待超时，请检查本地服务后重试。", { code: "request_timeout" }));
        controller.abort();
      }, ms);
    };
    touch();
  });
  try {
    const request = action(controller.signal, touch).then(data => {
      if (expired) onLate?.(data);
      return data;
    });
    return await Promise.race([request, deadline]);
  } finally {
    finished = true;
    clearTimeout(timer);
  }
}

function streamRow(stream) {
  const codec = [stream.codec, stream.output_codec && stream.output_codec !== stream.codec && stream.output_codec]
    .filter(Boolean).join(" → ");
  const details = [stream.language, codec, stream.channels && stream.channels + " 声道",
    stream.default && "默认", stream.forced && "强制显示",
    ["video", "audio"].includes(stream.type) && Number.isFinite(stream.offset_seconds) && Math.abs(stream.offset_seconds) >= 0.001 &&
      "起点 " + (stream.offset_seconds > 0 ? "+" : "") + seconds(stream.offset_seconds)].filter(Boolean);
  const title = [stream.filename, stream.title].filter(Boolean).join(" · ");
  const simple = ["保留这条音轨。", "按显示方向重新编码。", "保留原字幕编码。", "保留原附件。"].includes(stream.reason);
  return h("li", { class: "probe-stream", dataset: { action: stream.action, stream: stream.type } },
    h("div", { class: "probe-stream-head" },
      h("strong", {}, (kinds[stream.type] || "其他") + " " + stream.number),
      h("span", { class: "probe-title", title: title || codec }, title || details.join(" · ")),
      h("span", { class: "probe-action" }, actions[stream.action] || "待确认")),
    title && details.length > 0 && h("span", { class: "probe-details" }, details.join(" · ")),
    stream.reason && !simple && h("p", {}, stream.reason));
}

export function report(data, name) {
  const { source, output, streams, warnings, blocking } = data;
  const hasVideo = streams.some(s => s.type === "video");
  const describe = (media, input) => {
    const description = [String(media.format || "未知格式").toUpperCase()];
    if (size(media)) description.push(size(media));
    else if (input ? hasVideo : media.video_codec) description.push("尺寸待确认");
    if (media.rotation) description.push("旋转 " + media.rotation + "°");
    if (input) description.push(seconds(media.duration_seconds));
    else description.push([media.video_codec, media.audio_codec].filter(Boolean).join(" / "));
    return description.filter(Boolean).join(" · ");
  };
  const time = output.trim === "none" ? seconds(output.duration_seconds)
    : number(output.start_seconds) + " – " + number(output.end_seconds) + " 秒 · " + seconds(output.duration_seconds);
  const notes = (items, cls) => items.length > 0 && h("ul", { class: "probe-notes " + cls },
    items.map(t => h("li", {}, t)));
  const range = h("div", { class: "probe-range", "aria-hidden": "true" });
  if (source.duration_seconds > 0 && Number.isFinite(output.end_seconds)) {
    const portion = value => Math.max(0, Math.min(100, value * 100 / source.duration_seconds));
    range.append(h("span", { style: { left: portion(output.start_seconds) + "%",
      width: portion(output.end_seconds - output.start_seconds) + "%" } }));
  } else range.hidden = true;
  const counts = Object.keys(actions).map(action => {
    const count = streams.filter(t => t.action === action).length;
    return count ? actions[action] + " " + count : null;
  }).filter(Boolean);
  return [
    h("div", { class: "probe-summary" },
      h("strong", { class: "probe-source", title: name }, name),
      h("dl", {},
        h("dt", {}, "原文件"), h("dd", {}, describe(source, true)),
        h("dt", {}, "预计输出"), h("dd", {}, describe(output, false)),
        h("dt", {}, trims[output.trim] || "选段"), h("dd", {}, time),
        Number.isFinite(output.audio_duration_seconds) && !output.video_codec
          ? [h("dt", {}, "有效音频"), h("dd", {}, seconds(output.audio_duration_seconds))] : null
      ), range),
    notes(blocking, "probe-blocks"), notes(warnings, "probe-cautions"),
    h("div", { class: "probe-stream-summary" }, h("strong", {}, "轨道与附件"), h("span", {}, counts.join(" · "))),
    h("ol", { class: "probe-streams" }, streams.map(streamRow)),
    h("p", { class: "probe-foot" }, "预检不生成成品。实际时长、编码可用性和字幕内容以转换结果为准。"),
  ].filter(Boolean);
}

export function release(id, signal) {
  if (typeof id !== "string" || !/^(?:summary_)?[0-9a-f]{32}$/.test(id)) return;
  // Page navigation may race the final upload response. DELETE is idempotent.
  return fetch(endpoint + "/" + encodeURIComponent(id), { method: "DELETE", keepalive: true, signal }).catch(() => {});
}

export function mediaPreflight(ws, options, setTracks, updateRun, trackButton) {
  let source = null, lease = null, uploading = null, revision = 0, latest = null;
  let debounce, expiry, pendingIssue = "";
  const info = h("span", { class: "probe-info", role: "status" });
  const start = h("button", { type: "button", class: "btn btn-secondary btn-sm",
    "data-preflight-run": "", onClick: inspect }, iconEl("search", 15), "转换前预检");
  const cancel = h("button", { type: "button", class: "btn btn-ghost btn-sm", hidden: true,
    "data-preflight-cancel": "", onClick: () => reset("已关闭预检。仍可直接转换。") }, "取消预检");
  const jump = h("button", { type: "button", class: "btn btn-secondary btn-sm", hidden: true,
    onClick: () => {
      body.focus({ preventScroll: true });
      panel.scrollIntoView({ block: "start" });
    } }, "查看预检");
  const retry = h("button", { type: "button", class: "btn btn-secondary btn-sm", hidden: true,
    onClick: changed }, "重新计算");
  const controls = h("section", { class: "probe-controls", hidden: true, "aria-label": "转换前预检" },
    h("div", { class: "bench-actions" }, start, jump, retry, cancel), info);
  const body = h("div", { class: "probe-body", tabindex: "0", "aria-label": "预检详情" });
  const status = h("span", { class: "probe-state", role: "status" });
  const panel = h("section", { "data-preflight": "", class: "probe-panel", hidden: true,
    "aria-label": "媒体预检" }, h("div", { class: "probe-header" },
      h("h3", {}, "转换前预检"), status,
      h("button", { type: "button", class: "btn btn-ghost btn-sm", onClick: () => {
        ws.controls.get("format").el.focus();
        ws.controls.get("format").el.scrollIntoView({ block: "center" });
      } }, "调整设置")), body);

  function state(kind, message = "", issue = "") {
    const busy = kind === "loading" || kind === "updating";
    pendingIssue = issue || (busy ? "正在预检，请稍候或取消预检。" : "");
    panel.dataset.state = kind;
    panel.hidden = kind === "idle" || kind === "error";
    panel.setAttribute("aria-busy", String(busy));
    trackButton.disabled = busy || Boolean(lease);
    trackButton.textContent = lease ? "已读取音轨" : "读取音轨";
    start.hidden = Boolean(lease) || busy;
    cancel.hidden = !busy && !lease && !pendingIssue;
    cancel.textContent = busy ? "取消预检" : "关闭预检";
    retry.hidden = kind !== "retry";
    jump.hidden = panel.hidden || busy || !retry.hidden;
    controls.dataset.state = kind;
    info.textContent = message;
    status.textContent = { loading: "正在读取", updating: "更新中", ready: "预检完成", blocked: "请调整设置", retry: "更新失败" }[kind] || "";
    updateRun();
  }

  function reset(note = "", transfer = false) {
    ++revision;
    clearTimeout(debounce);
    clearTimeout(expiry);
    if (uploading && !uploading.sent) uploading.controller.abort();
    uploading = null;
    if (!transfer) release(lease);
    lease = latest = null;
    body.replaceChildren();
    state("idle", note || "检查轨道、附件和输出尺寸。预检仅在本机进行，临时副本空闲 10 分钟后释放。");
  }
  function failed(error) {
    const message = error.message || "读取媒体信息失败，请重试。";
    if (lease && error.status !== 410 && error.code !== "preflight_expired") {
      body.replaceChildren(h("p", { class: "probe-notes probe-blocks" }, message));
      state("retry", "更新失败，请重新计算。无需再次选择文件。", message);
      return;
    }
    reset();
    state("error", message + " 请重试预检，或关闭预检后直接转换。", message);
  }
  function invalid(error) {
    body.replaceChildren(h("p", { class: "probe-notes probe-blocks" }, error.message));
    state("blocked", error.message, error.message);
  }
  function apply(data, requestOptions) {
    latest = JSON.stringify(requestOptions);
    clearTimeout(expiry);
    expiry = setTimeout(() => reset("预检已过期。请重新预检，或直接转换所选文件。"), data.expires_in * 1000);
    const problem = data.blocking[0] || "";
    body.replaceChildren(...report(data, source.name));
    body.scrollTop = 0;
    const omitted = data.streams.filter(s => s.action === "omit").length;
    const unknown = data.streams.some(s => s.action === "unknown");
    const label = omitted ? "将省略 " + omitted + " 项。" : unknown ? "部分轨道需在转换时确认。" : "轨道信息已读取。";
    state(problem ? "blocked" : "ready", problem || label + " 更改设置时自动更新，转换时无需重传文件。", problem);
  }
  function changed() {
    if (!lease || ws.destroyed) return;
    const request = ++revision;
    clearTimeout(debounce);
    let params;
    try { params = options(); }
    catch (error) { invalid(error); return; }
    state("updating", "正在更新预检…");
    debounce = setTimeout(async () => {
      try {
        const id = lease;
        const data = await withDeadline(30_000, signal =>
          postJSON(endpoint, { ...params, probe_id: id }, { signal }));
        if (revision === request) apply(validatePlan(data, params.format, { id }), params);
      } catch (error) {
        if (revision === request) failed(error);
      }
    }, 180);
  }
  async function inspect() {
    if (!source || uploading || ws.submitting || ws.destroyed) return;
    if (lease) { changed(); return; }
    let params;
    try { params = options(); }
    catch (error) { state("error", error.message); return; }
    const request = ++revision;
    const active = uploading = { controller: new AbortController(), sent: false };
    const form = new FormData();
    form.append("file", source);
    for (const [key, value] of Object.entries(params)) form.append(key, value);
    const progress = h("progress", { max: "1", "aria-label": "读取文件进度" });
    body.replaceChildren(h("div", { class: "probe-loading" }, progress, h("span", {}, source.name)));
    state("loading", "正在读取本地文件…");
    try {
      const data = await withDeadline(90_000, (signal, touch) => uploadXHR(endpoint, form, {
        signal,
        onProgress(value) {
          touch();
          if (revision !== request) return;
          progress.value = value;
          info.textContent = "正在读取本地文件 · " + Math.floor(value * 100) + "%";
        },
        onUploaded() {
          touch();
          active.sent = true;
          if (revision !== request) return;
          progress.removeAttribute("value");
          info.textContent = "正在分析轨道…";
        },
      }), active.controller, late => release(late?.probe_id));
      if (revision !== request) { release(data?.probe_id); return; }
      try { validatePlan(data, params.format); }
      catch (error) {
        release(data?.probe_id);
        throw error;
      }
      uploading = null;
      lease = data.probe_id;
      setTracks(data.audio);
      if (JSON.stringify(options()) !== JSON.stringify(params)) changed();
      else apply(data, params);
    } catch (error) {
      if (revision !== request) return;
      if (lease && !error.code) invalid(error);
      else failed(error);
    }
  }
  const dispose = () => reset();
  window.addEventListener("pagehide", dispose);
  ws.stopFns.push(() => {
    window.removeEventListener("pagehide", dispose);
    dispose();
  });
  return {
    controls, panel, changed, inspect, release,
    get issue() { return pendingIssue; },
    setSource(file) {
      source = file;
      controls.hidden = !source;
      reset();
    },
    claim() {
      if (!lease) return null;
      if (pendingIssue || latest !== JSON.stringify(options())) {
        changed();
        throw new Error("设置已变化，请等待预检更新后再转换。");
      }
      const id = lease;
      reset("已提交本次预检文件。再次转换前可重新预检。", true);
      return id;
    },
  };
}
