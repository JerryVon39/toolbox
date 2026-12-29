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
    const data = watchId ? await getJSON("/api/models?progress=1", { cache: "no-store" }) : await fetchModels();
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
      if (panel) panel.filter = "all";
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
    body.replaceChildren(h("section", { class: "transfer" },
      h("h3", {}, displayName(job)),
      h("div", { class: "transfer-file" }),
      h("div", { class: "transfer-header" },
        h("strong", { role: "status" }), h("span", { class: "transfer-percent" })),
      h("progress", { "aria-label": "安装进度" }),
      h("div", { class: "transfer-stats" }),
      h("p", { class: "transfer-hint" }),
      h("div", { class: "model-actions" }, cancel)
    ));
    body.scrollTop = 0;
    cancel.focus({ preventScroll: true });
  }
  const progress = body.querySelector("progress");
  const downloading = job.status === "downloading";
  const waiting = downloading && job.retry_in != null;
  const active = downloading || ["importing", "migrating"].includes(job.status);
  const status = waiting ? `等待重试（${job.retry}/${job.retry_limit}）`
    : downloading && job.parallel ? "分段下载中" : stages[job.status];
  const live = body.querySelector("[role=status]");
  if (live.textContent !== status) live.textContent = status;
  body.querySelector(".transfer-file").textContent = downloading && job.filename
    ? [job.file_count > 1 ? `文件 ${job.file_index}/${job.file_count}` : "", job.host, job.filename].filter(Boolean).join(" · ") : "";
  body.querySelector(".transfer-percent").textContent = active && job.total
    ? Math.min(100, Math.floor(job.done / job.total * 100)) + "%" : "";
  body.querySelector(".transfer-stats").textContent = fmtBytes(job.done) +
    (job.total ? " / " + fmtBytes(job.total) : "") +
    (downloading && job.bytes_per_second != null ? " · 平均 " + fmtBytes(job.bytes_per_second) + "/s" : "");
  const hint = body.querySelector(".transfer-hint");
  hint.classList.toggle("is-warning", waiting || (downloading && job.slow));
  hint.textContent = waiting ? `网络暂时不可用或服务繁忙，${job.retry_in} 秒后自动重试。可取消并保留下载进度。`
    : downloading && job.parallel ? "正在并行获取分段，进度按写入顺序更新。取消后可从已保存的位置继续。"
    : downloading && job.slow ? "下载速度较慢。可继续等待，或取消后检查网络和代理设置，再续传或离线导入。"
    : downloading ? "可关闭此窗口，下载会在应用内继续。取消后保留已下载的部分。"
    : "完成前请勿刷新或退出程序。";
  if (job.total && active) {
    progress.max = job.total;
    progress.value = job.done;
  } else progress.removeAttribute("value");
  body.querySelector("button").disabled = job.status === "cancelling";
}

