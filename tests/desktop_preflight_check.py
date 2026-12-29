"""Exercise a staged Toolbox.exe with a real large, dual-audio MOV in WebView2.

Run on Windows with FFmpeg and FFprobe available, e.g.
python tests/desktop_preflight_check.py <unpacked Core folder> --upload-mib 500
"""

import argparse
import json
import os
import shutil
import struct
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from _harness import background_run
from desktop_check import free_local_port, open_tool, run_tool, stop
from playwright.sync_api import expect, sync_playwright

MIB = 1024 ** 2
READY = "[data-preflight][data-state=ready]"
PREFLIGHT = "/api/ffmpeg/preflight"
JOBS = "/api/ffmpeg/convert/jobs"


def _probe(path):
    raw = background_run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         check=True, capture_output=True, timeout=30)
    return json.loads(raw.stdout)


def _media(folder, size_mib):
    """Use 1 MiB UYVY frames plus English/Japanese-labelled PCM silence."""
    large, small = folder / "双音轨 大文件.mov", folder / "单音轨.mp4"
    target = size_mib * MIB
    frames = (target - 128 * 1024) // (MIB + 8000)
    args = ["ffmpeg", "-nostdin", "-v", "error", "-n"]
    background_run([
        *args, "-f", "lavfi", "-i", "testsrc2=size=1024x512:rate=24",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
        "-map", "0:v", "-map", "1:a", "-map", "1:a", "-t", f"{frames / 24:.6f}",
        "-c:v", "rawvideo", "-pix_fmt", "uyvy422", "-tag:v", "2vuy", "-c:a", "pcm_s16le",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn", str(large),
    ], check=True, timeout=90)
    # Top off the final partial frame with one legal QuickTime free-space atom.
    remaining = target - large.stat().st_size
    assert 8 <= remaining <= 2 * MIB, remaining
    with large.open("ab") as stream:
        stream.write(struct.pack(">I4s", remaining, b"free"))
        stream.write(bytes(remaining - 8))
    info = _probe(large)
    assert int(info["format"]["size"]) == target
    assert [s["tags"]["language"] for s in info["streams"] if s["codec_type"] == "audio"] == ["eng", "jpn"]
    background_run([*args, "-i", str(large), "-t", "1", "-map", "0:v", "-map", "0:a:0",
                    "-vf", "scale=320:160", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(small)], check=True, timeout=30)
    print("PASS source", target, "bytes,", frames, "video frames, free atom", remaining, "bytes", flush=True)
    return large, small


@contextmanager
def _desktop(stage, data):
    """Only this process and its fresh data directory are in scope for shutdown."""
    port = free_local_port()
    env = dict(os.environ, TOOLBOX_DATA_DIR=str(data), TOOLBOX_WHISPER_DIR=str(data / "models/whisper"),
               WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=(
                   f"--remote-debugging-port={port} --disable-backgrounding-occluded-windows "
                   "--disable-background-timer-throttling --disable-renderer-backgrounding"))
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 0
    process = subprocess.Popen([stage / "Toolbox.exe", "--data-dir", data, "--no-tray"],
                               env=env, cwd=stage, startupinfo=startup)
    try:
        with sync_playwright() as playwright:
            deadline = time.monotonic() + 30
            while True:
                try:
                    browser = playwright.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{port}", is_local=True, timeout=1800)
                    break
                except Exception:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(.25)
            page = browser.contexts[0].pages[0]
            page.wait_for_url("https://toolbox.invalid/**", timeout=20000)
            page.wait_for_selector(".home", timeout=20000)
            yield page, process
    finally:
        if process.poll() is None:
            stop(stage, data, process)


