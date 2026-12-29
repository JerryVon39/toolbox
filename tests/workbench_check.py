"""2.6 end-to-end checks, also used on the native WebView2 stage."""
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect
from _harness import background_run, fixture


def navigate(page, tool):
    page.evaluate("tool => { location.hash = '#/tool/' + tool; }", tool)
    page.wait_for_selector(f'.tool-view[data-tool="{tool}"]')


def editor(page):
    navigate(page, "subtitle-convert")
    # Real SRT parsing, navigation, validation, saving and reuse of the new output.
    raw = Path(fixture("sample.srt")).read_bytes()
    page.locator("#primary-file-input").set_input_files(
        {"name": "校订.srt", "mimeType": "text/plain", "buffer": raw})
    page.get_by_role("button", name="校订", exact=True).click()
    dialog = page.locator(".subtitle-editor[open]")
    body = dialog.get_by_label("字幕正文")
    expect(dialog.locator(".cue-line")).to_have_count(2)
    dialog.locator('input[type="file"]').set_input_files(str(fixture("sample.wav")))
    dialog.get_by_role("button", name="试听本条").click()
    page.wait_for_function("document.querySelector('.subtitle-editor video').currentTime > 0")
    body.fill("校订内容\nHello world")
    body.evaluate("el => el.setSelectionRange(4,4)")
    dialog.get_by_text("从光标拆分").click()
    expect(dialog.locator(".cue-line")).to_have_count(3)
    dialog.get_by_text("合并下一条").click()
    expect(body).to_have_value("校订内容\nHello world")
    dialog.get_by_text("撤销").click()
    expect(dialog.locator(".cue-line")).to_have_count(3)
    dialog.get_by_text("撤销").click()
    end = dialog.get_by_label("结束时间")
    end.fill("00:00:00,000")
    dialog.get_by_text("另存 SRT").click()
    expect(dialog.locator(".cue-feedback")).to_contain_text("结束时间")
    end.fill("00:00:01,200")
    expect(dialog.locator(".cue-feedback")).to_contain_text("重叠")
    end.fill("00:00:00,950")
    navigate(page, "qrcode")
    navigate(page, "subtitle-convert")
    page.locator(".editor-drafts button").click()
    expect(body).to_have_value("校订内容\nHello world")
    expect(end).to_have_value("00:00:00,950")
    dialog.get_by_text("另存 SRT").click()
    expect(dialog.get_by_text("下载 SRT")).to_be_visible()
    dialog.get_by_label("关闭字幕校订").click()
    page.locator("#historyBtn").click()
    page.locator("#historyBody").get_by_text("校订字幕", exact=True).first.click()
    expect(body).to_have_value("校订内容\nHello world")
    expect(end).to_have_value("00:00:00,950")
    dialog.get_by_label("关闭字幕校订").click()
    page.locator("#historyBtn").click()
    page.locator("#historyBody .subtitle-burn-action").first.click()
    page.wait_for_selector('[data-tool="burn-subtitles"]')
    expect(page.locator('[data-file-slot="srt"]')).to_contain_text("_edited_")
    page.locator("#primary-file-input").set_input_files(str(fixture("sample.mp4")))
    page.locator("[data-run]").click()
    expect(page.locator(".result-card video")).to_be_visible(timeout=30000)
    assert Path(fixture("sample.srt")).read_bytes() == raw


def large_editor(page):
    navigate(page, "subtitle-convert")
    def timestamp(seconds):
        return f"00:{seconds//60:02}:{seconds%60:02},000"
    data = "\n\n".join(f"{i+1}\n{timestamp(i)} --> {timestamp(i+1)}\n字幕 {i+1}" for i in range(477))
    page.locator('.editor-launch input').set_input_files(
        {"name": "meeting.srt", "mimeType": "text/plain", "buffer": data.encode()})
    dialog = page.locator(".subtitle-editor[open]")
    expect(dialog.locator(".cue-line")).to_have_count(477)
    dialog.get_by_label("查找字幕文字").fill("字幕 477")
    expect(dialog.locator(".cue-line")).to_have_count(1)
    dialog.locator(".cue-line").press("Enter")
    expect(dialog.get_by_label("字幕正文")).to_have_value("字幕 477")
    size = page.viewport_size
    try:
        page.set_viewport_size({"width": 360, "height": 720})
        assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        dialog.get_by_label("字幕正文").fill("Last line")
        dialog.get_by_text("另存 SRT").click()
        expect(dialog.get_by_text("下载 SRT")).to_be_visible()
        page.keyboard.press("Escape")
    finally:
        page.set_viewport_size(size)


