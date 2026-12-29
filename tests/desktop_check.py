"""Exercise a staged Toolbox.exe through the real Windows WebView2 runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from _harness import fixture, setup_stdout


def free_local_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def process_tree(root: int) -> dict[int, str]:
    query = (
        "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name "
        "| ConvertTo-Json -Compress"
    )
    result = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", query], creationflags=subprocess.CREATE_NO_WINDOW,
    )
    tree = {root: "Toolbox.exe"}
    rows = json.loads(result)
    while True:
        children = {
            item["ProcessId"]: item["Name"] for item in rows
            if item["ParentProcessId"] in tree
        }
        if children.keys() <= tree.keys():
            return tree
        tree.update(children)


def assert_no_listener(pids: set[int], devtools_port: int | None = None) -> None:
    sockets = subprocess.check_output(
        ["netstat", "-ano"], creationflags=subprocess.CREATE_NO_WINDOW,
    ).decode("ascii", errors="ignore")
    for row in sockets.splitlines():
        parts = row.split()
        if len(parts) != 5 or parts[2] not in {"0.0.0.0:0", "[::]:0"} or not parts[-1].isdigit():
            continue
        if int(parts[-1]) in pids:
            port = int(parts[1].rsplit(":", 1)[-1])
            assert port == devtools_port, f"Toolbox process listening unexpectedly: {row}"


def launch(stage: Path, data: Path, debug_port: int | None = None):
    env = os.environ.copy()
    windows = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(map(str, (windows / "System32", windows)))
    env.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
    if debug_port is not None:
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            f"--remote-debugging-port={debug_port} --disable-backgrounding-occluded-windows "
            "--disable-background-timer-throttling --disable-renderer-backgrounding"
        )
    return subprocess.Popen(
        [str(stage / "Toolbox.exe"), "--data-dir", str(data), "--no-tray"],
        cwd=stage, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def stop(stage: Path, data: Path, process) -> None:
    subprocess.run(
        [str(stage / "Toolbox.exe"), "--data-dir", str(data), "--stop"],
        timeout=20, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    process.wait(timeout=10)


def check_python_isolation(stage: Path, data: Path) -> None:
    """Exercise the real desktop entry point even on CI without uv."""
    foreign = data / "foreign python"
    foreign.mkdir()
    (foreign / "flask.py").write_text("raise ImportError('external Flask loaded')\n", encoding="ascii")
    for key in ("PYTHONHOME", "PYTHONPATH", "TOOLBOX_PORT"):
        env = os.environ.copy()
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env[key] = "invalid" if key == "TOOLBOX_PORT" else str(foreign)
        local = data / key
        probe = subprocess.run(
            [str(stage / "Toolbox.exe"), "--data-dir", str(local), "--verify-backend"],
            cwd=stage, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True, timeout=60,
        )
        assert probe.returncode == 0, (key, probe.returncode, probe.stderr[-500:])
        result = json.loads(probe.stdout)
        assert result["ok"] and result["data"]["app"]["version"], result
        assert (local / "logs").is_dir(), f"{key}: explicit data directory ignored"
        print("PASS packaged backend ignores inherited", key)


def check_normal_launch(stage: Path, data: Path) -> None:
    process = launch(stage, data)
    try:
        deadline = time.monotonic() + 35
        while True:
            tree = process_tree(process.pid)
            names = set(tree.values())
            if {"pythonw.exe", "msedgewebview2.exe"} <= names:
                break
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"Toolbox or WebView2 did not start: {tree}")
            time.sleep(0.3)
        assert_no_listener(set(tree))
        assert not (data / "runtime.json").exists()
        print("PASS regular launch has no TCP listener")
    finally:
        stop(stage, data, process)


def open_tool(page, name: str) -> None:
    page.evaluate("(tool) => { location.hash = '#/tool/' + tool; }", name)
    page.wait_for_selector(f'.tool-view[data-tool="{name}"]')


def upload_fixture(page, name: str) -> None:
    page.locator("#primary-file-input").set_input_files(str(fixture(name)))


def wait_result(page) -> None:
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=30_000)


def run_tool(page) -> None:
    button = page.locator("[data-run]")
    expect(button).to_be_enabled()
    button.evaluate("(target) => target.click()")


def check_large_upload(page, data: Path, size_mib: int) -> None:
    open_tool(page, "checksum")
    path = data / "test-upload.bin"
    digest = hashlib.sha256()
    with path.open("wb") as output:
        block = os.urandom(1024 * 1024)
        for _ in range(size_mib):
            output.write(block)
            digest.update(block)
    page.locator("#primary-file-input").set_input_files(str(path))
    run_tool(page)
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=120_000)
    expect(page.locator(".result-card")).to_contain_text(digest.hexdigest())
    print(f"PASS {size_mib} MiB upload and checksum")


def check_pdf(page) -> None:
    open_tool(page, "pdf-pages")
    upload_fixture(page, "multi.pdf")
    expect(page.locator(".pdf-page-card img:visible")).to_have_count(3, timeout=20_000)
    print("PASS PDF thumbnails through streamed desktop response")

    open_tool(page, "pdf-compress")
    upload_fixture(page, "multi.pdf")
    run_tool(page)
    wait_result(page)
    with page.expect_download(timeout=20_000) as received:
        page.locator(".result-card a[download]").first.click(no_wait_after=True)
    assert Path(received.value.path()).read_bytes().startswith(b"%PDF")
    print("PASS PDF compression and native download")


def check_subtitle_and_media(page) -> None:
    open_tool(page, "subtitle-convert")
    upload_fixture(page, "sample.srt")
    run_tool(page)
    wait_result(page)
    expect(page.locator(".result-title")).to_have_text("sample.ass")
    expect(page.locator(".result-file-preview[open]")).to_have_count(0)
    page.get_by_role("button", name="用于字幕烧录").first.click(no_wait_after=True)
    page.wait_for_selector('[data-tool="burn-subtitles"]')
    expect(page.locator('[data-file-slot="srt"]')).to_contain_text("sample.ass")
    upload_fixture(page, "sample.mp4")
    run_tool(page)
    wait_result(page)
    video = page.locator(".result-card video")
    seek = video.evaluate("""async video => {
        if (!Number.isFinite(video.duration)) await new Promise((resolve, reject) => {
            const deadline = setTimeout(() => reject(new Error("metadata timeout")), 8000);
            video.addEventListener("loadedmetadata", () => { clearTimeout(deadline); resolve(); }, {once: true});
        });
        const offset = video.duration * 0.7;
        await new Promise((resolve, reject) => {
            const deadline = setTimeout(() => reject(new Error("seek timeout")), 8000);
            video.addEventListener("seeked", () => { clearTimeout(deadline); resolve(); }, {once: true});
            video.currentTime = offset;
        });
        const response = await fetch(video.currentSrc, {headers: {Range: "bytes=0-31"}});
        return [offset, video.currentTime, response.status, (await response.arrayBuffer()).byteLength];
    }""")
    assert abs(seek[0] - seek[1]) < 0.1 and seek[2:] == [206, 32], seek
    print("PASS direct ASS handoff, subtitle burn, MP4 seeking and HTTP byte range")


def check_conversion_job(page) -> None:
    open_tool(page, "convert")
    page.locator("#field-format").select_option("mkv")
    upload_fixture(page, "sample.mp4")
    with page.expect_response(lambda response:
            response.request.method == "POST" and response.url.endswith("/api/ffmpeg/convert/jobs")) as submitted:
        run_tool(page)
    assert submitted.value.status == 202
    task_id = submitted.value.json()["data"]["task_id"]
    open_tool(page, "qrcode")
    open_tool(page, "convert")
    expect(page.locator(".result-card a[download]").first).to_be_visible(timeout=30_000)
    task = page.evaluate("""async (id) =>
        (await (await fetch('/api/ffmpeg/convert/jobs/' + id)).json()).data""", task_id)
    assert task["status"] == "done" and task["progress"] == 1, task
    print("PASS desktop background conversion and status polling")


def check_transcription(page, data: Path, sample: Path) -> None:
    open_tool(page, "transcribe")
    models = page.evaluate("async () => (await (await fetch('/api/models')).json()).data")
    assert models["package_available"], "Whisper runtime missing"
    assert any(m["name"] == "base" and m["cached"] for m in models["models"]), "base model missing"
    page.locator("#field-model").select_option("base")
    page.locator("#primary-file-input").set_input_files(str(sample.resolve()))
    run_tool(page)
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=120_000)
    subtitles = list((data / "output" / "transcriptions").glob("*.srt"))
    assert len(subtitles) == 1 and "-->" in subtitles[0].read_text(encoding="utf-8")
    original = subtitles[0].read_bytes()
    page.locator(".result-card").get_by_text("校订字幕", exact=True).first.click()
    editor = page.locator(".subtitle-editor[open]")
    editor.get_by_label("字幕正文").fill("Toolbox revised transcript")
    editor.get_by_text("另存 SRT").click()
    editor.get_by_role("button", name="用于字幕烧录").click(no_wait_after=True)
    page.wait_for_selector('[data-tool="burn-subtitles"]')
    expect(page.locator('[data-file-slot="srt"]')).to_contain_text("_edited_")
    assert subtitles[0].read_bytes() == original
    revised = list((data / "output" / "media").glob("*_edited_*.srt"))
    assert len(revised) == 1 and "Toolbox revised transcript" in revised[0].read_text("utf8")
    upload_fixture(page, "sample.mp4")
    run_tool(page)
    wait_result(page)
    expect(page.locator(".result-card video")).to_be_visible()
    print("PASS pythonw Whisper base transcription, SRT handoff and burn")


def check_startup(stage: Path, data: Path, size_mib: int) -> None:
    """Run the CI probe inside a disposable copy, without a DevTools TCP listener."""
    copy = data.parent / "startup-app"
    shutil.copytree(stage, copy)
    probe = Path(__file__).with_name("desktop_startup.js")
    shutil.copyfile(probe, copy / "static" / "js" / probe.name)
    template = copy / "templates" / "index.html"
    script = f'<script type="module" src="/static/js/{probe.name}?size={size_mib}"></script>'
    html = template.read_text(encoding="utf-8")
    template.write_text(html.replace("</body>", script + "</body>"), encoding="utf-8")
    expected = hashlib.sha256()
    for _ in range(size_mib):
        expected.update(bytes(range(256)) * 4096)
    process = launch(copy, data)
    try:
        deadline = time.monotonic() + 60
        while process.poll() is None and time.monotonic() < deadline:
            prefs = json.loads((data / "preferences.json").read_text(encoding="utf-8"))
            result = prefs.get("params.desktop-check")
            if result is not None:
                assert result.get("digest") == expected.hexdigest(), result
                assert_no_listener(set(process_tree(process.pid)))
                print(f"PASS desktop UI, saved data and {size_mib} MiB in-memory upload without DevTools")
                return
            time.sleep(0.25)
        raise RuntimeError(f"Desktop startup probe did not finish (exit={process.poll()})")
    finally:
        stop(copy, data, process)


def check_webview(stage: Path, data: Path, size_mib: int, startup_only: bool = False,
                  speech_sample: Path | None = None) -> None:
    documents = data / "output" / "documents"
    documents.mkdir(parents=True)
    (documents / "previous.txt").write_text("existing result", encoding="utf-8")
    (data / "preferences.json").write_text('{"theme":"dark"}', encoding="utf-8")
    (documents.parent / ".history.json").write_text(json.dumps({
        "version": 1,
        "items": [{"id": "previous-test", "tool": "pdf-extract", "tool_name": "PDF",
                   "title": "Previous result", "files": [{"category": "documents", "name": "previous.txt"}]}],
    }), encoding="utf-8")
    if startup_only:
        check_startup(stage, data, size_mib)
        return
    devtools = free_local_port()
    process = launch(stage, data, devtools)
    try:
        with sync_playwright() as playwright:
            deadline = time.monotonic() + 30
            while True:
                try:
                    browser = playwright.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{devtools}", timeout=1200, is_local=True,
                    )
                    break
                except Exception:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(0.25)
            context = browser.contexts[0]
            page = context.pages[0]
            page.wait_for_url("https://toolbox.invalid/**", timeout=20_000)
            page.wait_for_selector(".home", timeout=20_000)
            health = page.evaluate("async () => (await (await fetch('/api/health')).json()).data")
            assert health["status"] == "up", health
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            previous = page.evaluate("""async () => {
                const history = await (await fetch("/api/history")).json();
                const file = await (await fetch("/api/files/documents/previous.txt")).text();
                return [history.data.items[0].title, file];
            }""")
            assert previous == ["Previous result", "existing result"]
            print("PASS existing preferences, history and output retained")
            assert_no_listener(set(process_tree(process.pid)) | {health["pid"]}, devtools)
            check_large_upload(page, data, size_mib)
            check_pdf(page)
            check_subtitle_and_media(page)
            check_conversion_job(page)
            if speech_sample:
                check_transcription(page, data, speech_sample)
            import workbench_check
            import next_check
            if speech_sample:
                next_check.speech_batch(page, speech_sample)
                print("PASS batch transcription and archive")
            next_check.checksum_batch(page)
            next_check.video_options(page)
            next_check.webvtt(page)
            print("PASS checksums, clip, track selection, compression and WebVTT")
            workbench_check.editor(page)
            print("PASS WebView2 SRT editing, history and burn")
            workbench_check.batch(page)
            print("PASS WebView2 queue, task list and retry")
            from qa281_results import numbered_downloads
            numbered_downloads(page)
            print("PASS numbered downloads with duplicate input names")
    finally:
        stop(stage, data, process)


def main() -> None:
    setup_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="unpacked Toolbox application directory")
    parser.add_argument("--upload-mib", type=int, default=32)
    parser.add_argument("--speech-sample", type=Path, help="short spoken recording for a build with Whisper and base")
    parser.add_argument("--startup-only", action="store_true", help="check the window, saved data and in-memory upload without DevTools or media engines")
    args = parser.parse_args()
    stage = args.stage.resolve()
    if os.name != "nt" or not (stage / "Toolbox.exe").is_file():
        parser.error("requires Windows and a staged Toolbox.exe")
    if not 1 <= args.upload_mib <= 500:
        parser.error("test upload must range from 1 through 500 MiB")
    if args.speech_sample and (args.startup_only or not args.speech_sample.is_file()):
        parser.error("--speech-sample requires a recording and a full desktop check")
    with tempfile.TemporaryDirectory(prefix="toolbox-native-qa-", ignore_cleanup_errors=True) as workspace:
        data = Path(workspace)
        try:
            check_python_isolation(stage, data)
            check_normal_launch(stage, data / "regular")
            check_webview(stage, data / "diagnostics", args.upload_mib, args.startup_only, args.speech_sample)
        except Exception:
            for log in sorted(data.glob("*/logs/*.log")):
                print(log.name, log.read_text(encoding="utf-8", errors="replace")[-5000:])
            raise


if __name__ == "__main__":
    main()
