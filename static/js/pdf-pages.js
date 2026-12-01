import { h } from "./ui.js";
import { fetchMultipart } from "./api.js";

const VISIBLE_PAGES = 12;

async function readPreview(file, signal, onRecord) {
  const form = new FormData();
  form.append("file", file);
  const response = await fetchMultipart("/api/pdf/pages/preview", form, { signal });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || "无法读取 PDF，请重试。");
  }
  let pending = "";
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    const lines = (pending + chunk).split("\n");
    pending = lines.pop();
    for (const line of lines) onRecord(JSON.parse(line));
  }
}

export function buildPdfPages(onChange) {
  let file = null;
  let request = null;
  let pages = [];
  let total = 0;
  let offset = 0;
  const previews = new Map();
  const visibleImages = new Map();
  const panel = h("section", { class: "pdf-pages", "aria-label": "页面顺序", hidden: true });
  const status = h("p", { class: "field-note", role: "status" });
  const list = h("ol", { class: "pdf-page-grid", "aria-label": "导出页序" });
  const summary = h("span", { class: "muted" });
  const previous = h("button", { class: "btn btn-secondary", type: "button", onClick: () => showGroup(-VISIBLE_PAGES) }, "上一组");
  const next = h("button", { class: "btn btn-secondary", type: "button", onClick: () => showGroup(VISIBLE_PAGES) }, "下一组");
  const reset = h("button", { class: "btn btn-secondary", type: "button", onClick: resetPages }, "恢复原始页面");
  const controls = h("div", { class: "pdf-page-tools", hidden: true }, previous, summary, next, reset);
  const retry = h("button", { class: "btn btn-secondary", type: "button", hidden: true, onClick: () => loadPreview(file) }, "重试读取 PDF");
  panel.append(status, retry, controls, list);

  function originalPages() {
    return Array.from({ length: total }, (_, index) => ({ page: index + 1, rotation: 0 }));
  }

  function resetPages() {
    pages = originalPages();
    offset = 0;
    render();
  }

  function showGroup(step) {
    offset += step;
    render();
    if (step < 0 && previous.disabled) next.focus();
    if (step > 0 && next.disabled) previous.focus();
  }

  function render(focusPage, focusAction) {
    visibleImages.clear();
    const end = Math.min(offset + VISIBLE_PAGES, pages.length);
    controls.hidden = pages.length === 0;
    list.start = offset + 1;
    previous.disabled = offset === 0;
    next.disabled = end === pages.length;
    summary.textContent = pages.length ? `第 ${offset + 1}–${end} 项，共保留 ${pages.length} 页` : "";
    let focus = null;
    const rows = pages.slice(offset, end).map((item, index) => {
      const position = offset + index;
      const name = `原第 ${item.page} 页`;
      const image = h("img", { alt: "", hidden: true, style: { rotate: item.rotation + "deg" } });
      const thumbnail = h("div", { class: "pdf-page-thumb" }, image);
      visibleImages.set(item.page, image);
      refreshThumbnail(item.page);

      function action(key, label, title, disabled, perform) {
        const button = h("button", {
          class: "btn btn-secondary", type: "button", disabled,
          "aria-label": name + " " + title, title, onClick: perform,
        }, label);
        if (item.page === focusPage && key === focusAction && !disabled) focus = button;
        return button;
      }

      return h("li", { class: "pdf-page-card", "data-pdf-page": item.page },
        thumbnail,
        h("span", { class: "pdf-page-label" }, name + (item.rotation ? ` · ${item.rotation}°` : "")),
        h("div", { class: "pdf-page-actions" },
          action("up", "↑", "前移", position === 0, () => move(position, -1, "up")),
          action("down", "↓", "后移", position === pages.length - 1, () => move(position, 1, "down")),
          action("rotate", "↻", "顺时针旋转 90 度", false, () => {
            item.rotation = (item.rotation + 90) % 360;
            render(item.page, "rotate");
          }),
          action("remove", "×", "移除", pages.length === 1, () => {
            pages.splice(position, 1);
            const target = Math.min(position, pages.length - 1);
            reveal(target, pages.length > 1 ? "remove" : "rotate");
          }),
        ),
      );
    });
    list.replaceChildren(...rows);
    if (focusPage) (focus || list.querySelector(`[data-pdf-page="${focusPage}"] button:not(:disabled)`))?.focus();
    onChange();
  }

  function refreshThumbnail(page) {
    const image = visibleImages.get(page);
    const preview = previews.get(page);
    if (!image || !preview) return;
    image.src = "data:image/jpeg;base64," + preview;
    image.hidden = false;
  }

  function reveal(position, action) {
    offset = Math.floor(position / VISIBLE_PAGES) * VISIBLE_PAGES;
    render(pages[position].page, action);
  }

  function move(position, delta, action) {
    const destination = position + delta;
    [pages[position], pages[destination]] = [pages[destination], pages[position]];
    reveal(destination, action);
  }

  async function loadPreview(selected) {
    request?.abort();
    const controller = request = new AbortController();
    const { signal } = controller;
    pages = [];
    total = 0;
    offset = 0;
    previews.clear();
    panel.hidden = !selected;
    retry.hidden = true;
    status.textContent = selected ? "正在读取 PDF…" : "";
    render();
    if (!selected) return;

    try {
      await readPreview(selected, signal, (record) => {
        if (signal.aborted) return;
        if (record.error) throw new Error(record.error);
        if (record.total) {
          total = record.total;
          status.textContent = "正在生成缩略图…";
          resetPages();
        } else {
          previews.set(record.page, record.jpeg);
          refreshThumbnail(record.page);
        }
      });
      if (!signal.aborted) status.textContent = total && previews.size === total && [...previews.values()].every(Boolean)
        ? "" : "部分页面无法生成缩略图，可按页码编辑。";
    } catch (error) {
      if (signal.aborted) return;
      status.textContent = error.message || "无法读取 PDF，请重试。";
      retry.hidden = pages.length > 0;
    }
  }

  return {
    panel,
    setFile(selected) {
      if (selected === file) return;
      file = selected;
      loadPreview(file);
    },
    ready: () => pages.length > 0,
    appendEdits: (form) => form.append("pages", JSON.stringify(pages)),
    dispose: () => request?.abort(),
  };
}
