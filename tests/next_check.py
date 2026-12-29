"""End-to-end batch, editor and video tests added after 2.6.0."""
import hashlib
import json
import os
from pathlib import Path
import wave
import io
from zipfile import ZipFile

from playwright.sync_api import expect

from workbench_check import navigate, fixture


def checksum_batch(page):
    navigate(page, "checksum")
    content = [b"", "校验".encode(), bytes(range(256))*32768]
    page.locator("#primary-file-input").set_input_files([
        {"name":"同名.bin", "mimeType":"application/octet-stream", "buffer":data} for data in content])
    page.locator("[data-run]").click()
    panel = page.locator(".batch-panel")
    expect(panel.locator("li[data-state=done]")).to_have_count(3, timeout=30000)
    page.reload()
    with page.expect_download() as result:
        panel.get_by_text("导出校验清单").click()
    manifest = json.loads(Path(result.value.path()).read_text("utf8"))
    assert len(manifest) == 3
    for i, chunk in enumerate(content):
        row = manifest[i]
        assert row["index"] == i+1 and row["filename"] == "同名.bin"
        assert row["bytes"] == len(chunk) and row["status"] == "success"
        assert row["md5"] == hashlib.md5(chunk).hexdigest()
        assert row["sha256"] == hashlib.sha256(chunk).hexdigest()
    panel.get_by_text("清空队列").click()


def batch_failure(page):
    navigate(page, "checksum")
    calls = []
    path = "**/api/tools/checksum"
    def handler(route):
        calls.append(1)
        if len(calls) == 2:
            route.fulfill(json={"ok":True,"data":{"size_bytes":1,"digests":{}}})
        else:
            route.continue_()
    page.route(path, handler)
    try:
        page.locator("#primary-file-input").set_input_files([str(fixture("sample.txt"))]*3)
        page.locator("[data-run]").dblclick()
        panel = page.locator(".batch-panel")
        expect(panel.locator("li[data-state=done]")).to_have_count(2)
        expect(panel.locator("li[data-state=error]")).to_have_count(1)
        with page.expect_download() as result:
            panel.get_by_text("导出校验清单").click()
        report = json.loads(Path(result.value.path()).read_text("utf8"))
        assert report[1]["status"] == "failed" and report[1]["sha256"] is None
        panel.get_by_text("重试失败项").click()
        expect(panel.locator("li[data-state=done]")).to_have_count(3)
        assert len(calls) == 4
        panel.get_by_text("清空队列").click()
    finally:
        page.unroute(path)


def video_options(page):
    navigate(page, "convert")
    page.locator("#field-format").select_option("mp4")
    page.locator("#primary-file-input").set_input_files(str(fixture("sample.mp4")))
    page.locator(".media-options summary").click()
    page.get_by_text("读取音轨",exact=True).click()
    expect(page.locator("#field-audio_track option")).to_have_count(2)
    page.locator("#field-audio_track").select_option("1")
    page.locator("#field-trim").select_option("exact")
    page.get_by_label("起点（秒）").fill(".25")
    page.get_by_label("终点（秒）").fill("1.5")
    page.locator("#field-profile").select_option("compatible")
    page.locator("#field-resolution").select_option("720")
    page.get_by_text("预览选段", exact=True).click()
    page.wait_for_function("document.querySelector('.media-options video').currentTime > .25")
    page.locator("[data-run]").click()
    expect(page.locator(".result-card")).to_contain_text("时长偏差",timeout=30000)
    expect(page.locator(".result-card")).to_contain_text("体积变化")


