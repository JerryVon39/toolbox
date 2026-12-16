/** Speech components are installed only after an explicit confirmation. */
import { cleanup, desktop, effect, renderComponents } from './components.js';
import { fetchCapabilities, fetchModels, getJSON, postJSON } from "./api.js";
import { fmtBytes, h, toast } from "./ui.js";

const labels = {
  tiny: "占用最小，适合快速试转",
  base: "适合 CPU 日常转写",
  small: "兼顾速度与识别效果",
  medium: "更适合有充足内存的设备",
  turbo: "较快的大模型，CPU 转写仍可能较慢",
  "large-v3": "体积最大，适合对照识别结果",
};
const stages = {
  importing: "正在导入", downloading: "正在下载", verifying: "正在校验 SHA-256",
  migrating: "正在复制并校验模型", extracting: "正在解压", cancelling: "正在取消",
};
let panel;
let timer;
let watchId;
let pending = false;

function button(text, onClick, style = "btn-secondary") {
  return h("button", { type: "button", class: "btn " + style, onClick }, text);
}

function notifyChange() {
  window.dispatchEvent(new Event("toolbox:models"));
  fetchCapabilities(true).catch(() => {});
}

function showError(error) {
  if (!panel) return toast(error.message, { type: "error" });
  panel.message.textContent = error.message;
  panel.message.hidden = false;
}

function schedule() {
  clearTimeout(timer);
  timer = setTimeout(refresh, 800);
}

async function refresh() {
  clearTimeout(timer);
  const target = panel;
  try {
    const data = await fetchModels();
    if (target !== panel || pending) {
      if (watchId && !panel) schedule();
      return;
    }
    const job = data.job;
    if (job && stages[job.status]) {
      watchId = job.id;
      if (panel) renderProgress(job);
      schedule();
      return;
    }
    if (watchId) {
      watchId = null;
      notifyChange();
      if (job?.status === "done") toast(job.message || displayName(job) + " 安装完成", { type: "success" });
      else if (job?.message && !panel) toast(job.message, { type: "error" });
    }
    if (panel?.components) {
      const catalog = await getJSON("/api/components");
      if (!target.components) return;
      Object.assign(data, catalog);
    }
    if (panel && panel === target) renderList(data);
  } catch (error) {
    if (target !== panel) return;
    if (panel) {
      delete panel.body.dataset.job;
      panel.body.replaceChildren(h("p", {}, error.message), button("重试", refresh));
    }
    else watchId = null;
  }
}

function displayName(item) {
  if (item.label) return item.label + (item.version ? " " + item.version : "");
  if (item.name === "directory") return "模型目录";
  return item.name === "whisper-runtime" ? "Whisper 运行库" : "Whisper " + item.name;
}

function renderProgress(job) {
  const { body } = panel;
  if (body.dataset.job !== job.id) {
    body.dataset.job = job.id;
    const cancel = button("取消安装", async () => {
      cancel.disabled = true;
      try {
        await postJSON("/api/models/cancel", { id: job.id });
        await refresh();
      } catch (error) {
        cancel.disabled = false;
        showError(error);
      }
    });
    body.replaceChildren(
      h("h3", {}, displayName(job)),
      h("p", { role: "status" }),
      h("progress", { "aria-label": "安装进度" }),
      h("p", {}, job.source === "download" ? "可关闭此窗口。中断后需手动继续下载。" : "完成前请勿刷新或退出程序。"),
      cancel
    );
    cancel.focus();
  }
  const progress = body.querySelector("progress");
  body.querySelector("[role=status]").textContent = stages[job.status] + " · " + fmtBytes(job.done) +
    (job.total ? " / " + fmtBytes(job.total) : "");
  if (job.total && ["importing", "downloading", "migrating"].includes(job.status)) {
    progress.max = job.total;
    progress.value = job.done;
  } else progress.removeAttribute("value");
  body.querySelector("button").disabled = job.status === "cancelling";
}

