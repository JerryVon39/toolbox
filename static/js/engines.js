import { openModels } from "./models.js";
import { fetchCapabilities } from "./api.js";
import { h, iconEl } from "./ui.js";
import { groupedTools } from "./registry.js";

const ffmpeg = "https://ffmpeg.org/download.html";
const sources = {
  ffmpeg, ffprobe: ffmpeg,
  whisper: "https://github.com/JerryVon39/toolbox/releases/latest",
  tesseract: "https://tesseract-ocr.github.io/tessdoc/Installation.html",
  pandoc: "https://pandoc.org/installing.html",
};
const languages = { eng: "英语", chi_sim: "简体中文", chi_tra: "繁体中文", jpn: "日语", kor: "韩语" };
const languageName = code => languages[code] || code;
const tools = groupedTools().flatMap(group => group.tools);

export function watchEngines(update) {
  const listener = event => update(event.detail);
  window.addEventListener("toolbox:engines", listener);
  return () => window.removeEventListener("toolbox:engines", listener);
}

// Keep the automatic preference separate from the engine actually submitted.
// Only the accelerated backend can decode WAV without either FFmpeg utility.
export function automaticSpeechModel(data, capabilities, language) {
  const available = id => capabilities?.engines?.find(e => e.id === id)?.available !== false;
  if (language === "yue") return "qwen-asr";
  const cached = data.models.filter(m => m.cached).map(m => m.name);
  const original = [data.current, data.default, "base", ...cached].find(name => cached.includes(name));
  if (original && data.package_available !== false && available("whisper") && available("ffmpeg")) return original;
  if (data.fast_ready) return "faster-base";
  if (data.qwen_ready) return "qwen-asr";
  return original && data.package_available !== false ? original : "";
}

// Home summarizes default capabilities. The workbench also knows the selected
// language, input type, and optional PDF OCR setting.
export function toolIssue(tool, data, values, file) {
  if (!data) return "";
  const engine = id => data.engines.find(item => item.id === id);
  const needs = [];
  const fast = tool.id === "transcribe" && (values?.model === "faster-base" || (!values && data.fast_ready));
  const qwen = tool.id === "transcribe" && (values?.model === "qwen-asr" || (!values && data.qwen_ready && !fast));
  if (qwen || tool.engine === "FFmpeg" || (tool.id === "transcribe" && !fast)) needs.push("ffmpeg");
  if (tool.id === "extract-frames" || (tool.id === "transcribe" && !/\.wav$/i.test(file || ""))) needs.push("ffprobe");
  if (tool.id === "transcribe" && !fast && !qwen) needs.push("whisper");
  if (tool.id === "doc-convert") needs.push("pandoc");
  const ocr = tool.id === "ocr" || (tool.id === "pdf-extract" && values?.ocr === "missing");
  if (ocr) needs.push("tesseract");
  const missing = needs.map(engine).filter(item => item && !item.available);
  if (missing.length) return missing.map(item => item.name + (item.found ? " 检测失败" : " 未安装")).join("、");
  if (tool.id === "transcribe" && !fast && !qwen && !values && data.whisper?.models?.length &&
      !data.whisper.models.some(item => item.cached)) return "请先在模型管理中安装模型";
  if (tool.id === "burn-subtitles" && engine("ffmpeg")?.subtitles === false) return "FFmpeg 缺少字幕滤镜（libass）";
  const installed = engine("tesseract")?.languages;
  if (ocr && installed) {
    if (!installed.length) return "未检测到 OCR 语言包";
    const absent = (values?.language || "").split("+").filter(code => code && !installed.includes(code));
    if (absent.length) return "缺少语言包 · " + absent.map(languageName).join("、");
  }
  return "";
}

export function markLanguages(select, data) {
  const installed = data.engines.find(item => item.id === "tesseract")?.languages;
  if (!select || !installed) return;
  for (const code of installed) {
    if (![...select.options].some(option => option.value === code)) {
      select.add(new Option(languageName(code), code));
    }
  }
  for (const option of select.options) {
    option.dataset.label ??= option.textContent;
    const ready = option.value.split("+").every(code => installed.includes(code));
    option.textContent = option.dataset.label + (ready ? "" : " · 未安装");
  }
}

