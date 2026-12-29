"""RC5 interactive regressions. Only run with the isolated QA server."""
from pathlib import Path

from _harness import fixture
from playwright.sync_api import expect
from workbench_check import navigate


def draft_consent(page):
    for tool in ("qrcode", "markdown"):
        key = "params." + tool
        path = "**/api/preferences/" + key
        writes = []

        def record(route, *, log=writes):
            log.append(route.request.post_data_json["value"])
            route.continue_()

        page.route(path, record)
        navigate(page, tool)
        text = page.locator("#field-text")
        text.fill("仅本页-" + tool)
        navigate(page, "checksum")
        navigate(page, tool)
        expect(text).to_have_value("仅本页-" + tool)
        page.reload(wait_until="networkidle")
        expect(text).not_to_have_value("仅本页-" + tool)
        assert not writes
        assert not page.evaluate("k => localStorage.getItem('toolbox.' + k)", key)
        remember = page.get_by_label("记住正文")
        text.fill("需要保存")
        remember.check()
        expect(page.locator(".text-draft [role=status]")).to_contain_text("已保存")
        for entry in ("one", "two", "final"):
            text.fill(entry)
        expect(page.locator(".text-draft [role=status]")).to_contain_text("已保存")
        assert [row["text"] for row in writes] == ["需要保存", "final"]
        page.reload(wait_until="networkidle")
        expect(text).to_have_value("final")
        text.fill("X" * 205000)
        expect(page.locator(".text-draft [role=status]")).to_contain_text("未保存")
        page.get_by_role("button", name="清除已存正文").click()
        page.get_by_role("button", name="清除", exact=True).click()
        expect(page.locator(".text-draft [role=status]")).to_contain_text("已清除")
        assert writes[-1] == {}
        page.evaluate("k => localStorage.setItem('toolbox.' + k, JSON.stringify({text:'旧版正文'}))", key)
        page.reload(wait_until="networkidle")
        expect(text).not_to_have_value("旧版正文")
        page.get_by_text("恢复旧稿").click()
        expect(text).to_have_value("旧版正文")
        expect(remember).not_to_be_checked()
        page.get_by_role("button", name="清除已存正文").click()
        page.get_by_role("button", name="清除", exact=True).click()
        expect(page.locator(".text-draft [role=status]")).to_contain_text("已清除")
        page.unroute(path)


def encoding_editors(page):
    navigate(page, "subtitle-convert")
    raw = "1\n00:00:00,000 --> 00:00:01,000\nこんにちは\n".encode("shift_jis")
    item = {"name": "sample.srt", "mimeType": "text/plain", "buffer": raw}
    page.locator("#field-encoding").select_option("shift_jis")
    for selector in (".editor-launch input", "#primary-file-input"):
        page.locator(selector).set_input_files(item)
        if selector.startswith("#"):
            page.get_by_role("button", name="校订", exact=True).click()
        dialog = page.locator(".subtitle-editor[open]")
        expect(dialog.get_by_label("字幕正文")).to_have_value("こんにちは")
        dialog.get_by_text("另存 SRT").click()
        with page.expect_download() as dl:
            dialog.get_by_text("下载 SRT").click()
        assert "こんにちは" in Path(dl.value.path()).read_text("utf-8")
        dialog.get_by_label("关闭字幕校订").click()
    page.locator("#field-encoding").select_option("auto")
    navigate(page, "burn-subtitles")
    page.locator("#primary-file-input").set_input_files(str(fixture("sample.mp4")))
    page.locator("#field-srt").set_input_files(item)
    page.locator("#field-encoding").select_option("shift_jis")
    with page.expect_response("**/api/media/burn-subtitles/jobs") as result:
        page.locator("[data-run]").click()
    task = result.value.json()["data"]["task_id"]
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=30000)
    jobs = page.evaluate("async () => (await (await fetch('/api/tasks')).json()).data.items")
    assert next(job for job in jobs if job["task_id"] == task)["params"]["encoding"] == "shift_jis"
    page.locator("#field-encoding").select_option("auto")


def replace_completed(page):
    navigate(page, "convert")
    page.locator("#field-format").select_option("mp4")
    raw = fixture("sample.mp4").read_bytes()
    def choose(selector, name):
        page.locator(selector).set_input_files({"name": name, "mimeType": "video/mp4", "buffer": raw})
    choose("#primary-file-input", "first.mp4")
    page.locator(".media-options summary").click()
    trim = page.locator("#field-trim")
    trim.select_option("exact")
    page.get_by_label("终点（秒）").fill("1")
    choose("#primary-file-input", "extra.mp4")
    page.get_by_text("保留单文件设置").click()
    expect(trim).to_have_value("exact")
    calls = []
    page.on("request", lambda req: calls.append(req.url) if req.url.endswith("/convert/jobs") else None)
    page.locator("[data-run]").click()
    expect(page.locator(".result-card")).to_contain_text("时长偏差", timeout=20000)
    choose("#primary-file-input", "second.mp4")
    expect(page.locator(".file-queue li")).to_have_count(1)
    expect(page.locator(".file-queue")).to_contain_text("second.mp4")
    expect(page.locator(".result-card")).to_have_count(0)
    expect(trim).to_have_value("none")
    page.locator("[data-run]").click()
    expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=20000)
    assert len(calls) == 2, calls
    with page.expect_file_chooser() as chooser:
        page.get_by_role("button", name="追加到批次").click()
    chooser.value.set_files(str(fixture("sample.mp4")))
    expect(page.locator(".file-queue li")).to_have_count(2)
    page.locator("#field-format").select_option("mp3")