def task_info(page, response):
    task_id = response.json()["data"]["task_id"]
    info = page.evaluate("async () => (await (await fetch('/api/tasks')).json()).data.items")
    assert all("result" not in row for row in info)
    return next(row for row in info if row["task_id"] == task_id)


def batch(page):
    navigate(page, "convert")
    page.locator("#field-format").select_option("mp3")
    good = {"name": "same.wav", "mimeType": "audio/wav", "buffer": Path(fixture("sample.wav")).read_bytes()}
    bad = dict(good, name="broken.wav", buffer=b"bad audio")
    page.locator("#primary-file-input").set_input_files([good, bad, good])
    page.locator("[data-run]").click()
    queue = page.locator(".batch-panel")
    expect(queue.locator("li[data-state=done]")).to_have_count(2, timeout=30000)
    expect(queue.locator("li[data-state=error]")).to_have_count(1)
    urls = queue.locator("a").evaluate_all("a=>a.map(e=>e.href)")
    assert len(set(urls)) == 2
    with page.expect_response("**/api/ffmpeg/convert/jobs") as req:
        queue.get_by_text("重试失败项").click()
    assert task_info(page, req.value)["filename"] == "broken.wav"
    expect(queue.locator("li[data-state=error]")).to_have_count(1)
    assert urls == queue.locator("a").evaluate_all("a=>a.map(e=>e.href)")
    queue.locator('li[data-state=error] input').set_input_files(good)
    queue.get_by_text("继续队列").click()
    expect(queue.locator("li[data-state=done]")).to_have_count(3, timeout=15000)
    queue.get_by_text("清空队列").click()
    page.locator("#tasksBtn").click()
    dialog = page.locator(".task-center")
    failed = dialog.locator('[data-phase="error"]').filter(has_text="broken.wav").first
    failed.get_by_text("重试", exact=True).click()
    failed.locator('input[name="file"]').set_input_files(good)
    with page.expect_response("**/api/ffmpeg/convert/jobs") as request:
        failed.get_by_text("确认重试").click()
    retry = task_info(page, request.value)
    assert retry["filename"] == "same.wav" and retry["params"]["format"] == "mp3"
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=20000)


def batch_tracks(page):
    navigate(page, "convert")
    page.locator("#field-format").select_option("mkv")
    with tempfile.TemporaryDirectory() as directory:
        multi = Path(directory) / "multi.mp4"
        background_run(["ffmpeg", "-v", "error", "-i", str(fixture("sample.mp4")),
                        "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy",
                        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn", str(multi)],
                       check=True, timeout=15)
        page.locator("#primary-file-input").set_input_files([str(fixture("sample.mp4")), str(multi)])
        page.locator("[data-run]").click()
        queue = page.locator(".batch-panel")
        expect(queue.locator("li[data-state=done]")).to_have_count(2, timeout=30000)
        for index in range(2):
            with page.expect_download() as received:
                queue.locator("a").nth(index).click()
            info = background_run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_streams",
                                   "-of", "json", str(received.value.path())],
                                  capture_output=True, check=True, timeout=10)
            audio = json.loads(info.stdout)["streams"]
            assert len(audio) == index + 1
            if index:
                assert [row["tags"]["language"] for row in audio] == ["eng", "jpn"]
        queue.get_by_text("清空队列").click()


def batch_controls(page):
    navigate(page, "convert")
    jobs = "**/api/ffmpeg/convert/jobs"
    state = {"starts": 0, "cancel": False}
    def submit(route):
        state["starts"] += 1
        route.fulfill(json={"ok": True, "data": {"task_id": "batch-test"}})
    def poll(route):
        if route.request.method == "DELETE":
            state["cancel"] = True
        route.fulfill(json={"ok": True, "data": {
            "status": "cancelled" if state["cancel"] else "processing", "progress": 0.2}})
    page.route(jobs, submit)
    page.route(jobs + "/batch-test", poll)
    try:
        page.locator("#primary-file-input").set_input_files([str(fixture(f)) for f in ("sample.wav","sample.mp4")])
        page.locator("[data-run]").click()
        queue = page.locator(".batch-panel")
        expect(queue).to_contain_text("20%")
        queue.get_by_text("停止后续").click()
        queue.get_by_text("取消当前").click()
        expect(queue).to_contain_text("已取消")
        assert state["starts"] == 1 and state["cancel"]
        state["cancel"] = False
        queue.get_by_text("继续队列").click()
        expect(queue).to_contain_text("20%")
        page.reload()
        expect(queue).to_contain_text("20%")
        queue.get_by_text("取消当前").click()
        expect(queue.locator("li[data-state=cancelled]")).to_have_count(2)
        assert state["starts"] == 2
        queue.get_by_text("清空队列").click()
    finally:
        page.unroute(jobs)
        page.unroute(jobs + "/batch-test")
