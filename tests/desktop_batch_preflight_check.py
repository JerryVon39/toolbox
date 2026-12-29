"""Focused Windows batch-preflight checks for a staged Toolbox.exe.

Usage: python tests/desktop_batch_preflight_check.py <unpacked Core directory>
"""

import argparse
import hashlib
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from _harness import background_run
from desktop_check import open_tool, run_tool
from desktop_preflight_check import (
    JOBS,
    PREFLIGHT,
    TRACE,
    _copies,
    _desktop,
    _probe,
    _records,
    _wait_copies,
)
from playwright.sync_api import expect
from qa281_results import _wav


def _media(root):
    """Same basename, different dimensions. Only the middle two include an attachment."""
    note = root / "notes.txt"
    note.write_text("Toolbox batch preflight", encoding="utf-8")
    videos = []
    for n, width in enumerate((240, 272, 304, 336), 1):
        folder = root / str(n)
        folder.mkdir()
        source = folder / "同名 短片.mkv"
        cmd = [
            "ffmpeg", "-nostdin", "-v", "error", "-n",
            "-f", "lavfi", "-i", f"testsrc2=size={width}x160:rate=20",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "0.6",
            "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le",
        ]
        if n in (2, 3):
            cmd += ["-attach", str(note), "-metadata:s:t:0", "mimetype=text/plain"]
        background_run([*cmd, str(source)], check=True, timeout=20)
        tracks = _probe(source)["streams"]
        assert any(s["codec_type"] == "attachment" for s in tracks) == (n in (2, 3))
        videos.append(source)
    silent = root / "无音轨.mkv"
    background_run(["ffmpeg", "-nostdin", "-v", "error", "-n", "-i", str(videos[0]),
                    "-map", "0:v:0", "-c", "copy", str(silent)], check=True, timeout=15)
    audio = root / "录音.wav"
    audio.write_bytes(_wav(8000))
    return videos, silent, audio


@contextmanager
def _watch_copies(data):
    """Sample the app's own preflight files while the UI is busy converting."""
    finished = threading.Event()
    peak = []

    def monitor():
        while not finished.is_set():
            active = _copies(data)
            if len(active) > len(peak):
                peak[:] = active
            finished.wait(.01)

    worker = threading.Thread(target=monitor, daemon=True)
    worker.start()
    try:
        yield
    finally:
        finished.set()
        worker.join(timeout=2)
    assert len(peak) == 1, peak


def _trace(page, probes, submissions):
    events, native, chunks = page.evaluate("[preflightQA.events, preflightQA.native, preflightQA.chunkBytes]")
    inspected = [e for e in events if e["path"] == PREFLIGHT and e["native"]]
    jobs = [e for e in events if e["path"] == JOBS and e["method"] == "POST"]
    assert native == len(inspected) == probes, events
    assert all(e["status"] == 200 and e["probe"] for e in inspected), events
    assert len(jobs) == submissions and all(e["status"] == 202 and e["json"] and not e["native"] for e in jobs), events
    assert chunks == 0, chunks
    saved = page.evaluate("sessionStorage.getItem('toolbox.conversion-batch') || ''")
    assert all(e["probe"] not in saved for e in inspected)


def _outputs(page, data, positions):
    tasks = _records(page, "/api/tasks")
    history = _records(page, "/api/history")
    assert [task["params"]["batch_index"] for task in reversed(tasks)] == positions, tasks
    assert all(task["status"] == "done" and "probe_id" not in task["params"] for task in tasks), tasks
    assert len(history) == len(positions)
    disk = data / "output/conversions"
    assert len(list(disk.iterdir())) == len(positions)
    for position, item in zip(positions, reversed(history)):
        entry = item["files"][0]
        assert entry["download_name"] == f"{position:02d}-同名 短片.mp4", entry
        movie = _probe(disk / entry["name"])
        assert abs(float(movie["format"]["duration"]) - .6) < .12, movie["format"]
        streams = movie["streams"]
        assert [s["codec_type"] for s in streams] == ["video", "audio"], streams
        assert streams[0]["width"] == 208 + 32 * position, streams[0]
        if position == 2:
            assert any("附件" in text for text in item["warnings"]), item


def _start(page, paths, target="mp4", *, first=False, hold=False):
    page.evaluate("""hold => Object.assign(preflightQA, {
        events: [], native: 0, chunkBytes: 0, holdNext: hold, resume: null,
    })""", hold)
    page.locator("#field-format").select_option(target)
    page.locator("#primary-file-input").set_input_files([str(p) for p in paths])
    toggle = page.locator("[data-preflight-queue]")
    if first:
        expect(toggle).not_to_be_checked()
    toggle.check()
    run_tool(page)
    return page.locator(".batch-panel > ol > li[data-state]")


def _state(rows, index, expected):
    expect(rows.nth(index)).to_have_attribute("data-state", expected, timeout=20000)


def _action(page, label):
    page.locator(".batch-panel").get_by_role("button", name=label, exact=True).click(timeout=8000)


