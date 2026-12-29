"""End-to-end preflight checks against the isolated source server."""
import json
import tempfile
from pathlib import Path

from _harness import fixture
from playwright.sync_api import expect
from preflight_fixtures import multitrack
from workbench_check import navigate

PROBE = "**/api/ffmpeg/preflight"
JOBS = "**/api/ffmpeg/convert/jobs"


def _open(page, name="sample.mp4"):
    navigate(page, "convert")
    page.locator("#field-format").select_option("mp4")
    page.locator("#primary-file-input").set_input_files(str(fixture(name)))
    return page.locator("[data-preflight]")


def inspect_tracks(page):
    navigate(page, "convert")
    uploads, updates = [], []

    def record(request):
        if request.url.endswith("/api/ffmpeg/preflight") and request.method == "POST":
            if "multipart" in request.headers.get("content-type", ""):
                uploads.append(request)
            else:
                updates.append(request.post_data_json)

    page.on("request", record)
    output = page.locator("#field-format")
    output.select_option("mp4")
    panel = page.locator("[data-preflight]")
    convert = page.locator("[data-run]")
    with tempfile.TemporaryDirectory() as directory:
        movie = multitrack(Path(directory))
        page.locator("#primary-file-input").set_input_files(str(movie))
        assert not uploads, "Selecting a file must not upload it automatically"
        page.locator("[data-preflight-run]").click()
        expect(panel).to_have_attribute("data-state", "ready", timeout=20000)
        expect(panel).to_contain_text("320 × 180")
        expect(panel).to_contain_text("proof.ttf")
        expect(panel.locator('[data-stream=audio]')).to_have_count(2)
        expect(panel.locator('[data-stream=subtitle]')).to_have_count(2)
        expect(panel.locator('[data-stream=attachment]')).to_have_attribute("data-action", "omit")
        expect(panel).not_to_contain_text("false")
        page.locator(".media-options summary").click()
        expect(page.locator("#field-audio_track option")).to_have_count(3)
        page.locator("#field-audio_track").select_option("2")
        page.locator("#field-trim").select_option("exact")
        page.get_by_label("起点（秒）").fill("1.25")
        page.get_by_label("终点（秒）").fill("4.75")
        expect(panel).to_have_attribute("data-state", "ready")
        expect(panel).to_contain_text("1.25 – 4.75 秒")
        expect(panel).to_contain_text("0.750 秒")
        expect(panel.locator('[data-stream=subtitle][data-action=unknown]')).to_have_count(2)
        output.select_option("avi")
        expect(panel).to_have_attribute("data-state", "blocked")
        expect(convert).to_be_disabled()
        expect(panel).to_contain_text("不能精确裁剪")
        page.locator("#field-omit-subtitles").check()
        expect(panel).to_have_attribute("data-state", "ready")
        output.select_option("mkv")
        expect(panel).to_have_attribute("data-state", "ready")
        expect(panel.locator('[data-stream=attachment]')).to_have_attribute("data-action", "copy")
        assert len(uploads) == 1 and len(updates) >= 4
        ids = {request["probe_id"] for request in updates}
        assert len(ids) == 1 and all("file" not in request for request in updates)
        assert ids.pop() not in page.evaluate("JSON.stringify(sessionStorage)+JSON.stringify(localStorage)")
        for width in (390, 1366):
            page.set_viewport_size({"width": width, "height": 768})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_request(JOBS) as submitted:
            convert.click()
        body = submitted.value.post_data_buffer
        assert b'name="probe_id"' in body and b"filename=" not in body
        expect(page.locator(".result-card")).to_contain_text("实际时长", timeout=30000)
        expect(panel).to_be_hidden()
        assert len(uploads) == 1
    output.select_option("mp3")


