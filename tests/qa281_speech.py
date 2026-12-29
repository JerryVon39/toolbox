"""2.8.1 browser checks against an isolated Toolbox server. No model downloads."""

from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import expect
from workbench_check import navigate


@contextmanager
def _speech_page(parent, state):
    """Keep the model choices and simulated jobs out of the main QA session."""
    page = parent.context.browser.new_page(accept_downloads=True)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def reply(route, data):
        route.fulfill(json={"ok": True, "data": data})

    def models(route):
        reply(route, {
            "default": "base", "package_available": state.get("original", False),
            "models": [{"name": "base", "cached": state.get("original", False)}],
            "qwen_ready": state.get("qwen", False), "fast_ready": state.get("fast", False),
            "fast": [{"name": "faster-base"}],
            "qwen": [{"name": "qwen-align", "installed": state.get("align", False)}],
        })

    def engines(route):
        values = {"ffmpeg": state.get("ffmpeg", True), "ffprobe": True, "whisper": state.get("original", False)}
        reply(route, {"engines": [{"id": k, "name": k, "available": v} for k, v in values.items()]})

    try:
        page.route("**/api/models", models)
        page.route("**/api/capabilities*", engines)
        page.route("**/api/preferences/**", lambda route: reply(route, {}))
        page.goto(parent.evaluate("location.origin") + "/")
        page.evaluate("localStorage.setItem('toolbox.params.transcribe','{}')")
        navigate(page, "transcribe")
        expect(page.locator("#whisper-model-details")).to_be_visible()
        yield page
        assert not errors, errors
    finally:
        page.close()


def _sound():
    return {"name": "review.wav", "mimeType": "audio/wav", "buffer": b"mock transcription input"}


def check_speech_models(page):
    state = {"qwen": True}
    with _speech_page(page, state) as tab:
        models = tab.locator("#field-model")
        output = tab.locator("#field-qwen_output")
        description = tab.locator("#whisper-model-details")
        run = tab.locator("[data-run]")
        choose = tab.locator("#primary-file-input")
        choose.set_input_files(_sound())
        expect(models.locator("option:checked")).to_contain_text("自动（Qwen3-ASR")
        expect(run).to_be_enabled()
        output.select_option("subtitles")
        expect(run).to_be_disabled()
        expect(description).to_contain_text("对齐")
        state["align"] = True
        tab.evaluate("dispatchEvent(new Event('toolbox:models'))")
        expect(run).to_be_enabled()
        expect(description).to_contain_text("文字和字幕")
        models.select_option("qwen-asr")
        state.update(fast=True, qwen=False)
        tab.reload()
        choose.set_input_files(_sound())
        expect(models).to_have_value("qwen-asr")
        expect(run).to_be_disabled()
        models.select_option("")
        expect(description).to_contain_text("faster-whisper")
        expect(output).to_be_hidden()
        expect(run).to_be_enabled()
        for available, text, enabled in [
            ({"original": True}, "Whisper base", True),
            ({"original": True, "ffmpeg": False, "fast": True}, "faster-whisper", True),
            ({}, "暂无可用模型", False),
        ]:
            state.clear()
            state.update(available)
            tab.reload()
            choose.set_input_files(_sound())
            expect(description).to_contain_text(text)
            expect(run).to_be_enabled(enabled=enabled)


def check_subtitle_search(page):
    navigate(page, "subtitle-convert")
    raw = "1\n00:00:00,000 --> 00:00:01,000\n第一句\n\n2\n00:00:01,160 --> 00:00:02,000\n重庆\n"
    page.locator("#field-encoding").select_option("auto")
    page.locator(".editor-launch input").set_input_files(
        {"name": "search.srt", "mimeType": "text/plain", "buffer": raw.encode()})
    dialog = page.locator(".subtitle-editor[open]")
    query = dialog.get_by_label("查找字幕文字")
    body = dialog.get_by_label("字幕正文")
    query.focus()
    query.evaluate("""el => {
      el.dispatchEvent(new CompositionEvent('compositionstart'));
      el.value='chong';
      el.dispatchEvent(new InputEvent('input',{isComposing:true}));
    }""")
    expect(body).to_have_value("第一句")
    query.evaluate("""el => {
      el.value='重庆';
      el.dispatchEvent(new CompositionEvent('compositionend',{data:'重庆'}));
    }""")
    expect(query).to_be_focused()
    expect(body).to_have_value("重庆")
    expect(dialog.locator('.cue-line[aria-current="true"]')).to_have_attribute("data-index", "1")
    body.fill("校订")
    expect(body).to_be_focused()
    expect(dialog.locator(".cue-line").nth(1)).to_contain_text("校订")
    dialog.get_by_text("撤销", exact=True).click()
    expect(body).to_have_value("重庆")
    expect(dialog.locator(".cue-line").first).to_contain_text("第一句")
    query.fill("找不到")
    expect(body).to_be_disabled()
    expect(body).to_have_value("")
    expect(dialog.get_by_text("没有匹配的字幕")).to_be_visible()
    query.fill("")
    expect(query).to_be_focused()
    expect(body).to_have_value("重庆")
    dialog.get_by_text("放弃草稿", exact=True).click()
    dialog.get_by_text("确认放弃", exact=True).click()
    expect(dialog).to_have_count(0)


def check_srt_download(page):
    with _speech_page(page, {"fast": True}) as tab:
        # Serve the same real attachment for both links without requiring an
        # installed recognition model. Only the inference response is simulated.
        origin = tab.evaluate("location.origin")
        fixture = tab.request.post(origin + "/api/media/subtitle-convert", multipart={
            "file": {"name": "review.vtt", "mimeType": "text/vtt",
                     "buffer": b"WEBVTT\n\n00:00:01.160 --> 00:01:00.000\nverified\n"}})
        entry = fixture.json()["data"]["files"][0]
        raw = tab.request.get(origin + entry["url"]).body()
        result = {"kind": "transcript", "filename": "review.wav", "text": "verified",
                  "files": [{**entry, "category": "transcriptions"}],
                  "segments": [{"start": 1.16, "end": 60, "text": "verified"}]}
        tab.route("**/api/transcribe", lambda r: r.fulfill(json={"ok": True, "data": {"task_id": "qa-srt"}}))
        tab.route("**/api/transcribe/qa-srt", lambda r: r.fulfill(json={
            "ok": True, "data": {"status": "done", "result": result}}))
        tab.locator("#primary-file-input").set_input_files(_sound())
        with tab.expect_request("**/api/transcribe") as request:
            tab.locator("[data-run]").click()
        assert b'name="model"\r\n\r\nfaster-base\r\n' in request.value.post_data_buffer
        for selector in (".result-toolbar a", ".result-files .file-row a"):
            link = tab.locator(selector)
            expect(link).to_have_attribute("href", entry["url"])
            with tab.expect_download() as download:
                link.click()
            assert download.value.suggested_filename == "review.srt"
            assert Path(download.value.path()).read_bytes() == raw
        tab.locator(".result-card").get_by_text("校订字幕", exact=True).click()
        dialog = tab.locator(".subtitle-editor[open]")
        expect(dialog.get_by_label("开始时间")).to_have_value("00:00:01,160")
        expect(dialog.get_by_label("结束时间")).to_have_value("00:01:00,000")
        assert tab.evaluate("""async () => {
          const {fmtSrtTimestamp} = await import('/static/js/ui.js');
          return [1.16,59.9998,3599.9998].map(fmtSrtTimestamp);
        }""") == ["00:00:01,160", "00:01:00,000", "01:00:00,000"]
