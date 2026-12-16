"""WebView2 acceptance of optional fast packages using local files."""
import json
import sys
import tempfile
import time
from pathlib import Path

import desktop_check as desktop
from playwright.sync_api import expect, sync_playwright


def check(stage, assets, sample, data, wheels=None):
    port = desktop.free_local_port()
    process = desktop.launch(stage, data, port)
    try:
        with sync_playwright() as driver:
            deadline = time.monotonic() + 30
            while True:
                try:
                    browser = driver.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{port}", timeout=1500, is_local=True)
                    page = browser.contexts[0].pages[0]
                    break
                except Exception:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(.25)
            page.wait_for_selector(".home", timeout=20000)
            page.locator("#sidebar [data-models-open]").click()
            dialog = page.locator(".model-dialog")
            for name in ("faster-runtime", "faster-base"):
                row = dialog.locator(f'[data-model="{name}"]')
                package = next(assets.glob(f"Toolbox-*-{name}-x64.zip"))
                spec = json.loads((stage / "toolbox/fast-assets.json").read_text("ascii"))[name]
                files = [str((wheels or assets) / part["filename"]) for part in spec.get("wheels", [])]
                row.locator("input").set_input_files([*files, str(package)])
                dialog.get_by_role("button", name="确认导入").click()
                expect(row).to_contain_text("已安装", timeout=120000)
                print("PASS WebView import", name, flush=True)
            page.keyboard.press("Escape")
            desktop.open_tool(page, "transcribe")
            model = page.locator("#field-model")
            model.select_option("faster-base")
            expect(page.locator("#field-device")).to_be_visible()
            page.locator("#field-device").select_option("cpu")
            page.locator("#primary-file-input").set_input_files(str(sample))
            desktop.run_tool(page)
            expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=120000)
            file = next((data / "output/transcriptions").glob("*.json"))
            result = json.loads(file.read_text("utf-8"))
            assert result["device"] == "cpu" and result["engine"] == "faster-whisper"
            assert "-->" in file.with_suffix(".srt").read_text("utf-8")
            print("PASS WebView transcription and subtitles")
    finally:
        desktop.stop(stage, data, process)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root:
        check(*(Path(p).resolve() for p in sys.argv[1:4]), Path(root),
              Path(sys.argv[4]).resolve() if len(sys.argv) > 4 else None)
