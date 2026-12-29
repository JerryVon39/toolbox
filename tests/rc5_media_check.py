"""Playwright media checks against a running workbench."""
import tempfile
from pathlib import Path

from _harness import background_run
from playwright.sync_api import expect
from workbench_check import navigate


def batch_warnings(page):
    navigate(page, "convert")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        sub = root / "test.srt"
        sub.write_text("1\n00:00:00,000 --> 00:00:00,400\nOne\n", encoding="utf8")
        names = ["rc5-caption", "rc5-attachment", "rc5-plain"]
        files = []
        for name, extra in zip(names, (
            ["-i", str(sub), "-c:s", "srt"],
            ["-attach", str(sub), "-metadata:s:t:0", "mimetype=text/plain"],
            [],
        )):
            out = root / (name + ".mkv")
            background_run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=96x96:d=0.5",
                            *extra, "-c:v", "libx264", str(out)], check=True, timeout=20)
            files.append({"name": out.name, "buffer": out.read_bytes(), "mimeType": "video/x-matroska"})
    page.locator("#field-format").select_option("avi")
    page.locator("#primary-file-input").set_input_files(files)
    page.locator("[data-run]").click()
    panel = page.locator(".batch-panel")
    expect(panel.locator("li[data-state=done]")).to_have_count(3, timeout=30000)
    for restored in (False, True):
        if restored:
            page.reload()
        expect(panel.locator("a[download]")).to_have_count(3)
        expect(panel.locator("strong")).to_contain_text("2 项有提示")
        expect(panel.locator(".conversion-warnings")).to_have_count(2)
        for name, reason in zip(names, ("字幕轨", "附件")):
            warning = panel.locator("li").filter(has_text=name).locator(".conversion-warnings")
            warning.locator("summary").click()
            expect(warning.locator("p")).to_contain_text(reason)
    page.locator("#historyBtn").click()
    for name, reason in zip(names, ("字幕轨", "附件")):
        warning = page.locator("#historyBody .history-item").filter(has_text=name).first.locator(".conversion-warnings")
        warning.locator("summary").click()
        expect(warning.locator("p")).to_contain_text(reason)
    page.keyboard.press("Escape")
    panel.get_by_text("清空队列").click()
    page.locator("#primary-file-input").set_input_files(files[0])
    page.locator(".media-options summary").click()
    page.locator("#field-trim").select_option("exact")
    option = page.get_by_label("允许省略无法精确裁剪的字幕轨")
    expect(option).not_to_be_checked()
    option.check()
    page.locator("[data-run]").click()
    expect(page.locator(".result-card .result-warnings")).to_contain_text("已省略", timeout=15000)