function details(item, data) {
  if (!item.available) return item.hint;
  switch (item.id) {
    case "ffmpeg":
      if (item.subtitles === false) return "音视频处理可用。烧录字幕需安装带 libass 的 FFmpeg。";
      return item.subtitles ? "支持音视频处理和字幕烧录。" : "音视频处理可用，未能确认字幕滤镜。";
    case "ffprobe": return "读取媒体时长，供视频截帧和转写使用。";
    case "pandoc": return "用于文档格式转换。";
    case "tesseract":
      return item.languages?.length ? "语言包 · " + item.languages.map(languageName).join("、") : "未检测到可用语言包，请检查 tessdata 目录。";
    case "whisper": {
      const cached = data.whisper.models.filter(model => model.cached).map(model => model.name);
      return (data.qwen_ready ? "Qwen 可用 · " : "") + (data.fast_ready ? "faster-whisper 可用 · " : "") + (data.whisper.current_model ? "当前模型 " + data.whisper.current_model : "尚未加载模型")
        + (cached.length ? " · 已缓存 " + cached.join("、") : " · 可在模型管理中安装或导入");
    }
  }
}

function engineRow(item, data, dialog) {
  const link = item.id === "whisper" ? "获取 Whisper 版" : "安装说明";
  const state = item.available ? "可用 " + item.version : item.found ? "检测失败" : "未安装";
  return h("section", { class: "engine-row" },
    h("div", { class: "engine-heading" },
      h("strong", {}, item.name),
      h("span", { class: item.available ? "engine-ready" : "engine-issue" }, state),
      h("a", { href: sources[item.id], target: "_blank", rel: "noopener noreferrer",
        "aria-label": item.name + " " + link }, link, " ↗")),
    h("p", {}, details(item, data)),
    item.path && h("p", { class: "engine-path" }, item.source + " · " + item.path),
    h("button", { class: "btn btn-ghost", type: "button", onClick: () => {
      dialog.remove();
      openModels(item.id === "whisper" ? "models" : "components", item.id);
    } }, item.id === "whisper" ? "管理模型" : "管理 " + item.name));
}

export function openEngines(focus) {
  if (document.querySelector(".engine-dialog")) return;
  const summary = h("p", { role: "status" });
  const rows = h("div", {});
  const refresh = h("button", { class: "btn btn-secondary", type: "button", onClick: () => load(true) }, "重新检测");
  const dialog = h("dialog", { class: "engine-dialog", "aria-labelledby": "engineTitle" },
    h("div", { class: "engine-heading" },
      h("h2", { id: "engineTitle" }, "引擎管理"),
      h("button", { type: "button", class: "btn btn-ghost", "aria-label": "关闭引擎管理",
        onClick: () => dialog.close() }, iconEl("x", 16))),
    summary, rows,
    h("p", {}, "可复用已有程序，或按需安装到 Toolbox 数据目录。"),
    refresh);
  async function load(force) {
    refresh.disabled = true;
    summary.textContent = "正在检测本机组件…";
    try {
      const data = await fetchCapabilities(force);
      const count = tools.filter(tool => !toolIssue(tool, data)).length;
      const sorted = [...data.engines].sort((a, b) => Number(b.id === focus) - Number(a.id === focus));
      rows.replaceChildren(...sorted.map(item => engineRow(item, data, dialog)));
      summary.textContent = count + " / " + tools.length + " 项工具具备所需组件";
    } catch {
      rows.replaceChildren();
      summary.textContent = "无法获取引擎状态，请检查本机服务后重试。";
    } finally {
      refresh.disabled = false;
    }
  }
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  dialog.addEventListener("keydown", event => event.stopPropagation());
  document.body.append(dialog);
  dialog.showModal();
  load(false);
}
