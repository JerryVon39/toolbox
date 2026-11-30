/**
 * sanitize.js — allowlist HTML sanitizer for rendered Markdown (no deps).
 *
 * Backend Markdown output is treated as untrusted: only a small set of
 * structural tags survives, `<script>/<style>/<iframe>/<object>/<embed>` are
 * dropped, `on*` handlers and unsafe URL schemes are stripped, and links get
 * safe `rel`/`target`. Used by workspace.js before writing into `.prose`.
 */

const ALLOWED_TAGS = new Set([
  "a", "abbr", "b", "blockquote", "br", "caption", "code", "dd", "del",
  "details", "div", "dl", "dt", "em", "figcaption", "figure", "h1", "h2",
  "h3", "h4", "h5", "h6", "hr", "i", "img", "input", "ins", "kbd", "li",
  "mark", "ol", "p", "pre", "s", "samp", "small", "span", "strong", "sub",
  "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr",
  "u", "ul", "var",
]);

/** Tags removed together with their content (never unwrapped). */
const DANGEROUS_TAGS = new Set([
  "applet", "base", "button", "embed", "form", "frame", "frameset", "iframe",
  "link", "math", "meta", "noscript", "object", "option", "script", "select",
  "style", "svg", "template", "textarea",
]);

const ALLOWED_ATTRS = new Set([
  "align", "alt", "checked", "class", "colspan", "dir", "disabled", "height",
  "href", "lang", "rel", "rowspan", "scope", "src", "start", "target",
  "title", "type", "width",
]);

function safeUrl(raw, { image = false } = {}) {
  const value = String(raw == null ? "" : raw).trim();
  const compact = value.replace(/[\u0000-\u0020\u007f]+/g, "");
  if (!compact) return "";
  if (compact.startsWith("#")) return value;
  if (/^(?:https?:|mailto:)/i.test(compact)) return value;
  if (/^data:/i.test(compact)) {
    // Only raster images are accepted as inline data URIs.
    if (image && /^data:image\/(?:png|jpe?g|gif|webp|bmp);base64,[a-z0-9+/=]+$/i.test(compact)) {
      return value;
    }
    return "";
  }
  if (compact.startsWith("//")) return "https:" + value.replace(/^\/+/, "//");
  // Any other explicit scheme (javascript:, vbscript:, file:, …) is rejected.
  if (/^[a-z][a-z0-9+.-]*:/i.test(compact)) return "";
  return value;
}

function cleanAttributes(el, tag) {
  for (const attr of Array.from(el.attributes)) {
    const name = attr.name.toLowerCase();
    const value = attr.value;
    if (name.startsWith("on") || name === "srcdoc" || name === "formaction" ||
        name === "xlink:href" || name === "srcset" || name === "action") {
      el.removeAttribute(attr.name);
      continue;
    }
    if (!ALLOWED_ATTRS.has(name)) {
      el.removeAttribute(attr.name);
      continue;
    }
    if (name === "href") {
      const url = safeUrl(value);
      if (!url) {
        el.removeAttribute("href");
        continue;
      }
      el.setAttribute("href", url);
      if (/^https?:/i.test(url)) {
        el.setAttribute("rel", "noopener noreferrer");
        el.setAttribute("target", "_blank");
      }
    } else if (name === "src") {
      if (tag !== "img") {
        el.removeAttribute("src");
        continue;
      }
      const url = safeUrl(value, { image: true });
      if (!url) {
        el.removeAttribute("src");
        continue;
      }
      el.setAttribute("src", url);
    } else if (name === "type" && tag === "input") {
      if (value.toLowerCase() !== "checkbox") el.removeAttribute("type");
    }
  }
}

function cleanChildren(parent) {
  for (const node of Array.from(parent.childNodes)) {
    if (node.nodeType === 3) continue; // text node
    if (node.nodeType !== 1) {
      node.remove(); // comments / doctype / processing instructions
      continue;
    }
    const tag = node.tagName.toLowerCase();
    if (DANGEROUS_TAGS.has(tag)) {
      node.remove();
      continue;
    }
    if (!ALLOWED_TAGS.has(tag)) {
      // Unknown but harmless: keep the text content, drop the wrapper.
      node.replaceWith(...Array.from(node.childNodes));
      continue;
    }
    cleanAttributes(node, tag);
    if (!node.isConnected && !node.parentNode) continue;
    if (tag === "input" && node.getAttribute("type") !== "checkbox") {
      node.remove();
      continue;
    }
    if (tag === "img" && !node.getAttribute("src")) {
      node.remove();
      continue;
    }
    if (tag === "a" && !node.getAttribute("href")) {
      // Keep the text, drop the dead link wrapper.
      node.replaceWith(...Array.from(node.childNodes));
      continue;
    }
    cleanChildren(node);
  }
}

/**
 * Return a sanitized HTML string safe to assign to `element.innerHTML`.
 * Empty / non-string input returns "".
 */
export function sanitizeHtml(html) {
  if (typeof html !== "string" || !html.trim()) return "";
  let doc;
  try {
    doc = new DOMParser().parseFromString(
      '<div id="prose-root">' + html + "</div>",
      "text/html"
    );
  } catch {
    return "";
  }
  const root = doc.getElementById("prose-root");
  if (!root) return "";
  cleanChildren(root);
  return root.innerHTML;
}
