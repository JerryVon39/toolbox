// Loaded only by desktop_check.py in its disposable copy of the staged app.
import { getJSON, requestJSON } from "./api.js";

async function waitFor(read, label) {
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline) {
    const result = read();
    if (result) return result;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error("Timed out waiting for " + label);
}

async function check() {
  await waitFor(() => document.querySelector(".home"), "home");
  const health = await getJSON("/api/health");
  const history = await getJSON("/api/history");
  const previous = await (await fetch("/api/files/documents/previous.txt")).text();
  if (health.status !== "up" || document.documentElement.dataset.theme !== "dark"
      || history.items[0]?.title !== "Previous result" || previous !== "existing result") {
    throw new Error("Desktop health or saved data mismatch");
  }

  location.hash = "#/tool/checksum";
  const input = await waitFor(() => document.querySelector("#primary-file-input"), "file input");
  const size = Number(new URL(import.meta.url).searchParams.get("size"));
  const block = Uint8Array.from({ length: 1024 * 1024 }, (_, i) => i % 256);
  const transfer = new DataTransfer();
  transfer.items.add(new File(Array(size).fill(block), "sample.bin"));
  input.files = transfer.files;
  input.dispatchEvent(new Event("change", { bubbles: true }));
  const run = await waitFor(() => document.querySelector("[data-run]:enabled"), "run button");
  run.click();
  const digest = await waitFor(
    () => Array.from(document.querySelectorAll(".result-card .field-val"))
      .map((field) => field.textContent).find((text) => /^[0-9a-f]{64}$/.test(text)),
    "checksum result",
  );
  return { digest };
}

const value = await check().catch((error) => ({ error: String(error) }));
await requestJSON("/api/preferences/params.desktop-check", { method: "PUT", body: { value } });