# Observe real native copies and fallback PUTs independently. To reproduce a
# response race, optionally hold one completed request before returning it to JS.
TRACE = """() => {
    const qa = window.preflightQA = {events: [], native: 0, chunkBytes: 0};
    window.chrome.webview.addEventListener("message", ({data}) => {
        if (data.kind === "toolbox-upload-registered" && data.accepted) qa.native++;
        if (data.kind === "toolbox-upload-progress" && !data.done && qa.cancelTransfer) {
            qa.cancelTransfer = false;
            qa.cancelledAt = data.bytes;
            document.querySelector("[data-preflight-cancel]").click();
        }
    });
    const send = window.fetch.bind(window);
    window.fetch = async (url, init) => {
        const path = new URL(url, location.href).pathname;
        const method = init?.method || "GET";
        if (method === "PUT" && path.startsWith("/_toolbox/upload/")) qa.chunkBytes += init.body.byteLength;
        const response = await send(url, init);
        if (method === "GET" || !path.startsWith("/api/ffmpeg/")) return response;
        const json = await response.clone().json();
        const headers = new Headers(init.headers);
        const native = headers.has("X-Toolbox-Native-Upload");
        qa.events.push({path, method, native, status: response.status, code: json.code,
            probe: json.data?.probe_id, task: json.data?.task_id,
            json: (headers.get("Content-Type") || "").startsWith("application/json")});
        if (path === "/api/ffmpeg/preflight" && native && qa.holdNext) {
            qa.holdNext = false;
            await new Promise(resolve => { qa.resume = resolve; });
        }
        if (path.endsWith("/convert/jobs") && qa.cancelJob) {
            qa.cancelJob = false;
            document.querySelector("[data-cancel]").click();
        }
        return response;
    };
}"""


def _copies(data):
    return list((data / "uploads/.toolbox-work").glob("*/preflight_*"))


def _wait_copies(data, expected, timeout=8):
    deadline = time.monotonic() + timeout
    while True:
        copies = _copies(data)
        sizes = sorted(p.stat().st_size for p in copies if p.is_file())
        if sizes == expected:
            return
        if time.monotonic() > deadline:
            raise AssertionError(f"Expected cached sizes {expected}, found {sizes}")
        time.sleep(.1)


def _select(page, path):
    open_tool(page, "qrcode")
    open_tool(page, "convert")
    page.locator("#field-format").select_option("mp4")
    page.locator("#primary-file-input").set_input_files(str(path))
    expect(page.locator("[data-preflight-run]")).to_be_enabled()


def _inspect(page):
    page.locator("[data-preflight-run]").click()
    expect(page.locator(READY)).to_be_visible(timeout=120000)


def _records(page, endpoint):
    return page.evaluate("async url => (await (await fetch(url, {cache:'no-store'})).json()).data.items", endpoint)


def _cancel_transfer(page, data, large):
    _select(page, large)
    page.evaluate("preflightQA.cancelTransfer = true")
    page.locator("[data-preflight-run]").click()
    page.wait_for_function("preflightQA.events.some(e => e.code === 'native_upload_cancelled')", timeout=30000)
    at = page.evaluate("preflightQA.cancelledAt")
    assert 0 < at < large.stat().st_size
    expect(page.locator("[data-preflight-run]")).to_be_enabled()
    _wait_copies(data, [])
    assert not _records(page, "/api/tasks") and not _records(page, "/api/history")
    print("PASS cancel during native preflight copy at", at, "bytes", flush=True)


def _plan_and_convert(page, data, large):
    page.evaluate("Object.assign(preflightQA, {events:[], native:0, chunkBytes:0})")
    _inspect(page)
    _wait_copies(data, [large.stat().st_size])
    if not page.locator(".media-options").evaluate("node => node.open"):
        page.locator(".media-options summary").click()
    expect(page.locator("#field-audio_track option")).to_have_count(3)
    for selector, value in (("audio_track", "2"), ("resolution", "480"), ("profile", "compatible")):
        with page.expect_response(lambda r: r.url.endswith(PREFLIGHT) and r.request.method == "POST") as event:
            page.locator("#field-" + selector).select_option(value)
        assert event.value.ok
        expect(page.locator(READY)).to_be_visible()
    page.locator("#field-trim").select_option("exact")
    page.get_by_label("起点（秒）").fill("0.25")
    with page.expect_response(lambda r: r.url.endswith(PREFLIGHT) and r.request.method == "POST") as event:
        page.get_by_label("终点（秒）").fill("1.75")
    assert event.value.ok
    expect(page.locator(READY)).to_be_visible()
    preview = page.locator(READY).inner_text()
    run_tool(page)
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=90000)
    events, native, chunks = page.evaluate("[preflightQA.events, preflightQA.native, preflightQA.chunkBytes]")
    plans = [e for e in events if e["path"] == PREFLIGHT]
    jobs = [e for e in events if e["path"] == JOBS]
    assert native == 1 and chunks < 65536, (native, chunks, events)
    assert len(plans) >= 5 and plans[0]["native"] and all(e["json"] for e in plans[1:]), plans
    assert len(jobs) == 1 and jobs[0]["status"] == 202 and not jobs[0]["native"], jobs
    tasks = _records(page, "/api/tasks")
    history = _records(page, "/api/history")
    assert len(tasks) == len(history) == 1 and tasks[0]["status"] == "done"
    assert "probe_id" not in tasks[0]["params"]
    output = data / "output/conversions" / history[0]["files"][0]["name"]
    actual = _probe(output)
    video = next(s for s in actual["streams"] if s["codec_type"] == "video")
    audio = [s for s in actual["streams"] if s["codec_type"] == "audio"]
    assert len(audio) == 1 and audio[0]["tags"].get("language") == "jpn", audio
    assert abs(float(actual["format"]["duration"]) - 1.5) < .15, actual["format"]
    assert video["width"] <= 853 and video["height"] <= 480
    assert str(video["width"]) in preview and str(video["height"]) in preview, preview
    _wait_copies(data, [])
    print("PASS one native copy,", len(plans) - 1, "JSON updates,", chunks, "staged bytes,",
          video["width"], video["height"], actual["format"]["duration"], "s, Japanese-labelled track", flush=True)