async function importFile(job, file) {
  try {
    let offset = 0;
    parts: for (const part of file.parts || [file]) {
      for (let start = 0; start < part.size; start += 4194304) {
        const chunk = part.slice(start, start + 4194304);
        const response = await fetch("/api/models/import/" + job.id + "?offset=" + offset, {
          method: "POST", body: chunk,
          headers: { "Content-Type": "application/octet-stream" },
        });
        const result = await response.json();
        if (!result.ok) {
          if (result.code === "invalid_chunk") {
            await postJSON("/api/models/cancel", { id: job.id }).catch(() => {});
            break parts;
          }
          throw new Error(result.error || "无法导入该文件。");
        }
        offset += chunk.size;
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
  const remnants = mode === "remove" && item.repairable;
  const label = remnants ? "确认清理残留" :
    { download: "确认下载并安装", file: "确认导入", remove: "确认卸载", discard: "确认清除" }[mode];
  const message = {
    download: "将从" + (runtime ? " GitHub 对应版本的发行页" : " OpenAI") + "下载约 " + fmtBytes(size) + "，并校验 SHA-256。",
    file: "将校验本地文件 " + file?.name + "（" + fmtBytes(size) + "）。导入会清除该项未完成的下载。",
    discard: "将删除未完成的文件，下次需从头下载。",
  }[mode];
  const details = [];
  if (item.qwen && !remove) {
    const source = item.name === "qwen-runtime" ? "PyPI" : item.name === "qwen-cuda" ? "PyTorch" : "Hugging Face · Qwen";
    details.push(h("p", {}, source + " · 共 " + item.pieces.length + " 个文件，逐个校验 SHA-256。含安装临时文件约需 " +
      fmtBytes(size + item.unpacked) + " 可用空间。"),
      h("details", {}, h("summary", {}, "文件及来源"),
        ...item.pieces.map(piece => h("p", { class: "model-directory" }, piece.url))));
  }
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
        await postJSON("/api/models/remove", { name: item.name, confirm: true, digest: item.installed?.digest,
          partial: mode === "discard", remnants });
        notifyChange();
        if (remnants && panel) panel.filter = "all";
        toast(remnants ? "已清理残留，可重新安装或导入。" : "已移除", { type: "success" });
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
    h("h3", {}, displayName(item)), h("p", {}, remnants ?
      "将移除本项已登记的剩余文件和空目录。发现新增或改动的文件会停止清理。清理后可重新安装或导入。" : remove ?
      (mode === "discard" ? message + " 预计释放 " + fmtBytes(item.partial_bytes) :
        "预计释放 " + fmtBytes(item.installed?.bytes ?? item.bytes) + "。影响" +
        (item.qwen ? "该项对应的 Qwen 功能" : item.fast ? "faster-whisper 转写，需要重新安装该项才能继续使用" : item.provider ? effect(item) : "使用该模型的转写") + "。保留外部原件和其他组件。") :
      (item.provider || item.fast || item.qwen) && !file ? "将下载 " + fmtBytes(size) + " 并校验 SHA-256。" : message),
    ...details,
    !item.fast && !item.qwen && !item.provider && !remove && h("p", {}, runtime
      ? "需要匹配版本的 Windows x64 运行库。解压另需 " + fmtBytes(item.unpacked) + "，不包含模型。"
      : "本机 CPU 可运行，转写还需 Whisper 运行库与 FFmpeg。较大的模型需要更多内存。"),
    !runtime && !remove && item.bytes > 0 && h("p", {}, "校验通过后会替换现有的用户模型。"),
    h("p", { class: "model-directory" }, directory),
    h("div", { class: "model-actions" }, cancel, confirm)
  );
  panel.body.scrollTop = 0;
  cancel.focus({ preventScroll: true });
}

function repairActions(item, data, actions) {
  if (item.repairable) {
    if (item.name !== "whisper-runtime") {
      actions.append(button("清理残留", () => confirmAction(item, data, "remove")));
    } else if (desktop) {
      actions.append(button("退出并清理残留", () => cleanup(true, showError)));
    }
  }
  actions.append(button("重新检查", async event => {
    panel.message.hidden = true;
    event.currentTarget.disabled = true;
    await fetchCapabilities(true).catch(() => {});
    window.dispatchEvent(new Event("toolbox:models"));
    await refresh();
  }, "btn-ghost"));
}

function row(item, data) {
  const runtime = item.name === "whisper-runtime";
  const actions = h("div", { class: "model-actions" });
  if (item.needs_repair) {
    repairActions(item, data, actions);
  } else if ((item.fast || item.qwen) && item.installed) {
    actions.append(button("卸载", () => confirmAction(item, data, "remove"), "btn-ghost"));
  } else if (runtime && item.installed) {
    if (desktop) actions.append(button("退出并卸载运行库", () => cleanup(true, showError)));
  } else if (item.qwen && !item.compatible) {
    actions.append(h("span", {}, "需 Windows x64 桌面版"));
  } else if (item.qwen || item.fast || runtime || (data.package_available && (!item.bytes || item.removable))) {
    const pieces = item.pieces || [];
    const file = h("input", { type: "file", multiple: !!pieces.length,
      accept: item.qwen ? ".whl,.json,.txt,.safetensors" : pieces.length ? ".zip,.whl" : runtime || item.fast ? ".zip" : ".pt", hidden: true,
      onChange: () => {
        if (!file.files.length) return;
        if (!pieces.length) return confirmAction(item, data, "file", file.files[0]);
        const parts = pieces.map(piece => [...file.files].find(f => f.name === piece.filename && f.size === piece.size));
        if (!parts.every(Boolean) || file.files.length !== parts.length) {
          const missing = pieces.filter((_, i) => !parts[i]).map(p => p.filename);
          return showError(new Error(item.qwen ? "请选择该组件的 " + pieces.length + " 个原文件。缺失或大小不符：" +
            (missing.slice(0, 3).join("、") || "请移除多选的文件") : "请同时选择三个原始文件 " + pieces.map(piece => piece.filename).join("、")));
        }
        confirmAction(item, data, "file", { parts, size: item.size, name: item.qwen ? displayName(item) : "运行库 ZIP 和两个 WHL" });
      } });
    const label = item.partial_bytes ? "继续下载" : item.cached ? "重新安装" : "安装";
    actions.append(file, button(label, () => confirmAction(item, data, "download")),
      button(item.qwen ? "导入文件" : pieces.length ? "导入三个文件" : "导入", () => { file.value = ""; file.click(); }, "btn-ghost"));
  }
  if (item.removable) actions.append(button("卸载", () => confirmAction(item, data, "remove"), "btn-ghost"));
  if (item.partial_bytes) actions.append(button("清除临时文件", () => confirmAction(item, data, "discard"), "btn-ghost"));
  const info = item.fast || item.qwen ? (item.installed ? "占用 " + fmtBytes(item.bytes) : "下载 " + fmtBytes(item.size)) : runtime ? "CPU 版 · " + fmtBytes(item.bytes) : labels[item.name] + " · 约 " + fmtBytes(item.size_mb * 1024 ** 2);
  const state = [(runtime || item.fast || item.qwen) && item.installed && "已安装", data.current === item.name && "已加载", item.bundled && "内置", item.removable && (item.origin === "file" ? "已导入 · 已安装" : "已安装"), !item.fast && !item.qwen && !runtime && item.bytes && !item.removable && "外部或未登记 · 保留"].filter(Boolean);
  return h("section", { class: "model-row", "data-model": item.name },
    h("div", {}, h("strong", {}, displayName(item)),
      item.needs_repair ? h("span", { class: "model-badge" }, "需要修复") :
        state.length ? h("span", { class: "model-badge" }, state.join(" · ")) : null,
      item.needs_repair && h("p", { class: "model-directory" }, item.repair_message,
        !item.repair_message.includes(item.directory) && " " + item.directory),
      h("p", {}, info), item.partial_bytes ? h("p", { class: "model-partial" }, "可续传 · 已下载 " + fmtBytes(item.partial_bytes)) : null),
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

function modelList(data) {
  const fast = data.fast || [];
  const qwen = data.qwen || [];
  const runtime = data.runtime && (!data.package_available || data.runtime.installed || data.runtime.needs_repair) ? [data.runtime] : [];
  const original = [...runtime, ...data.models];
  const items = [...qwen, ...fast, ...original];
  const installed = item => item.installed || item.cached || item.bundled;
  const available = item => !item.needs_repair && !installed(item) && ((item.qwen && item.compatible) || item.fast || item === data.runtime || (data.package_available && !item.bytes));
  const filters = [
    ["all", "全部", () => true],
    ["installed", "已安装", installed],
    ["available", "可安装", available],
    ["partial", "未完成", item => item.partial_bytes > 0],
    ...(items.some(i => i.needs_repair) ? [["repair", "需要修复", item => item.needs_repair]] : []),
  ];
  if (!filters.some(([key]) => key === panel.filter)) panel.filter = "all";
  const include = filters.find(([key]) => key === panel.filter)[2];
  const matches = items.filter(include);
  const controls = h("div", { class: "model-filters", role: "group", "aria-label": "筛选模型和运行库" });
  for (const [key, label, test] of filters) {
    const control = button(label + " " + items.filter(test).length, () => {
      panel.filter = key;
      renderList(data);
      panel.body.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
    }, "btn-ghost");
    control.setAttribute("aria-pressed", String(panel.filter === key));
    controls.append(control);
  }
  const usage = data.models.reduce((sum, model) => sum + (model.bytes || 0), 0);
  const missing = fast.filter(item => !item.installed).map(displayName);
  return [
    h("div", { class: "model-directory model-storage" },
      h("details", {}, h("summary", {}, h("strong", {}, "原版模型目录 · 已用 " + fmtBytes(usage) +
        (data.free_bytes != null ? " / 可用 " + fmtBytes(data.free_bytes) : ""))),
        h("div", {}, data.cache_directory)),
      data.directory_locked ? h("span", {}, "目录由 TOOLBOX_WHISPER_DIR 指定")
        : button("更换目录", () => changeDirectory(data), "btn-ghost")),
    controls,
    !matches.length && h("p", { class: "model-empty", role: "status" },
      panel.filter === "partial" ? "没有未完成的下载。" : "没有符合条件的模型或运行库。"),
    ...(qwen.some(include) ? [
      h("h3", {}, "Qwen3-ASR · 本地转写"),
      h("p", {}, data.qwen_ready ? "转写已就绪。按需安装字幕对齐和 NVIDIA 加速组件。" :
        "先安装运行库和识别模型。生成字幕还需对齐模型。组件均保存在应用数据目录。"),
      ...qwen.filter(include).map(item => row(item, data)),
    ] : []),
    ...(fast.some(include) ? [
      h("h3", {}, "faster-whisper · 可选加速"),
      h("p", {}, (missing.length ? "还需安装 " + missing.join("、") : "加速转写已就绪") +
        "。保存在应用数据目录，不随原版模型迁移。"),
      ...fast.filter(include).map(item => row(item, data)),
    ] : []),
    ...(original.some(include) ? [
      h("h3", {}, "原版 Whisper"),
      h("p", {}, data.package_available ? "Whisper 运行库已就绪。选择模型不会下载文件。"
        : data.runtime ? "请先安装语音运行库，或导入同版本的运行库 ZIP。模型需另行选择。"
          : "当前环境缺少 Whisper 运行库，请使用 Whisper 便携版或在源码环境安装 requirements-whisper.txt。"),
      ...original.filter(include).map(item => row(item, data)),
    ] : []),
  ];
}

function renderList(data) {
  const { body, components } = panel;
  delete body.dataset.job;
  const content = components ? renderComponents(data, panel.focus, { button, confirmAction, showError, repairActions,
    change: () => { panel.message.hidden = true; notifyChange(); refresh(); } }) : modelList(data);
  body.replaceChildren(...content.filter(Boolean));
  const job = data.job;
  if (!job?.message) return;
  const target = [...body.querySelectorAll(".model-row")].find(el =>
    (el.dataset.component || el.dataset.model) === job.name);
  if (!target && (components || job.name !== "directory")) return;
  const notice = h("div", { class: "model-notice", role: "status" }, job.message);
  if (target && job.status === "error" && job.source === "download") {
    notice.append(target);
  }
  body.prepend(notice);
}

export function openModels(view, focus) {
  if (panel) return;
  const body = h("div", { class: "model-body" }, "正在读取本机模型…");
  const message = h("p", { role: "alert", hidden: true });
  const tabs = h("div", { class: "model-actions" });
  const dialog = h("dialog", { class: "engine-dialog model-dialog", "aria-labelledby": "models-title" },
    h("div", { class: "engine-heading" },
      h("h2", { id: "models-title" }, "模型管理"),
      tabs,
      button("关闭", () => dialog.close(), "btn-ghost")),
    message, body
  );
  panel = { dialog, body, message, components: view === "components", focus, filter: "all" };
  const title = dialog.querySelector("h2");
  function switchView(components) {
    if (pending) return;
    panel.components = components;
    title.textContent = components ? "组件管理" : "模型管理";
    message.hidden = true;
    switchButton.textContent = components ? "语音模型" : "外部组件";
    delete body.dataset.job;
    body.replaceChildren("正在读取本机状态…");
    refresh();
  }
  const switchButton = button("", () => switchView(!panel.components));
  tabs.append(switchButton);
  if (desktop) tabs.append(button("清理本机数据", () => cleanup(false, showError), "btn-ghost"));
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