async function importFile(job, file) {
  try {
    for (let offset = 0; offset < file.size; offset += 4194304) {
      const response = await fetch("/api/models/import/" + job.id + "?offset=" + offset, {
        method: "POST", body: file.slice(offset, offset + 4194304),
        headers: { "Content-Type": "application/octet-stream" },
      });
      const result = await response.json();
      if (!result.ok) {
        if (result.code === "invalid_chunk") {
          await postJSON("/api/models/cancel", { id: job.id }).catch(() => {});
          break;
        }
        throw new Error(result.error || "无法导入该文件。");
      }
    }
  } catch (error) {
    await postJSON("/api/models/cancel", { id: job.id }).catch(() => {});
    if (watchId === job.id) showError(error);
  }
  await refresh();
}

function confirmAction(item, data, mode, file) {
  panel.message.hidden = true;
  const runtime = item.name === "whisper-runtime";
  const remove = mode === "remove" || mode === "discard";
  const size = file?.size || item.size || (runtime ? item.bytes : item.size_mb * 1024 ** 2);
  const directory = item.directory || data.cache_directory;
  const helper = data.packages?.find(row => row.name === "ocr-helper");
  const dependency = item.name === "tesseract" && !helper?.installed;
  const label = { download: "确认下载并安装", file: "确认导入", remove: "确认卸载", discard: "确认清除" }[mode];
  const message = {
    download: "将从" + (runtime ? " GitHub 对应版本的发行页" : " OpenAI") + "下载约 " + fmtBytes(size) + "，并校验 SHA-256。",
    file: "将校验本地文件 " + file?.name + "（" + fmtBytes(size) + "）。导入会清除该项未完成的下载。",
    discard: "将删除未完成的文件，下次需从头下载。",
  }[mode];
  const details = [];
  if (item.fast && !remove) {
    if (item.pieces?.length) {
      details.push(h("p", {}, "加速运行库由 GitHub 主包与 PyPI 的 PyAV、CTranslate2 组成，分别校验 SHA-256。"),
        ...item.pieces.slice(1).map(piece => h("p", { class: "model-directory" }, piece.url)));
    }
    details.push(h("p", {}, "需同时具备加速运行库和专用 base 模型。两项分别安装，不会修改原有 Whisper 缓存。"),
      h("p", { class: "model-directory" }, item.url),
      h("p", {}, "含解压约需 " + fmtBytes(size + item.unpacked) + " 可用空间。"));
  }
  if (item.provider && !remove) {
    details.push(h("p", {}, item.provider + " · " + effect(item)),
      h("p", { class: "model-directory" }, item.url),
      h("p", {}, "预计需 " + fmtBytes(size + item.unpacked + (dependency ? helper.size + helper.unpacked : 0)) +
        " 可用空间。成功后自动检测，已手选或停用的路径不变。"));
    if (dependency) details.push(h("p", { class: "model-directory" }, file ? "请先离线导入解包工具。" :
      "同时下载 7-Zip " + helper.version + " 解包工具（" + fmtBytes(helper.size) + "），安装后可移除。" + helper.url));
  }
  const confirm = button(label, async () => {
    if (pending) return;
    pending = true;
    confirm.disabled = cancel.disabled = true;
    try {
      if (remove) {
        await postJSON("/api/models/remove", { name: item.name, confirm: true, digest: item.installed?.digest, partial: mode === "discard" });
        notifyChange();
        toast("已移除", { type: "success" });
      } else {
        const job = await postJSON("/api/models/install", { name: item.name, confirm: true, source: mode, size: file?.size });
        watchId = job.id;
        if (file) importFile(job, file);
      }
    } catch (error) {
      showError(error);
    } finally {
      pending = false;
      await refresh();
    }
  }, remove ? "btn-danger" : "btn-primary");
  if (dependency && file) confirm.disabled = true;
  const cancel = button("返回", () => renderList(data));
  panel.body.replaceChildren(
    h("h3", {}, displayName(item)), h("p", {}, remove ?
      (mode === "discard" ? message + " 预计释放 " + fmtBytes(item.partial_bytes) :
        "预计释放 " + fmtBytes(item.installed?.bytes ?? item.bytes) + "。影响" +
        (item.fast ? "faster-whisper 转写，需要重新安装该项才能继续使用" : item.provider ? effect(item) : "使用该模型的转写") + "。保留外部原件和其他组件。") :
      (item.provider || item.fast) && !file ? "将下载 " + fmtBytes(size) + " 并校验 SHA-256。" : message),
    ...details,
    !item.fast && !item.provider && !remove && h("p", {}, runtime
      ? "需要匹配版本的 Windows x64 运行库。解压另需 " + fmtBytes(item.unpacked) + "，不包含模型。"
      : "本机 CPU 可运行，转写还需 Whisper 运行库与 FFmpeg。较大的模型需要更多内存。"),
    !runtime && !remove && item.bytes > 0 && h("p", {}, "校验通过后会替换现有的用户模型。"),
    h("p", { class: "model-directory" }, directory),
    h("div", { class: "model-actions" }, cancel, confirm)
  );
  cancel.focus();
}

