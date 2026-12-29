import { h } from "./ui.js";

const SOURCE_CATEGORIES = {
  "subtitle-convert": "media",
  transcribe: "transcriptions",
};
const BURN_ROUTE = "#/tool/burn-subtitles";
export const SUBTITLE_SELECTED_EVENT = "toolbox:subtitle-selected";
let selected = null;

export function subtitleDisplayName(file) {
  return file.download_name || file.name;
}

export function subtitleBurnButton(toolId, file) {
  const category = SOURCE_CATEGORIES[toolId];
  if (!file || !category || category !== file.category || !/\.(srt|vtt|ass|ssa)$/i.test(file.name || "")) {
    return null;
  }
  return h("button", {
    class: "btn btn-ghost btn-sm subtitle-burn-action",
    type: "button",
    onClick: (event) => {
      event.stopPropagation();
      const subtitle = { category, name: file.name, label: subtitleDisplayName(file) };
      if (window.location.hash === BURN_ROUTE) {
        window.dispatchEvent(new CustomEvent(SUBTITLE_SELECTED_EVENT, { detail: subtitle }));
      } else {
        selected = subtitle;
        window.location.hash = BURN_ROUTE;
      }
    },
  }, "用于字幕烧录");
}

export function takeSelectedSubtitle(toolId) {
  const subtitle = toolId === "burn-subtitles" ? selected : null;
  selected = null;
  return subtitle;
}