def stale_plan(page):
    panel = _open(page)
    output = page.locator("#field-format")
    page.locator("[data-preflight-run]").click()
    expect(panel).to_have_attribute("data-state", "ready")
    held = []

    def delay(route):
        if route.request.post_data_json["format"] == "avi":
            held.append((route, route.fetch()))
        else:
            route.continue_()

    page.route(PROBE, delay)
    output.select_option("avi")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(50)
    expect(page.locator("[data-run]")).to_be_disabled()
    output.select_option("wav")
    expect(panel).to_have_attribute("data-state", "ready")
    old, response = held.pop()
    old.fulfill(response=response)
    page.unroute(PROBE)
    expect(panel.locator("dd").nth(1)).to_contain_text("WAV")
    page.route(PROBE, lambda route: route.fulfill(json={
        "ok": False, "error": "服务暂时忙碌", "code": "temporarily_busy",
    }), times=1)
    output.select_option("flac")
    expect(panel).to_have_attribute("data-state", "retry")
    expect(page.locator("[data-run]")).to_be_disabled()
    with page.expect_request(PROBE) as again:
        page.get_by_role("button", name="重新计算").click()
    assert "probe_id" in json.loads(again.value.post_data)
    expect(panel.locator("dd").nth(1)).to_contain_text("FLAC")
    with page.expect_response(lambda r: r.request.method == "DELETE" and "/preflight/" in r.url) as deletion:
        navigate(page, "qrcode")
    assert deletion.value.ok


def preflight_invalid_response(page):
    """A damaged report cannot silently enable conversion or replace the active upload."""
    # Playwright's route.fetch() only carries the file bytes for in-memory files.
    navigate(page, "convert")
    page.locator("#field-format").select_option("mp4")
    page.locator("#primary-file-input").set_input_files({
        "name": "sample.mp4", "mimeType": "video/mp4", "buffer": fixture("sample.mp4").read_bytes(),
    })
    panel = page.locator("[data-preflight]")
    start = page.locator("[data-preflight-run]")
    run = page.locator("[data-run]")
    original = []

    page.route(PROBE, lambda route: route.fulfill(json="no envelope"), times=1)
    start.click()
    expect(panel).to_have_attribute("data-state", "error")
    expect(run).to_be_disabled()
    page.locator("[data-preflight-cancel]").click()
    expect(run).to_be_enabled()

    def wrong_format(route):
        response = route.fetch().json()
        original.append(response["data"]["probe_id"])
        response["data"]["output"]["format"] = "wav"
        route.fulfill(json=response)

    page.route(PROBE, wrong_format, times=1)
    with page.expect_response(lambda r: r.request.method == "DELETE" and "/preflight/" in r.url) as deletion:
        start.click()
    assert deletion.value.ok and deletion.value.url.endswith("/" + original[0])
    expect(panel).to_have_attribute("data-state", "error")
    expect(run).to_be_disabled()
    expect(page.locator("[data-preflight-cancel]")).to_be_visible()
    with page.expect_response(PROBE) as valid:
        start.click()
    active = valid.value.json()["data"]["probe_id"]
    expect(panel).to_have_attribute("data-state", "ready")

    def stale_id(route):
        response = route.fetch().json()
        response["data"]["probe_id"] = original[0]
        route.fulfill(json=response)

    page.route(PROBE, stale_id, times=1)
    page.locator("#field-format").select_option("wav")
    expect(panel).to_have_attribute("data-state", "retry")
    expect(run).to_be_disabled()
    with page.expect_request(PROBE) as retry:
        page.get_by_role("button", name="重新计算").click()
    assert retry.value.post_data_json["probe_id"] == active
    expect(panel).to_have_attribute("data-state", "ready")
    expect(run).to_be_enabled()
    page.locator("[data-preflight-cancel]").click()
    page.locator("#field-format").select_option("mp3")


def preflight_release(page):
    panel = _open(page)
    page.locator(".media-options summary").click()
    page.get_by_text("读取音轨", exact=True).click()
    expect(panel).to_have_attribute("data-state", "ready")
    start, end = page.get_by_label("起点（秒）"), page.get_by_label("终点（秒）")
    page.locator("#field-trim").select_option("exact")
    start.fill("1")
    end.fill("0.5")
    expect(panel).to_have_attribute("data-state", "blocked")
    expect(page.locator("[data-run]")).to_be_disabled()
    end.fill("50")
    expect(panel).to_have_attribute("data-state", "ready")
    expect(panel).to_contain_text("截到片尾")
    with page.expect_response(lambda r: r.request.method == "DELETE" and "/preflight/" in r.url) as deletion:
        page.locator("[data-preflight-cancel]").click()
    assert deletion.value.ok
    expect(panel).to_be_hidden()
    page.locator("#field-trim").select_option("none")
    page.locator("#primary-file-input").set_input_files(str(fixture("sample.wav")))
    expect(page.locator("[data-preflight-run]")).to_be_hidden()
    expect(page.locator(".batch-panel")).to_be_hidden()
    expect(page.locator("[data-run]")).to_be_enabled()
    page.locator("#field-format").select_option("mp3")