function row(item, data) {
  const runtime = item.name === "whisper-runtime";
  const actions = h("div", { class: "model-actions" });
  if (item.fast && item.installed) {
    actions.append(button("卸载", () => confirmAction(item, data, "remove"), "btn-ghost"));
  } else if (runtime && item.installed) {
    if (desktop) actions.append(button("退出并卸载运行库", () => cleanup(true, showError)));
  } else if (item.fast || runtime || (data.package_available && (!item.bytes || item.removable))) {
    const pieces = item.pieces || [];
    const file = h("input", { type: "file", multiple: !!pieces.length,
      accept: pieces.length ? ".zip,.whl" : runtime || item.fast ? ".zip" : ".pt", hidden: true,
      onChange: () => {
        if (!file.files.length) return;
        if (!pieces.length) return confirmAction(item, data, "file", file.files[0]);
        const parts = pieces.map(piece => [...file.files].find(f => f.name === piece.filename && f.size === piece.size));
        if (!parts.every(Boolean) || file.files.length !== parts.length) {
          return showError(new Error("请同时选择三个原始文件 " + pieces.map(piece => piece.filename).join("、")));
        }
        confirmAction(item, data, "file", new File(parts, "运行库 ZIP 和两个 WHL"));
      } });
    const label = item.partial_bytes ? "继续下载" : item.cached ? "重新安装" : "安装";
    actions.append(file, button(label, () => confirmAction(item, data, "download")),
      button(pieces.length ? "导入三个文件" : "导入", () => { file.value = ""; file.click(); }, "btn-ghost"));
  }
  if (item.removable) actions.append(button("卸载", () => confirmAction(item, data, "remove"), "btn-ghost"));
  if (item.partial_bytes) actions.append(button("清除临时文件", () => confirmAction(item, data, "discard"), "btn-ghost"));
  const info = item.fast ? (item.installed ? "占用 " + fmtBytes(item.bytes) : "下载 " + fmtBytes(item.size)) : runtime ? "CPU 版 · " + fmtBytes(item.bytes) : labels[item.name] + " · 约 " + fmtBytes(item.size_mb * 1024 ** 2);
  const state = [(runtime || item.fast) && item.installed && "已安装", data.current === item.name && "已加载", item.bundled && "内置", item.removable && (item.origin === "file" ? "已导入 · 已安装" : "已安装"), !item.fast && !runtime && item.bytes && !item.removable && "外部或未登记 · 保留"].filter(Boolean);
  return h("section", { class: "model-row", "data-model": item.name },
    h("div", {}, h("strong", {}, displayName(item)),
      state.length ? h("span", { class: "engine-ready" }, " · " + state.join(" · ")) : null,
      h("p", {}, info), item.partial_bytes ? h("p", {}, "临时文件 " + fmtBytes(item.partial_bytes)) : null),
    actions
  );
}

