"""Exercise retry, checksum recovery and real attachment downloads in the workbench."""
import hashlib
import io
import json
import tempfile
import wave
from pathlib import Path

from _harness import background_run
from playwright.sync_api import expect
from workbench_check import navigate


def _wav(frames):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(bytes(frames * 2))
    return out.getvalue()


def numbered_downloads(page):
    """Two local inputs with identical names but different durations. Also used on WebView2."""
    navigate(page, "qrcode")
    navigate(page, "convert")
    page.locator("#field-format").select_option("wav")
    sizes = [4000, 8000]
    with tempfile.TemporaryDirectory() as directory:
        sources = []
        for i, frames in enumerate(sizes):
            source = Path(directory) / str(i) / "同名 录音.wav"
            source.parent.mkdir()
            source.write_bytes(_wav(frames))
            sources.append(str(source))
        page.locator("#primary-file-input").set_input_files(sources)
        page.locator("[data-run]").click()
        queue = page.locator(".batch-panel")
        expect(queue.locator("li[data-state=done]")).to_have_count(2, timeout=30000)
        page.reload()
        links = queue.locator("a[download]")
        expect(links).to_have_count(2, timeout=20000)
        for i, expected in enumerate(sizes):
            with page.expect_download(timeout=20000) as received:
                links.nth(i).click(no_wait_after=True)
            download = received.value
            assert download.suggested_filename == f"{i+1:02d}-同名 录音.wav", download.suggested_filename
            with wave.open(str(download.path()), "rb") as audio:
                assert audio.getnframes() == expected
        queue.get_by_text("清空队列").click()


def checksum_resume(page):
    navigate(page, "checksum")
    calls = []
    held = []
    endpoint = "**/api/tools/checksum"

    def hold_second(route):
        calls.append(route.request.post_data_buffer)
        response = route.fetch()
        assert response.ok and response.json()["data"]["digests"]["sha256"]
        if len(calls) == 2:
            held.append(route)
            page.evaluate("window.checksumResponsePending = true")
        else:
            route.fulfill(response=response)

    page.route(endpoint, hold_second)
    try:
        files = [{"name": f"check{i}.bin", "mimeType": "application/octet-stream", "buffer": data}
                 for i, data in enumerate((b"completed", b"interrupted", b"pending"))]
        page.locator("#primary-file-input").set_input_files(files)
        page.locator("[data-run]").click()
        panel = page.locator(".batch-panel")
        expect(panel.locator("li[data-state=done]")).to_have_count(1)
        expect(panel.locator("li[data-state=uploading]")).to_contain_text("check1.bin")
        page.wait_for_function("window.checksumResponsePending === true")
        assert len(calls) == 2
        page.reload()
        held.pop().abort()
        expect(panel.locator("li[data-state=missing]")).to_have_count(2)
        expect(panel).not_to_contain_text("任务中心")
        with page.expect_download() as received:
            panel.get_by_text("导出校验清单").click()
        report = json.loads(Path(received.value.path()).read_text("utf8"))
        assert [row["status"] for row in report] == ["success", "incomplete", "incomplete"]
        assert report[0]["sha256"] == hashlib.sha256(files[0]["buffer"]).hexdigest()
        assert report[1]["sha256"] is None and len(calls) == 2
        panel.locator("li[data-state=missing] input").first.set_input_files(files[1])
        panel.get_by_text("继续队列").click()
        expect(panel.locator("li[data-state=done]")).to_have_count(2)
        assert len(calls) == 3 and b"check1.bin" in calls[2]
        panel.get_by_text("清空队列").click()
    finally:
        page.unroute(endpoint)


def deleted_results(page):
    navigate(page, "convert")
    source = {"name": "removed-281.wav", "mimeType": "audio/wav", "buffer": _wav(3200)}
    page.locator("#field-format").select_option("wav")
    page.locator("#primary-file-input").set_input_files(source)
    with page.expect_response("**/api/ffmpeg/convert/jobs") as submission:
        page.locator("[data-run]").click()
    task_id = submission.value.json()["data"]["task_id"]
    file = page.locator(".result-card .file-row a[download]").first
    expect(file).to_be_visible(timeout=20000)
    path = file.get_attribute("href").split("?")[0]
    assert page.evaluate("async p => (await fetch(p, {method:'DELETE'})).ok", path)
    page.locator("#tasksBtn").click()
    row = page.locator(f'[data-task="{task_id}"]')
    expect(row.locator(".task-state")).to_have_text("结果已删除")
    expect(row.get_by_text("查看结果")).not_to_be_visible()
    row.get_by_text("重选源文件").click()
    row.locator('input[name="file"]').set_input_files(source)
    with page.expect_response("**/api/ffmpeg/convert/jobs") as retried:
        row.get_by_text("确认重试").click()
    assert retried.value.json()["data"]["task_id"] != task_id
    expect(file).to_be_visible(timeout=20000)
    assert file.get_attribute("href").split("?")[0] != path
    _replace_removed_subtitle(page)


def _replace_removed_subtitle(page):
    navigate(page, "subtitle-convert")
    with tempfile.TemporaryDirectory() as directory:
        video = Path(directory) / "short.mp4"
        background_run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=96x96:d=0.5",
                        "-c:v", "libx264", str(video)], check=True, timeout=20)
        recording = {"name": video.name, "mimeType": "video/mp4", "buffer": video.read_bytes()}
    text = b"1\n00:00:00,000 --> 00:00:00,400\nOne\n"
    page.locator("#primary-file-input").set_input_files({"name": "one.srt", "mimeType": "text/plain", "buffer": text})
    page.locator("#field-srt_target").select_option("vtt")
    page.locator("[data-run]").click()
    download = page.locator(".result-card .file-row a[download]").first
    old_caption = download.get_attribute("href").split("?")[0]
    page.locator(".result-card .subtitle-burn-action").first.click()
    page.wait_for_selector('[data-tool="burn-subtitles"]')
    page.locator("#primary-file-input").set_input_files(recording)
    with page.expect_response("**/api/media/burn-subtitles/jobs") as submitted:
        page.locator("[data-run]").click()
    key = submitted.value.json()["data"]["task_id"]
    expect(download).to_be_visible(timeout=20000)
    for path in (old_caption, download.get_attribute("href").split("?")[0]):
        assert page.evaluate("async p => (await fetch(p, {method:'DELETE'})).ok", path)
    page.locator("#tasksBtn").click()
    row = page.locator(f'[data-task="{key}"]')
    row.get_by_text("重选源文件").click()
    expect(row).to_contain_text("原字幕已删除")
    row.locator('input[name="file"]').set_input_files(recording)
    slot = row.locator('input[name="srt"]')
    assert ".vtt" in slot.get_attribute("accept")
    slot.set_input_files({"name": "new.vtt", "mimeType": "text/vtt",
                          "buffer": b"WEBVTT\n\n00:00:00.000 --> 00:00:00.400\nTwo\n"})
    with page.expect_response("**/api/media/burn-subtitles/jobs") as retry:
        row.get_by_text("确认重试").click()
    assert retry.value.status == 202
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=20000)
