"""Exercise the packaged desktop against a dedicated data directory from qwen_check.py."""

import argparse
import json
import time
from pathlib import Path

from desktop_check import (
    free_local_port,
    launch,
    open_tool,
    run_tool,
    stop,
    upload_fixture,
    wait_result,
)
from playwright.sync_api import expect, sync_playwright


def check(page, data, sample, device):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.wait_for_url("https://toolbox.invalid/**", timeout=30000)
    page.wait_for_selector(".home", timeout=30000)
    open_tool(page, "transcribe")
    model = page.locator("#field-model")
    output = page.locator("#field-qwen_output")
    model.select_option("qwen-asr")
    expect(output).to_be_visible()
    page.locator(".tool-view [data-models-open]").first.click()
    modal = page.locator(".model-dialog")
    for item in ("qwen-runtime", "qwen-asr", "qwen-align"):
        expect(modal.locator(f'[data-model="{item}"]')).to_contain_text("已安装")
    page.screenshot(path=str(data / "models.png"))
    page.keyboard.press("Escape")
    page.locator("#field-language").select_option("yue")
    model.select_option("base")
    expect(output).to_be_hidden()
    expect(page.locator("#field-language")).to_have_value("auto")
    model.select_option("qwen-asr")
    page.locator("#field-language").select_option("en")
    folder = data / "output/transcriptions"
    card = page.locator(".result-card").first
    for mode in ("text", "subtitles"):
        old = set(folder.glob("*.json"))
        output.select_option(mode)
        page.locator("#field-device").select_option(device)
        if mode == "text":
            page.locator("#primary-file-input").set_input_files(str(sample))
        output.evaluate("el => el.scrollIntoView({block:'center'})")
        page.screenshot(path=str(data / (mode + "-settings.png")))
        with page.expect_response("**/api/transcribe") as response:
            run_tool(page)
        job = response.value.json()
        assert job["ok"], job
        if mode == "subtitles":
            page.wait_for_function(
                "id => Object.values(sessionStorage).some(v => v.includes(id))", arg=job["data"]["task_id"]
            )
            page.reload()
            page.wait_for_selector(".tool-view")
            expect(model).to_have_value("qwen-asr")
            expect(output).to_have_value("subtitles")
        expect(page.locator("[data-status]")).to_contain_text("已完成", timeout=200000)
        saved = set(folder.glob("*.json")) - old
        assert len(saved) == 1, saved
        path = saved.pop()
        result = json.loads(path.read_text("utf8"))
        assert result["model"] == "qwen-asr" and result["qwen_output"] == mode and result["text"]
        assert path.with_suffix(".txt").read_text("utf8") == result["text"]
        assert path.with_suffix(".srt").exists() == (mode == "subtitles")
        if mode == "text":
            expect(card.get_by_text("校订字幕", exact=True)).to_have_count(0)
            expect(card.get_by_text("下载 SRT", exact=True)).to_have_count(0)
            expect(card.locator(".result-title")).to_contain_text("纯文本")
        else:
            assert len(result["segments"]) > 0 and result["alignment_device"] in ("cpu", "cuda")
            expect(card.get_by_text("校订字幕", exact=True)).to_be_visible()
        card.evaluate("el => el.scrollIntoView({block:'start'})")
        page.screenshot(path=str(data / (mode + "-result.png")))
        print("PASS desktop", mode, result["device"], len(result["segments"]), flush=True)
    original = path.with_suffix(".srt").read_bytes()
    card.get_by_text("校订字幕", exact=True).click()
    editor = page.locator(".subtitle-editor[open]")
    editor.get_by_label("字幕正文").fill("Qwen desktop acceptance")
    editor.get_by_text("另存 SRT").click()
    editor.get_by_role("button", name="用于字幕烧录").click(no_wait_after=True)
    page.wait_for_selector('[data-tool="burn-subtitles"]')
    expect(page.locator('[data-file-slot="srt"]')).to_contain_text("_edited_")
    assert path.with_suffix(".srt").read_bytes() == original
    upload_fixture(page, "sample.mp4")
    run_tool(page)
    wait_result(page)
    expect(page.locator(".result-card video")).to_be_visible()
    print("PASS Qwen edit, save, burn", flush=True)
    import next_check

    next_check.speech_batch(page, sample, model="qwen-asr")
    print("PASS Qwen batch, malformed audio, silence and ZIP", flush=True)
    assert not errors, errors


def main():
    parser = argparse.ArgumentParser()
    for key in ("stage", "data", "sample"):
        parser.add_argument(key, type=lambda x: Path(x).resolve(strict=True))
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    args = parser.parse_args()
    if not args.data.name.startswith("toolbox-qa-"):
        parser.error("Use a dedicated installation data folder")
    port = free_local_port()
    proc = launch(args.stage, args.data, port)
    try:
        with sync_playwright() as pw:
            deadline = time.monotonic() + 40
            while True:
                try:
                    browser = pw.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{port}", timeout=1200, is_local=True
                    )
                    break
                except Exception:
                    if proc.poll() is not None or time.monotonic() > deadline:
                        raise
                    time.sleep(0.3)
            page = browser.contexts[0].pages[0]
            try:
                check(page, args.data, args.sample, args.device)
            except Exception:
                page.screenshot(path=str(args.data / "failed.png"))
                raise
    finally:
        stop(args.stage, args.data, proc)


if __name__ == "__main__":
    main()