function changeDirectory(data) {
  const input = h("input", { class: "control", type: "text", placeholder: "如 D:\\Models",
    "aria-label": "目标文件夹的绝对路径" });
  const back = button("返回", () => { panel.message.hidden = true; renderList(data); });
  const copy = button("确认复制并切换", async () => {
    if (pending || !input.value.trim()) return;
    back.disabled = copy.disabled = pending = true;
    try {
      const job = await postJSON("/api/models/migrate", { parent: input.value.trim(), confirm: true });
      watchId = job.id;
      if (panel) panel.message.hidden = true;
      pending = false;
      await refresh();
    } catch (error) {
      showError(error);
    } finally {
      pending = back.disabled = copy.disabled = false;
    }
  }, "btn-primary");
  copy.disabled = true;
  input.oninput = () => { copy.disabled = !input.value.trim() || pending; };
  panel.message.hidden = true;
  panel.body.replaceChildren(
    h("h3", {}, "更换模型目录"),
    h("p", {}, "选择已有的本地文件夹。程序会在其中建立 Toolbox-Whisper 子目录，复制并校验用户模型，成功后切换。内置模型和运行库不移动。"),
    h("p", {}, "原文件仍保留，确认新目录可用后可自行清理。目标中的同名文件不会被覆盖。"),
    input, h("div", { class: "model-actions" }, back, copy));
  input.focus();
}

function renderList(data) {
  const { body } = panel;
  delete body.dataset.job;
  if (panel.components) {
    body.replaceChildren(...renderComponents(data, panel.focus, { button, confirmAction, showError,
      change: () => { panel.message.hidden = true; notifyChange(); refresh(); } }));
    return;
  }
  const usage = data.models.reduce((sum, model) => sum + (model.bytes || 0) + (model.partial_bytes || 0), 0);
  body.replaceChildren(
    h("div", { class: "model-directory" },
      h("strong", {}, "用户模型占用 " + fmtBytes(usage) + (data.free_bytes != null ? " · 可用 " + fmtBytes(data.free_bytes) : "")),
      h("div", {}, data.cache_directory),
      data.directory_locked ? h("span", {}, "目录由 TOOLBOX_WHISPER_DIR 指定")
        : button("更换目录", () => changeDirectory(data), "btn-ghost")),
    data.job?.message ? h("p", { role: "status" }, data.job.message) : "",
    ...(data.fast?.length ? [
      h("h3", {}, "faster-whisper · 可选加速"),
      h("p", {}, "运行库和专用模型分别安装，保存在数据目录，不随原版模型迁移。默认 CPU INT8，转写页可选 NVIDIA GPU。"),
      ...data.fast.map(item => row(item, data)),
      h("h3", {}, "原版 Whisper")
    ] : []),
    h("p", {}, data.package_available ? "Whisper 运行库已就绪。选择模型不会下载文件。"
      : data.runtime ? "请先安装语音运行库，或导入同版本的运行库 ZIP。模型需另行选择。"
        : "当前环境缺少 Whisper 运行库，请使用 Whisper 便携版或在源码环境安装 requirements-whisper.txt。"),
    data.runtime && (!data.package_available || data.runtime.installed) ? row(data.runtime, data) : "",
    ...data.models.map(item => row(item, data))
  );
}

export function openModels(view, focus) {
  if (panel) return;
  const body = h("div", { class: "model-body" }, "正在读取本机模型…");
  const message = h("p", { role: "alert", hidden: true });
  const dialog = h("dialog", { class: "engine-dialog model-dialog", "aria-labelledby": "models-title" },
    h("div", { class: "engine-heading" },
      h("h2", { id: "models-title" }, "模型管理"),
      button("关闭", () => dialog.close(), "btn-ghost")),
    message, body
  );
  panel = { dialog, body, message, components: view === "components", focus };
  const title = dialog.querySelector("h2");
  const tabs = h("div", { class: "model-actions" });
  function switchView(components) {
    if (pending) return;
    panel.components = components;
    title.textContent = components ? "组件管理" : "模型管理";
    message.hidden = true;
    tabs.replaceChildren(button(components ? "语音模型" : "外部组件", () => switchView(!components)));
    if (desktop) tabs.append(button("清理本机数据", () => cleanup(false, showError), "btn-ghost"));
    delete body.dataset.job;
    body.replaceChildren("正在读取本机状态…");
    refresh();
  }
  dialog.insertBefore(tabs, message);
  dialog.addEventListener("keydown", event => event.stopPropagation());
  dialog.addEventListener("close", () => {
    dialog.remove();
    panel = null;
    if (watchId) schedule();
  }, { once: true });
  document.body.append(dialog);
  dialog.showModal();
  switchView(panel.components);
}
