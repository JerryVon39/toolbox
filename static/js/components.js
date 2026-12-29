/** Tool paths and optional packages. All mutations are explicit. */
import { postJSON } from "./api.js";
import { fmtBytes, h } from "./ui.js";

const impact = {
  ffmpeg: "音视频处理、字幕烧录和转写",
  pandoc: "文档转换",
  tesseract: "图片和 PDF 文字识别，需另选语言包",
  "ocr-helper": "仅用于安装 Tesseract，安装完成后可以移除",
};

export const desktop = location.origin === "https://toolbox.invalid" && window.chrome?.webview;

export async function cleanup(runtime, showError) {
  try {
    await postJSON("/api/components/prepare-cleanup", {});
    desktop.postMessage({ kind: runtime ? "toolbox-remove-runtime" : "toolbox-cleanup" });
  } catch (error) {
    showError(error);
  }
}

export function effect(item) {
  return impact[item.name] || "图片和 PDF 文字识别，需 Tesseract";
}

export function renderComponents(data, focus, { button, change, confirmAction, showError, repairActions }) {
  const { paths, choices, packages, languages } = data;
  function selector(name) {
    const title = name === "tessdata" ? "OCR 语言目录" : name === "cuda" ? "NVIDIA CUDA 库目录" : name;
    const current = choices[name];
    const items = paths[name] || [];
    const field = h("input", { class: "control", type: "text", placeholder: "粘贴本机文件或目录的完整路径",
      "aria-label": title + " 路径", list: "paths-" + name, value: current && current !== "off" ? current : "" });
    const list = h("datalist", { id: "paths-" + name },
      ...items.map(entry => h("option", { value: entry.path }, entry.source)));
    const save = async path => {
      try {
        await postJSON("/api/components/select", { name, path, confirm: true });
        change();
      } catch (error) { showError(error); }
    };
    const browse = () => {
      const receive = event => {
        if (event.data?.kind !== "toolbox-path" || event.data.name !== name) return;
        desktop.removeEventListener("message", receive);
        if (event.data.path) field.value = event.data.path;
      };
      desktop.addEventListener("message", receive);
      desktop.postMessage({ kind: "toolbox-pick-path", name });
    };
    const active = current === "off" ? "已停用" : current || items[0]?.path || "自动查找";
    return h("details", { class: "component-path" },
      h("summary", {}, h("strong", {}, title), " · ", active),
      ...items.map(entry => button(entry.source + " · " + entry.path, () => { field.value = entry.path; }, "btn-ghost")),
      name === "tessdata" && Object.entries(languages).map(([code, path]) => h("p", {}, code + " · " + path)),
      field, list,
      h("div", { class: "model-actions" },
        desktop && button("浏览", browse),
        name !== "tessdata" && name !== "cuda" && button("停用", () => save("off"), "btn-ghost"),
        button("恢复自动查找", () => save(""), "btn-ghost"),
        button("验证并使用", () => field.value.trim() && save(field.value.trim()))));
  }

  function packageRow(item) {
    const actions = h("div", { class: "model-actions" });
    const pick = h("input", { type: "file", hidden: true,
      onChange: () => { if (pick.files[0]) confirmAction(item, data, "file", pick.files[0]); } });
    const installed = item.installed;
    if (item.needs_repair) {
      repairActions(item, data, actions);
    } else if (!installed) {
      const label = item.partial_bytes ? "继续下载" : item.older.length ? "更新" : "安装";
      actions.append(pick, button(label, () => confirmAction(item, data, "download")),
        button("导入", () => { pick.value = ""; pick.click(); }, "btn-ghost"));
    } else {
      actions.append(button("卸载", () => confirmAction(item, data, "remove"), "btn-ghost"));
    }
    if (item.partial_bytes) actions.append(button("清除临时文件", () => confirmAction(item, data, "discard"), "btn-ghost"));
    const status = item.needs_repair ? "需要修复" : installed ? installed.source === "file" ? "已导入" : "已安装" : "";
    const external = paths[item.name]?.[0]?.source || (languages[item.name.slice(4)] && "已有语言包");
    return h("section", { class: "model-row component-row", "data-component": item.name },
      h("div", {}, h("strong", {}, item.label + " " + item.version),
        (status || external) && h("span", { class: "model-badge" }, status || external),
        h("p", {}, item.provider + " · " + (installed ? "占用 " : "下载 ") + fmtBytes(installed?.bytes ?? item.size)),
        h("p", {}, effect(item)),
        item.needs_repair && h("p", { class: "model-directory" }, item.repair_message,
          !item.repair_message.includes(item.directory) && " " + item.directory),
        item.partial_bytes ? h("p", { class: "model-partial" }, "可续传 · 已下载 " + fmtBytes(item.partial_bytes)) : null,
        installed && h("p", {}, item.directory)),
      actions,
      ...item.older.map(entry => button("卸载旧版 " + entry.version + " · " + fmtBytes(entry.bytes),
        () => confirmAction({ ...item, installed: entry, directory: entry.path, version: entry.version,
          repairable: false }, data, "remove"))));
  }

  const preferred = focus === "ffprobe" ? "ffmpeg" : focus;
  const order = [...packages].sort((a, b) => Number(b.name === preferred) - Number(a.name === preferred));
  return [
    h("p", {}, "已有组件可直接复用。手选路径优先，停用只解除关联。仅验证你信任的本机程序。"),
    h("div", { class: "model-directory" }, ...Object.keys(paths).map(selector), selector("tessdata"), selector("cuda")),
    ...order.map(packageRow),
  ];
}