def _review(page, data, videos):
    rows = _start(page, videos, first=True)
    _state(rows, 1, "review")
    _state(rows, 0, "done")
    _state(rows, 2, "pending")
    _state(rows, 3, "pending")
    expect(page.locator(".batch-review")).to_contain_text("附件")
    details = page.locator(".batch-review .batch-plan")
    if not details.evaluate("el => el.open"):
        details.locator("summary").click()
    expect(details.locator('[data-stream="attachment"][data-action="omit"]')).to_be_visible()
    _wait_copies(data, [videos[1].stat().st_size])
    _trace(page, probes=2, submissions=1)
    _outputs(page, data, [1])

    page.locator("[data-review-confirm]").click()
    _state(rows, 2, "review")
    _state(rows, 1, "done")
    _state(rows, 3, "pending")
    _wait_copies(data, [videos[2].stat().st_size])
    _trace(page, probes=3, submissions=2)
    _outputs(page, data, [1, 2])
    page.locator("[data-review-skip]").click()
    _state(rows, 3, "done")
    _state(rows, 2, "skipped")
    _wait_copies(data, [])
    _trace(page, probes=4, submissions=3)
    _outputs(page, data, [1, 2, 4])
    for index in (0, 1, 3):
        with page.expect_download(timeout=15000) as event:
            rows.nth(index).locator("a[download]").click(no_wait_after=True)
        result = event.value
        assert result.suggested_filename == f"{index + 1:02d}-同名 短片.mp4", result.suggested_filename
        assert _probe(result.path())["streams"][0]["width"] == 240 + index * 32
    _action(page, "清空队列")
    print("PASS queued risk review, confirm and skip; real numbered downloads 01, 02, 04", flush=True)


def _blocked(page, data, silent, audio):
    rows = _start(page, [silent, audio], "wav")
    _state(rows, 0, "blocked")
    _state(rows, 1, "pending")
    expect(page.locator("[data-review-confirm]")).not_to_be_visible()
    expect(page.locator(".batch-review")).to_contain_text("音轨")
    _wait_copies(data, [])
    _trace(page, probes=1, submissions=0)
    _outputs(page, data, [1, 2, 4])
    page.locator("[data-review-skip]").click()
    _state(rows, 1, "done")
    _state(rows, 0, "skipped")
    _wait_copies(data, [])
    _trace(page, probes=2, submissions=1)
    history = _records(page, "/api/history")
    assert len(history) == 4
    entry = history[0]["files"][0]
    assert entry["download_name"] == "02-录音.wav", entry
    output = _probe(data / "output/conversions" / entry["name"])
    assert output["streams"][0]["codec_type"] == "audio"
    assert abs(float(output["format"]["duration"]) - .5) < .01
    _action(page, "清空队列")
    print("PASS video without audio blocked; skip kept next WAV at position 02", flush=True)


def _cancel(page, data, videos):
    # Delay only the delivery of a genuine preflight response to the queue.
    # The temporary file and token have already been created by the real app.
    rows = _start(page, videos[:2], hold=True)
    page.wait_for_function("typeof preflightQA.resume === 'function'", timeout=15000)
    _state(rows, 0, "checking")
    _wait_copies(data, [videos[0].stat().st_size])
    _action(page, "停止后续")
    _action(page, "取消当前")
    page.evaluate("preflightQA.resume()")
    _state(rows, 0, "cancelled")
    _state(rows, 1, "pending")
    _wait_copies(data, [])
    _trace(page, probes=1, submissions=0)
    assert len(_records(page, "/api/history")) == 4
    _action(page, "继续队列")
    _state(rows, 1, "review")
    _wait_copies(data, [videos[1].stat().st_size])
    _trace(page, probes=2, submissions=0)
    _action(page, "取消当前")
    _state(rows, 1, "cancelled")
    _wait_copies(data, [])
    _action(page, "清空队列")
    print("PASS cancel in-flight response, stop/resume and cancel unapproved review", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    stage = parser.parse_args().stage.resolve()
    if os.name != "nt" or not (stage / "Toolbox.exe").is_file():
        parser.error("Expected a staged Windows Toolbox.exe")
    background_run([stage / "Toolbox.exe", "--runtime-check"], check=True, timeout=15)
    with tempfile.TemporaryDirectory(prefix="toolbox-batch-preflight-", ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        videos, silent, audio = _media(root)
        before = {p: hashlib.sha256(p.read_bytes()).digest() for p in (*videos, silent, audio)}
        data = root / "data"
        with _desktop(stage, data) as (page, _), _watch_copies(data):
            page.evaluate(TRACE)
            open_tool(page, "convert")
            _review(page, data, videos)
            _blocked(page, data, silent, audio)
            _cancel(page, data, videos)
            rows = _start(page, [videos[1], videos[3]])
            _state(rows, 0, "review")
            _state(rows, 1, "pending")
            _wait_copies(data, [videos[1].stat().st_size])
            _trace(page, probes=1, submissions=0)
            assert len(_records(page, "/api/tasks")) == len(_records(page, "/api/history")) == 4
        _wait_copies(data, [])
        assert len(list((data / "output/conversions").iterdir())) == 4
        assert all(hashlib.sha256(p.read_bytes()).digest() == digest for p, digest in before.items())
        print("PASS peak one active copy, normal exit during review released it; source files unchanged")


if __name__ == "__main__":
    main()