def _cancel_job(page, data, large):
    _select(page, large)
    _inspect(page)
    page.evaluate("preflightQA.cancelJob = true")
    run_tool(page)
    expect(page.locator("[data-status]")).to_contain_text("转换已取消", timeout=30000)
    tasks = _records(page, "/api/tasks")
    assert len(tasks) == 2 and tasks[0]["status"] == "cancelled", tasks
    assert len(_records(page, "/api/history")) == 1
    assert len(list((data / "output/conversions").glob("*.mp4"))) == 1
    _wait_copies(data, [])
    print("PASS cancel after lease transfer; no new output or history", flush=True)


def _switch(page, data, large, small):
    _select(page, large)
    page.evaluate("preflightQA.holdNext = true")
    page.locator("[data-preflight-run]").click()
    page.wait_for_function("typeof preflightQA.resume === 'function'", timeout=120000)
    _wait_copies(data, [large.stat().st_size])
    page.locator(".file-queue-remove").click()
    page.locator("#primary-file-input").set_input_files(str(small))
    _inspect(page)
    page.evaluate("preflightQA.resume()")
    _wait_copies(data, [small.stat().st_size])
    expect(page.locator(READY)).to_be_visible()
    expect(page.locator("#field-audio_track option")).to_have_count(2)
    page.locator("[data-preflight-cancel]").click()
    _wait_copies(data, [])
    print("PASS stale reply after source switch and explicit release", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("--upload-mib", type=int, default=500)
    args = parser.parse_args()
    stage = args.stage.resolve()
    if os.name != "nt" or not (stage / "Toolbox.exe").is_file() or not 64 <= args.upload_mib <= 500:
        parser.error("Expected a staged Windows build and 64–500 MiB")
    background_run([stage / "Toolbox.exe", "--runtime-check"], check=True, timeout=15)
    with tempfile.TemporaryDirectory(prefix="toolbox-preflight-", ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        if shutil.disk_usage(root).free < (5 * args.upload_mib + 512) * MIB:
            raise RuntimeError("Insufficient temporary disk space for isolated WebView2 and multipart copies")
        data = root / "data"
        large, small = _media(root, args.upload_mib)
        samples = [(p, p.stat().st_size, p.stat().st_mtime_ns) for p in (large, small)]
        with _desktop(stage, data) as (page, _):
            page.evaluate(TRACE)
            _cancel_transfer(page, data, large)
            _plan_and_convert(page, data, large)
            _cancel_job(page, data, large)
            _switch(page, data, large, small)
            _select(page, small)
            _inspect(page)
            _wait_copies(data, [small.stat().st_size])
        _wait_copies(data, [])
        print("PASS normal desktop exit reclaimed the open preview", flush=True)
        with _desktop(stage, data) as (page, process):
            _select(page, small)
            _inspect(page)
            _wait_copies(data, [small.stat().st_size])
            marker = _copies(data)[0].with_name("keep-me.txt")
            marker.write_bytes(b"unrelated")
            process.kill()  # Only this script's disposable instance.
            process.wait(timeout=10)
        _wait_copies(data, [small.stat().st_size])
        with _desktop(stage, data) as (page, _):
            _wait_copies(data, [])
            assert marker.read_bytes() == b"unrelated"
            assert len(_records(page, "/api/history")) == 1
            assert not _records(page, "/api/tasks")
        for path, size, modified in samples:
            assert (path.stat().st_size, path.stat().st_mtime_ns) == (size, modified)
        print("PASS forced-exit restart reclaimed the probe, preserving unrelated data and sources", flush=True)


if __name__ == "__main__":
    main()
