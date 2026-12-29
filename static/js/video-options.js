import { h, toast } from "./ui.js";
import { mediaPreflight } from "./media-preflight.js";

export function videoOptions(ws, updateRun) {
  const choices = entries => entries.map(([value, label]) => h("option", { value }, label));
  const select = (name, entries) => h("select", { id: "field-" + name, class: "control" }, choices(entries));
  const action = (label, fn) => h("button", { type: "button", class: "btn btn-secondary btn-sm", onClick: fn }, label);
  const trim = select("trim", [["none","完整文件"],["exact","精确裁剪 · 重新编码"],["keyframe","快速裁剪 · 按关键帧复制"]]);
  const profile = select("profile", [["default","默认编码"],["quality","高质量"],["balanced","均衡"],["compact","更小体积"],["compatible","兼容优先 · H.264 8 位"]]);
  const resolution = select("resolution", [["original","保持原分辨率"],["1080","最高 1080p"],["720","最高 720p"],["480","最高 480p"]]);
  const track = select("audio_track", [["auto","自动 · 视频默认保留全部音轨"]]);
  const input = (label, value) => h("input", { class: "control", type: "number", min: "0", step: "0.001",
    placeholder: "片尾", value, "aria-label": label });
  const start = input("起点（秒）", "0"), end = input("终点（秒）", "");
  const player = h("video", { controls: true, preload: "metadata", hidden: true });
  const message = h("p", { class: "muted", role: "status" });
  let source, url;
  function bounds() {
    const a = Number(start.value), b = end.value === "" ? Infinity : Number(end.value);
    if (a < 0 || b <= a || start.validity.badInput || end.validity.badInput) throw new Error("终点必须晚于非负起点。");
    return [a,b];
  }
  player.ontimeupdate = () => {
    if (end.value && player.currentTime >= Number(end.value)) player.pause();
  };
  player.onerror = () => { if (url) message.textContent = "无法在此浏览器预览，可按秒输入起止点。"; };
  const probe = action("读取音轨", () => preflight.inspect());
  function setTracks(audio) {
    const selected = track.value;
    track.replaceChildren(...choices([["auto","自动 · 视频默认保留全部音轨"],
      ...audio.map((t,i) => [String(i+1), [i+1, t.language, t.codec, t.title].filter(Boolean).join(" · ")])]));
    if ([...track.options].some(o => o.value === selected)) track.value = selected;
    message.textContent = audio.length ? "音频输出可提取指定音轨。视频输出默认保留全部音轨。" : "源文件没有音轨。";
  }
  const preview = action("预览选段", async () => {
    try {
      const [a] = bounds();
      player.currentTime = a;
      await player.play();
    } catch (e) { toast(e.message, { type: "error" }); }
  });
  const times = h("div", {}, h("div", { class: "field-grid-2" },
    h("label", {}, "起点（秒）", start), h("label", {}, "终点（秒）", end)),
    h("div", { class: "bench-actions" }, action("标为起点", () => { start.value = player.currentTime.toFixed(3); preflight.changed(); }),
      action("标为终点", () => { end.value = player.currentTime.toFixed(3); preflight.changed(); }), preview));
  const encoding = h("div", { class: "field-grid-2" }, h("label", {}, "压缩预设", profile),
    h("label", {}, "分辨率", resolution));
  const omit = h("input", { type: "checkbox", id: "field-omit-subtitles" });
  const subtitlePolicy = h("div", { hidden: true },
    h("p", { class: "muted" }, "文字字幕将按选段重新计时，跨格式时样式可能变化。遇到图形字幕或不能保留的字幕轨时会停止转换。"),
    h("label", {}, omit, " 允许省略无法精确裁剪的字幕轨"));
  const hint = h("p", { class: "muted" });
  const panel = h("details", { class: "media-options" },
    h("summary", {}, "裁剪、音轨与视频压缩"), player, h("label", {}, "处理范围", trim), times, subtitlePolicy,
    h("label", {}, "音轨选择", track), probe, message, encoding, hint);
  function sync() {
    const fast = trim.value === "keyframe";
    times.hidden = trim.value === "none";
    subtitlePolicy.hidden = trim.value !== "exact" || !["mp4","mov","mkv","avi","webm","wmv"].includes(ws.values.format);
    encoding.hidden = fast || !["mp4","mov","mkv"].includes(ws.values.format);
    hint.textContent = fast ? "快速裁剪仅支持同容器 MP4、MKV 或 MOV，实际起点可能提前。" :
      encoding.hidden ? "切换为 MP4、MKV 或 MOV 可调整压缩预设。" :
      profile.value === "compatible" && resolution.value === "original"
        ? "保持原分辨率。兼容编码要求宽高为偶数，奇数边会补 1 像素黑边。"
        : "按原比例缩小，不放大。字幕与附件兼容性以结果提示为准。";
    if (panel.open && source && !url) {
      player.src = url = URL.createObjectURL(source);
      player.hidden = false;
    }
    if (!panel.open) player.pause();
  }
  function values() {
    const result = { trim: trim.value, audio_track: track.value };
    if (trim.value !== "none") {
      bounds();
      result.start = start.value;
      result.end = end.value;
    }
    if (!encoding.hidden) Object.assign(result, { profile: profile.value, resolution: resolution.value });
    if (!subtitlePolicy.hidden && omit.checked) result.subtitle_policy = "omit";
    return result;
  }
  const preflight = mediaPreflight(ws, () => ({ format: ws.values.format, ...values() }), setTracks, updateRun, probe);
  function resetPolicy() { omit.checked = false; sync(); preflight.changed(); }
  trim.onchange = resetPolicy;
  panel.ontoggle = sync;
  profile.onchange = resolution.onchange = () => { sync(); preflight.changed(); };
  track.onchange = omit.onchange = start.oninput = end.oninput = preflight.changed;
  ws.controls.get("format").el.addEventListener("change", resetPolicy);
  function reset() {
    player.pause();
    if (url) URL.revokeObjectURL(url);
    url = null;
    player.removeAttribute("src");
    player.hidden = true;
  }
  ws.stopFns.push(reset);
  return {
    panel, preflight, values,
    refresh() {
      const next = ws.files.length === 1 ? ws.files[0] : null;
      panel.hidden = !next;
      if (source === next) return;
      reset();
      source = next;
      start.value = "0"; end.value = ""; trim.value = "none";
      profile.value = "default"; resolution.value = "original"; track.options.length = 1;
      omit.checked = false;
      message.textContent = "";
      sync();
      preflight.setSource(next);
    },
  };
}
