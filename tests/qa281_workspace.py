"""2.8.1 interactive checks for media selection, previews and smaller windows."""
import base64
import tempfile
from pathlib import Path

from _harness import background_run, fixture
from playwright.sync_api import expect
from workbench_check import navigate


def generic_mkv(page):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "sample.mkv"
        background_run(["ffmpeg", "-v", "error", "-i", str(fixture("sample.mp4")),
                        "-c", "copy", str(source)], check=True, timeout=30)
        content = source.read_bytes()
    navigate(page, "convert")
    picker = page.locator("#primary-file-input")
    assert ".mkv" in picker.get_attribute("accept").split(",")
    picker.set_input_files({"name": "unrelated.bin", "mimeType": "application/octet-stream", "buffer": content})
    expect(page.locator(".file-queue-item")).to_have_count(0)
    picker.set_input_files({"name": "MOvIE.MKV", "mimeType": "application/octet-stream", "buffer": content})
    expect(page.locator(".file-queue-item")).to_have_count(1)
    page.locator(".dropzone").evaluate("""(el, encoded) => {
        const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
        const dt = new DataTransfer();
        dt.items.add(new File([bytes], "dropped.mkv", {type:""}));
        el.dispatchEvent(new DragEvent("drop", {bubbles:true,cancelable:true,dataTransfer:dt}));
    }""", base64.b64encode(content).decode("ascii"))
    expect(page.locator(".file-queue-item")).to_have_count(2)
    page.locator("#field-format").select_option("mp4")
    page.locator("[data-run]").click()
    expect(page.locator('.batch-panel li[data-state="done"]')).to_have_count(2, timeout=30000)
    page.locator('.batch-panel').get_by_text("清空队列").click()
    page.locator("#field-format").select_option("mp3")
    for tool in ("transcribe", "video-gif", "extract-frames", "burn-subtitles"):
        navigate(page, tool)
        picker.set_input_files({"name": "valid.mkv", "mimeType": "application/octet-stream", "buffer": content})
        expect(page.locator(".file-queue-name, .file-chip-name").filter(has_text="valid.mkv")).to_be_visible()


def markdown_refresh(page):
    navigate(page, "markdown")
    editor = page.locator("#field-text")
    render = page.locator("[data-run]")
    old = page.locator(".result-card.is-stale .result-badge")
    editor.fill("# 标题 A")
    render.click()
    expect(page.locator(".prose h1")).to_have_text("标题 A")
    editor.fill("# 标题 B")
    expect(old).to_have_text("预览已过期")
    navigate(page, "checksum")
    navigate(page, "markdown")
    expect(old).to_be_visible()
    editor.fill("# 标题 A")
    expect(old).to_have_count(0)
    delayed = []
    path = "**/api/tools/markdown-preview"
    page.route(path, lambda route: delayed.append((route, route.fetch())))
    editor.fill("# 请求期间的标题")
    with page.expect_request(path):
        render.click()
    editor.fill("# 新标题\n\n" + "内容" * 40000)
    expect(render).to_be_disabled()
    for _ in range(100):
        if delayed:
            break
        page.wait_for_timeout(50)
    route, response = delayed.pop()
    route.fulfill(response=response)
    page.unroute(path)
    expect(render).to_be_enabled()
    expect(old).to_be_visible()
    expect(page.locator(".prose h1")).to_have_text("标题 A")
    editor.evaluate("""e => e.dispatchEvent(new KeyboardEvent('keydown',
        {bubbles:true,key:'Enter',ctrlKey:true,isComposing:true}))""")
    expect(old).to_be_visible()
    editor.press("Control+Enter")
    expect(page.locator(".prose h1")).to_have_text("新标题")
    expect(old).to_have_count(0)
    # Returning to the last rendered text while a later response is in flight
    # restores the correct preview without leaving a permanent busy indicator.
    page.route(path, lambda route: delayed.append((route, route.fetch())))
    original = editor.input_value()
    editor.fill("# 稍后返回")
    with page.expect_request(path):
        render.click()
    editor.fill(original)
    for _ in range(100):
        if delayed:
            break
        page.wait_for_timeout(50)
    route, response = delayed.pop()
    route.fulfill(response=response)
    page.unroute(path)
    expect(render).to_be_enabled()
    expect(page.locator(".prose h1")).to_have_text("新标题")
    expect(page.locator("[data-status]")).to_contain_text("已与输入一致")


def visible_primary(page):
    navigate(page, "transcribe")
    sample = fixture("sample.wav").read_bytes()
    picker = page.locator("#primary-file-input")
    picker.set_input_files({"name": "会议记录" * 28 + ".wav", "mimeType": "audio/wav", "buffer": sample})
    run = page.locator("[data-run]")
    model = page.locator("#field-model")
    expect(model).to_be_enabled()
    for width, height in ((1366, 768), (1093, 614), (390, 844), (320, 640)):
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("window.scrollTo(0,0)")
        for control in (run, model):
            expect(control).to_be_in_viewport(ratio=1)
            assert control.evaluate("""el => {
                const r = el.getBoundingClientRect();
                return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
            }""")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator(".tool-view").inner_text().count("500 MiB") == 1
    page.set_viewport_size({"width": 1093, "height": 614})
    picker.set_input_files([{"name": f"会议 {i}.wav", "mimeType": "audio/wav", "buffer": sample} for i in range(15)])
    page.evaluate("window.scrollTo(0,280)")
    expect(run).to_be_in_viewport(ratio=1)
    page.locator("#field-language").focus()
    page.keyboard.press("Shift+Tab")
    expect(run).to_be_in_viewport(ratio=1)
    expect(page.locator(".panel-input :focus")).to_be_in_viewport(ratio=1)