def webvtt(page):
    navigate(page,"subtitle-convert")
    page.locator("#primary-file-input").set_input_files(str(fixture("sample.srt")))
    page.locator("#field-srt_target").select_option("vtt")
    page.locator("[data-run]").click()
    expect(page.locator(".result-title")).to_have_text("sample.vtt")
    page.locator(".result-card").get_by_text("校订字幕",exact=True).click()
    dlg=page.locator(".subtitle-editor[open]")
    expect(dlg.locator(".cue-line")).to_have_count(2)
    dlg.get_by_label("字幕正文").fill("Revised VTT")
    dlg.get_by_text("另存 SRT").click()
    expect(dlg.get_by_text("下载 SRT")).to_be_visible()
    dlg.get_by_label("关闭字幕校订").click()
    page.locator(".result-card .subtitle-burn-action").first.click()
    page.wait_for_selector('[data-tool="burn-subtitles"]')
    page.locator("#primary-file-input").set_input_files(str(fixture("sample.mp4")))
    page.locator("#field-offset_ms").fill("100")
    page.locator("[data-run]").click()
    expect(page.locator(".result-card video")).to_be_visible(timeout=30000)


def speech_batch(page, sample=None, model="base"):
    sample=Path(sample or os.environ["TOOLBOX_TEST_SPEECH_WAV"])
    navigate(page,"transcribe")
    page.locator("#field-model").select_option(model)
    if model == "qwen-asr":
        page.locator("#field-qwen_output").select_option("subtitles")
    page.locator("#field-language").select_option("en")
    sound=sample.read_bytes()
    blank=io.BytesIO()
    with wave.open(blank,"wb") as f:
        f.setparams((1,2,16000,0,"NONE",""))
        f.writeframes(bytes(96000))
    page.locator("#primary-file-input").set_input_files([
        {"name":"语音.wav","mimeType":"audio/wav","buffer":chunk} for chunk in (sound,b"broken",blank.getvalue())])
    page.locator("[data-run]").click()
    panel=page.locator(".batch-panel")
    expect(panel.locator("li[data-state=done]")).to_have_count(2,timeout=140000)
    expect(panel.locator("li[data-state=error]")).to_have_count(1)
    expect(panel.locator(".subtitle-burn-action")).to_have_count(1)
    with page.expect_download(timeout=30000) as result:
        panel.get_by_text("打包成功项").click()
    with ZipFile(result.value.path()) as archive:
        assert len(archive.namelist())==5, archive.namelist()
        assert archive.read("01-语音/transcript.srt")
        assert json.loads(archive.read("03-语音/transcript.json"))["text"]==""
        assert "02-" in archive.read("未收录.txt").decode()
    panel.get_by_text("清空队列").click()


def lost_acknowledgement(page):
    """The server accepted the first job, but the client received no task ID."""
    navigate(page, "convert")
    path = "**/api/ffmpeg/convert/jobs"
    ids = []

    def interrupt(route):
        accepted = route.fetch()
        ids.append(accepted.json()["data"]["task_id"])
        route.abort()

    page.route(path, interrupt)
    try:
        page.locator("#primary-file-input").set_input_files([str(fixture(f)) for f in ("sample.wav", "sample.mp4")])
        page.locator("[data-run]").click()
        panel = page.locator(".batch-panel")
        expect(panel.locator("li[data-state=unknown]")).to_have_count(1)
        expect(panel.locator("li[data-state=pending]")).to_have_count(1)
        page.reload()
        expect(panel.locator("li[data-state=missing]")).to_have_count(1)
        page.locator("#tasksBtn").click()
        expect(page.locator(f'[data-task="{ids[0]}"]')).to_be_visible()
        assert len(ids) == 1
        page.keyboard.press("Escape")
        panel.get_by_text("清空队列").click()
    finally:
        page.unroute(path)


def unsaved_warning(page):
    navigate(page, "subtitle-convert")
    page.locator(".editor-launch input").set_input_files(str(fixture("sample.srt")))
    editor = page.locator(".subtitle-editor[open]")
    editor.get_by_label("字幕正文").fill("draft")
    assert page.evaluate("""() => {
        const evt = new Event("beforeunload", {cancelable:true});
        return !window.dispatchEvent(evt);
    }""")
    editor.get_by_text("放弃草稿").click()
    editor.get_by_text("确认放弃").click()
    expect(editor).to_have_count(0)
    assert page.evaluate('window.dispatchEvent(new Event("beforeunload", {cancelable:true}))')
