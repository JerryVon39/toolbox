"""Exercise cancellation in a staged Windows build with real WebView2 and FFmpeg.

Usage: python tests/rc5_desktop_check.py <unpacked Core directory>
"""
import argparse
import os
import subprocess
import tempfile
import time
import wave
from pathlib import Path

from desktop_check import free_local_port, open_tool, run_tool, stop
from playwright.sync_api import expect, sync_playwright

# Use real traffic. Click synchronously on the first relevant event, even on
# machines where a 48 MiB copy is faster than a Playwright driver round trip.
INSTALL_PROBE = """() => {
    const host = window.chrome.webview;
    const original = window.fetch.bind(window);
    const jobs = "/api/ffmpeg/convert/jobs";
    window.audit = {};
    function cancel() {
        if (audit.clicked) return;
        const batch = audit.mode === "batch";
        const button = batch ? [...document.querySelectorAll(".batch-panel button")]
            .find(b => b.textContent === "取消当前") : document.querySelector("[data-cancel]");
        if (!button || button.disabled) return;
        audit.clicked = true;
        button.click();
        audit.pending = document.querySelector(batch ? ".batch-state" : "[data-status]").textContent;
    }
    host.addEventListener("message", ({data}) => {
        if (data.kind === "toolbox-upload-registered" && !audit.clicked) audit.native = data.accepted;
        if (data.kind !== "toolbox-upload-progress") return;
        if (!data.done && ["disk", "batch"].includes(audit.mode) && !audit.clicked) {
            audit.bytes = data.bytes;
            cancel();
        }
        if (data.done && audit.mode === "race") cancel();
    });
    window.fetch = async (url, options) => {
        const response = await original(url, options);
        if (options?.method === "PUT" && url.startsWith("/_toolbox/upload/") && audit.mode === "memory")
            cancel();
        if (url === jobs && options?.method === "POST" && response.status === 202 && audit.mode === "late") {
            // Hold a real acknowledgement until publication, then cancel.
            const {task_id} = (await response.clone().json()).data;
            for (let i = 0; i < 200; i++) {
                const state = (await (await original(jobs + "/" + task_id)).json()).data;
                if (state.status === "done") break;
                await new Promise(resolve => setTimeout(resolve, 50));
            }
            cancel();
        }
        if (url.startsWith(jobs + "/") && options?.method === "DELETE") audit.stopped = url.split("/").pop();
        return response;
    };
}"""


def make_wav(path, size):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
        for _ in range(size):
            stream.writeframesraw(bytes(1024**2))


def verify(page, data, expected):
    tasks, history = page.evaluate("""async () => Promise.all(["/api/tasks", "/api/history"].map(
        async path => (await (await fetch(path, {cache:"no-store"})).json()).data.items))""")
    assert [(task["filename"], task["status"]) for task in tasks] == expected, tasks
    files = [file["name"] for row in history for file in row["files"]]
    outputs = sorted(p.name for p in (data / "output/conversions").iterdir() if p.is_file())
    assert sorted(files) == outputs and len(files) == sum(status == "done" for _, status in expected), files
    for folder in ("uploads", "output/.toolbox-work"):
        pending = [p for p in (data / folder).rglob("*") if p.is_file() and p.name != ".lease"]
        assert not pending, pending
    return tasks


def exercise(page, data):
    large = data.parent / "probe.wav"
    small = data.parent / "next.wav"
    make_wav(large, 48)
    make_wav(small, 1)
    open_tool(page, "convert")
    expected = []
    for mode in ("disk", "memory", "race", "late", "batch"):
        page.reload()
        page.wait_for_selector("#primary-file-input", state="attached")
        page.evaluate(INSTALL_PROBE)
        page.evaluate("mode => { audit.mode = mode; }", mode)
        page.locator("#field-format").select_option("flac")
        source = [large, small] if mode == "batch" else small if mode == "late" else large
        if mode == "memory":
            source = {"name": "memory.wav", "mimeType": "audio/wav", "buffer": small.read_bytes()}
        page.locator("#primary-file-input").set_input_files(source)
        run_tool(page)
        if mode == "batch":
            rows = page.locator(".batch-panel li[data-state]")
            expect(rows.nth(0)).to_have_attribute("data-state", "cancelled", timeout=15000)
            expect(rows.nth(1)).to_have_attribute("data-state", "done", timeout=15000)
            expected.insert(0, (small.name, "done"))
        elif mode == "late":
            expect(page.locator("[data-status]")).to_contain_text("成品已保留", timeout=15000)
            expected.insert(0, (small.name, "done"))
        else:
            expect(page.locator("[data-status]")).to_contain_text("转换已取消", timeout=15000)
            if mode == "race":
                expected.insert(0, (large.name, "cancelled"))
        trace = page.evaluate("audit")
        assert trace.get("clicked") and "正在取消" in trace["pending"], trace
        assert bool(trace.get("native")) == (mode != "memory"), trace
        tasks = verify(page, data, expected)
        if mode in ("late", "race"):
            assert trace.get("stopped") == tasks[0]["task_id"], trace
        print("PASS", mode, trace, flush=True)
        if mode == "disk":
            page.evaluate("audit = {}")
            run_tool(page)
            expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=20000)
            expected.insert(0, (large.name, "done"))
            verify(page, data, expected)
            print("PASS immediate retry", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    stage = parser.parse_args().stage.resolve()
    exe = stage / "Toolbox.exe"
    if os.name != "nt" or not exe.is_file():
        parser.error("Expected a staged Windows Toolbox.exe")
    subprocess.run([exe, "--runtime-check"], check=True, timeout=10)
    with tempfile.TemporaryDirectory(prefix="toolbox-cancel-", ignore_cleanup_errors=True) as folder:
        data = Path(folder) / "data"
        data.mkdir()
        sentinel = data / ".write-test"
        sentinel.write_bytes(b"existing")
        port = free_local_port()
        env = dict(os.environ, TOOLBOX_DATA_DIR=str(data), WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=(
            f"--remote-debugging-port={port} --disable-backgrounding-occluded-windows "
            "--disable-background-timer-throttling --disable-renderer-backgrounding"))
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        process = subprocess.Popen([exe, "--data-dir", data, "--no-tray"], env=env, cwd=stage, startupinfo=startup)
        try:
            with sync_playwright() as playwright:
                deadline = time.monotonic() + 30
                while True:
                    try:
                        browser = playwright.chromium.connect_over_cdp(
                            f"http://127.0.0.1:{port}", is_local=True, timeout=1600)
                        break
                    except Exception:
                        if process.poll() is not None or time.monotonic() > deadline:
                            raise
                        time.sleep(.25)
                page = browser.contexts[0].pages[0]
                page.wait_for_url("https://toolbox.invalid/**", timeout=20000)
                page.wait_for_selector(".home", timeout=20000)
                assert sentinel.read_bytes() == b"existing"
                exercise(page, data)
        finally:
            stop(stage, data, process)


if __name__ == "__main__":
    main()
