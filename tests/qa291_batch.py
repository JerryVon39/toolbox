"""Run only batch preflight checks with python tests/qa291_batch.py [--port N]."""

import argparse
import io
import re
import tempfile
import wave
from pathlib import Path

from _harness import start_server
from playwright.sync_api import expect, sync_playwright
from preflight_fixtures import multitrack, run
from workbench_check import navigate

PROBE = "/api/ffmpeg/preflight"
JOBS = "/api/ffmpeg/convert/jobs"
QUEUE = ".batch-panel"
REPORT = "[data-batch-report]"
WAIT = 30_000


def _file(name, raw):
    mime = {"mkv": "video/x-matroska", "mp4": "video/mp4", "wav": "audio/wav"}[name.split(".")[-1]]
    return {"name": name, "mimeType": mime, "buffer": raw}


def _sound(name, frames=4800):
    out = io.BytesIO()
    with wave.open(out, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(bytes(frames * 2))
    return _file(name + ".wav", out.getvalue())


def _movie(name, *, silent=False):
    with tempfile.TemporaryDirectory(prefix="qa-batch-") as temp:
        movie = Path(temp) / "short.mp4"
        sound = [] if silent else ["-f", "lavfi", "-i", "sine=f=440:d=0.5", "-c:a", "aac"]
        run("ffmpeg", "-f", "lavfi", "-i", "color=s=160x96:d=0.5", *sound, "-c:v", "libx264", movie)
        return _file(name + ".mp4", movie.read_bytes())


def _complex():
    with tempfile.TemporaryDirectory(prefix="qa-batch-") as temp:
        return _file("tracks.mkv", multitrack(Path(temp)).read_bytes())


def _fields(request):
    if "application/json" in request.headers.get("content-type", ""):
        return request.post_data_json
    body = request.post_data_buffer or b""
    result = {key.decode(): value.decode() for key, value in re.findall(
        rb'Content-Disposition: form-data; name="(\w+)"\r\n\r\n([^\r\n]*)', body)}
    if match := re.search(rb'filename="([^"]*)"', body):
        result["file"] = match[1].decode()
    return result


class Traffic:
    """Count uploads separately from plan changes, job submissions and polling."""

    def __init__(self, page):
        self.probes, self.jobs, self.events = [], [], []
        # Chromium may omit multipart bytes for passive request listeners.
        # Forward unmodified requests through Playwright for the body assertions.
        page.route("**" + PROBE, lambda route: route.continue_())
        page.route("**" + JOBS, lambda route: route.continue_())
        page.on("request", self.record)

    def record(self, request):
        if request.method != "POST":
            return
        if request.url.endswith(PROBE):
            self.probes.append(request)
            self.events.append("probe")
        elif request.url.endswith(JOBS):
            self.jobs.append(request)
            self.events.append("job")

    @property
    def uploads(self):
        return [body["file"] for req in self.probes if "file" in (body := _fields(req))]

    def check_jobs(self, numbers):
        bodies = [_fields(req) for req in self.jobs]
        assert [int(row["batch_index"]) for row in bodies] == numbers, bodies
        assert all(row.get("probe_id") and "file" not in row for row in bodies), bodies
        assert len({row["probe_id"] for row in bodies}) == len(bodies), bodies


def _select(page, target, files, *, queue=True):
    navigate(page, "convert")
    traffic = Traffic(page)
    page.locator("#field-format").select_option(target)
    page.locator("#primary-file-input").set_input_files(files)
    expect(page.locator(".file-queue-name")).to_have_count(len(files))
    if queue:
        page.locator("[data-preflight-queue]").check()
    assert not traffic.events
    return traffic


def _row(page, state):
    return page.locator(f"{QUEUE} > ol > li[data-state={state}]")


def _action(page, label):
    page.locator(QUEUE).get_by_role("button", name=label, exact=True).click()


def _double_click(button):
    # Keep the original node for the second click even if the UI redraws.
    button.evaluate("element => { element.click(); element.click(); }")


def _snapshot(page):
    return page.evaluate("""async () => {
      const get = async path => (await (await fetch('/api/' + path)).json()).data;
      const {uploads, total} = await get('storage');
      const history = (await get('history?limit=100')).items.map(item => item.id);
      return {uploads, total, history};
    }""")


def _check_private(page, *tokens):
    saved = page.evaluate("JSON.stringify(sessionStorage) + JSON.stringify(localStorage)")
    assert all(key and key not in saved for key in tokens)


def batch_review(page):
    """Low-risk items progress in order. Each risky item needs a fresh choice."""
    movie, risky = _movie("plain"), _complex()
    files = [movie, risky, {**risky, "name": "skip.mkv"}, {**movie, "name": "last.mp4"}]
    trace = _select(page, "mp4", files)
    _double_click(page.locator("[data-run]"))
    review = _row(page, "review")
    expect(review).to_contain_text("tracks.mkv", timeout=WAIT)
    expect(page.locator(".batch-review")).to_contain_text("附件")
    assert trace.events == ["probe", "job", "probe"], trace.events
    trace.check_jobs([1])
    _action(page, "停止后续")
    _double_click(page.locator("[data-review-confirm]"))
    expect(_row(page, "done")).to_have_count(2, timeout=WAIT)
    expect(_row(page, "pending")).to_have_count(2)
    assert trace.uploads == ["plain.mp4", "tracks.mkv"]
    trace.check_jobs([1, 2])
    navigate(page, "qrcode")
    navigate(page, "convert")
    _action(page, "继续队列")
    expect(review).to_contain_text("skip.mkv", timeout=WAIT)
    page.locator("[data-review-skip]").click()
    expect(_row(page, "done")).to_have_count(3, timeout=WAIT)
    expect(_row(page, "skipped")).to_have_count(1)
    trace.check_jobs([1, 2, 4])
    assert trace.uploads == [item["name"] for item in files]
    names = _row(page, "done").locator("a[download]").evaluate_all("rows => rows.map(a => a.download)")
    assert names == ["01-plain.mp4", "02-tracks.mp4", "04-last.mp4"], names
    _action(page, "清空队列")


def batch_blocked(page):
    trace = _select(page, "wav", [_movie("no-audio", silent=True), _sound("valid")])
    held = []

    def hold(route):
        held.append(route)
        page.evaluate("window.qaQueueHeld = true")

    page.route("**" + PROBE, hold, times=1)
    page.locator("[data-run]").click()
    page.wait_for_function("window.qaQueueHeld === true")
    expect(_row(page, "checking")).to_have_count(1)
    expect(_row(page, "pending")).to_have_count(1)
    assert trace.events == ["probe"]
    held.pop().continue_()
    blocked = _row(page, "blocked")
    expect(blocked).to_contain_text("no-audio.mp4", timeout=WAIT)
    expect(page.locator(".batch-review")).to_contain_text("没有音轨")
    expect(page.locator("[data-review-confirm]")).to_be_hidden()
    assert trace.events == ["probe"]
    page.locator("[data-review-skip]").click()
    expect(_row(page, "skipped")).to_have_count(1)
    expect(_row(page, "done")).to_have_count(1, timeout=WAIT)
    trace.check_jobs([2])
    assert trace.uploads == ["no-audio.mp4", "valid.wav"]
    _action(page, "清空队列")


def batch_cancel_retry(page):
    """Release a held lease, retry only the failed probe, and replace an input."""
    trace = _select(page, "wav", [_complex(), _sound("retry")])
    with page.expect_response("**" + PROBE) as first:
        page.locator("[data-run]").click()
    token = first.value.json()["data"]["probe_id"]
    expect(_row(page, "review")).to_have_count(1, timeout=WAIT)
    _action(page, "停止后续")
    with page.expect_response("**" + PROBE + "/" + token) as release:
        _action(page, "取消当前")
    assert release.value.ok and release.value.request.method == "DELETE"
    expect(_row(page, "cancelled")).to_have_count(1)
    expect(_row(page, "pending")).to_have_count(1)
    assert not trace.jobs
    page.route("**" + PROBE, lambda route: route.fulfill(status=503, json={
        "ok": False, "error": "预检服务暂时不可用", "code": "temporarily_busy"}), times=1)
    _action(page, "继续队列")
    expect(_row(page, "error")).to_have_count(1)
    assert not trace.jobs
    _action(page, "重试失败项")
    done = _row(page, "done")
    expect(done).to_have_count(1, timeout=WAIT)
    first_result = done.locator("a").get_attribute("href")
    trace.check_jobs([2])
    _row(page, "cancelled").locator('input[type=file]').set_input_files(_sound("replacement"))
    _action(page, "继续队列")
    expect(done).to_have_count(2, timeout=WAIT)
    assert done.nth(1).locator("a").get_attribute("href") == first_result
    trace.check_jobs([2, 1])
    assert trace.uploads == ["tracks.mkv", "retry.wav", "retry.wav", "replacement.wav"]
    _action(page, "清空队列")


def batch_refresh(page):
    """Expired approval cannot convert, and reselecting a source requires a new probe."""
    risky = _complex()
    second = {**risky, "name": "second.mkv"}
    trace = _select(page, "mp4", [risky, second])
    with page.expect_response("**" + PROBE) as first:
        page.locator("[data-run]").click()
    token = first.value.json()["data"]["probe_id"]
    review = _row(page, "review")
    expect(review).to_contain_text("tracks.mkv", timeout=WAIT)
    _check_private(page, token)
    # Invalidate the actual lease on the local server without waiting ten minutes.
    assert page.request.delete(page.evaluate("location.origin") + PROBE + "/" + token).ok
    with page.expect_response("**" + JOBS) as expired:
        page.locator("[data-review-confirm]").click()
    assert expired.value.status == 410
    page.locator("[data-review-retry]").click()
    expect(review).to_contain_text("tracks.mkv", timeout=WAIT)
    expect(page.locator("[data-review-confirm]")).to_be_visible()
    assert trace.events == ["probe", "job", "probe"]
    with page.expect_response("**" + PROBE, timeout=WAIT) as waiting:
        page.locator("[data-review-confirm]").click()
    expect(review).to_contain_text("second.mkv")
    first_url = _row(page, "done").locator("a").get_attribute("href")
    _check_private(page, waiting.value.json()["data"]["probe_id"])
    page.reload()
    expect(_row(page, "missing")).to_have_count(1)
    expect(_row(page, "done").locator("a")).to_have_attribute("href", first_url)
    trace.check_jobs([1, 1])  # The first attempt received a real 410, never a task ID.
    _row(page, "missing").locator("input[type=file]").set_input_files({**risky, "name": "changed.mkv"})
    _action(page, "继续队列")
    expect(review).to_contain_text("changed.mkv", timeout=WAIT)
    assert trace.uploads == ["tracks.mkv", "tracks.mkv", "second.mkv", "changed.mkv"]
    trace.check_jobs([1, 1])
    page.locator("[data-review-confirm]").click()
    expect(_row(page, "done")).to_have_count(2, timeout=WAIT)
    trace.check_jobs([1, 1, 2])
    assert _row(page, "done").first.locator("a").get_attribute("href") == first_url
    _action(page, "清空队列")
    _lost_job_response(page)


def _lost_job_response(page):
    """A queued POST with no client acknowledgement must never be reissued."""
    trace = _select(page, "wav", [_sound("accepted"), _sound("never-sent")])
    ids = []

    def disconnect(route):
        response = route.fetch()
        assert response.status == 202
        ids.append(response.json()["data"]["task_id"])
        route.abort()

    page.route("**" + JOBS, disconnect, times=1)
    page.locator("[data-run]").click()
    expect(_row(page, "unknown")).to_have_count(1, timeout=WAIT)
    expect(_row(page, "pending")).to_have_count(1)
    page.reload()
    expect(_row(page, "unknown")).to_have_count(1)
    expect(_row(page, "missing")).to_have_count(1)
    page.locator("#tasksBtn").click()
    expect(page.locator(f'[data-task="{ids[0]}"]')).to_have_attribute("data-phase", "done", timeout=WAIT)
    page.keyboard.press("Escape")
    trace.check_jobs([1])
    assert trace.uploads == ["accepted.wav"]
    _action(page, "清空队列")


def batch_release_race(page):
    """Pause during DELETE, then lose the next job's acknowledgement to a malformed 202."""
    trace = _select(page, "wav", [_complex(), _sound("accepted"), _sound("pending")])
    held = []

    def hold(route):
        held.append((route, route.fetch()))
        page.evaluate("window.qaReleaseHeld = true")

    page.route("**" + PROBE + "/*", hold, times=1)
    page.locator("[data-run]").click()
    page.locator("[data-review-skip]").click(timeout=WAIT)
    page.wait_for_function("window.qaReleaseHeld === true")
    expect(_row(page, "releasing")).to_have_count(1)
    expect(page.locator(QUEUE).get_by_text("清空队列")).to_be_hidden()
    _action(page, "停止后续")
    route, response = held.pop()
    route.fulfill(response=response)
    expect(_row(page, "skipped")).to_have_count(1)
    expect(_row(page, "pending")).to_have_count(2)
    assert not trace.jobs
    accepted = []

    def truncate(route):
        reply = route.fetch()
        assert reply.status == 202
        accepted.append(reply.json()["data"]["task_id"])
        route.fulfill(status=202, content_type="application/json", body='{"ok":true,"data":')

    page.route("**" + JOBS, truncate, times=1)
    _action(page, "继续队列")
    expect(_row(page, "unknown")).to_have_count(1, timeout=WAIT)
    expect(_row(page, "pending")).to_have_count(1)
    expect(page.locator(QUEUE).get_by_text("重试失败项")).to_be_hidden()
    trace.check_jobs([2])
    assert len(accepted) == 1
    page.locator("#tasksBtn").click()
    expect(page.locator(f'[data-task="{accepted[0]}"]')).to_have_attribute("data-phase", "done", timeout=WAIT)
    page.keyboard.press("Escape")
    _action(page, "清空队列")


def _report_ready(page):
    report = page.locator(REPORT)
    expect(report).to_have_attribute("data-state", "ready", timeout=WAIT)
    return report.locator("[data-batch-entry]")


def batch_report(page):
    """A report is metadata only. Recalculate locally and recheck each queued input."""
    files = [_movie("plain"), _complex(), _movie("mute", silent=True)]
    trace = _select(page, "mp4", files, queue=False)
    before = _snapshot(page)
    _double_click(page.locator("[data-batch-preflight]"))
    rows = _report_ready(page)
    expect(rows).to_have_count(3)
    for i, state in enumerate(("ready", "review", "ready")):
        expect(rows.nth(i)).to_have_attribute("data-state", state)
    assert trace.uploads == [item["name"] for item in files]
    assert all(_fields(r).get("summary_only") == "1" for r in trace.probes)
    summaries = [r.response().json()["data"]["summary_id"] for r in trace.probes]
    assert len(set(summaries)) == len(files)
    _check_private(page, *summaries)
    assert _snapshot(page) == before and not trace.jobs
    expect(page.locator("[data-preflight-queue]")).to_be_checked()

    # Switching to audio-only output blocks the silent movie. Reuse summaries,
    # never re-read all three media files while the format control changes.
    page.locator("#field-format").select_option("wav")
    expect(rows.nth(2)).to_have_attribute("data-state", "blocked", timeout=WAIT)
    _report_ready(page)
    expect(rows.nth(2)).to_contain_text("音轨")
    updates = [_fields(r) for r in trace.probes[3:]]
    assert [body["summary_id"] for body in updates] == summaries
    assert all(body["format"] == "wav" and "file" not in body for body in updates)
    assert _snapshot(page) == before and not trace.jobs
    # Cancel one eligible item. Neither that item nor the blocked item should
    # be submitted. The remaining risky file must still ask for confirmation.
    page.locator("[data-inspect-safe]").click()
    expect(rows.first.locator('input[type="checkbox"]')).to_be_checked()
    expect(rows.nth(1).locator('input[type="checkbox"]')).not_to_be_checked()
    expect(rows.nth(2).locator('input[type="checkbox"]')).to_be_disabled()
    rows.first.locator('input[type="checkbox"]').uncheck()
    expect(page.locator("[data-run]")).to_be_disabled()
    page.locator("[data-inspect-all]").click()
    expect(rows.nth(1).locator('input[type="checkbox"]')).to_be_checked()
    rows.first.locator('input[type="checkbox"]').uncheck()
    _double_click(page.locator("[data-run]"))
    expect(_row(page, "review")).to_contain_text("tracks.mkv", timeout=WAIT)
    assert not trace.jobs
    assert trace.uploads == ["plain.mp4", "tracks.mkv", "mute.mp4", "tracks.mkv"]
    assert "summary_only" not in _fields(trace.probes[-1])
    page.locator("[data-review-confirm]").click()
    expect(_row(page, "done")).to_have_count(1, timeout=WAIT)
    trace.check_jobs([2])
    expect(_row(page, "skipped")).to_have_count(2)
    expect(_row(page, "done").locator("a")).to_have_attribute("download", "02-tracks.wav")
    job = _fields(trace.jobs[0])
    assert job["format"] == "wav" and job["probe_id"] not in summaries and "file" not in job
    _action(page, "清空队列")


def batch_report_resume(page):
    """Pause after the first upload. Only the expired summary needs a new upload."""
    files = [_sound("first"), _sound("next", 8000), _sound("last", 9600)]
    trace = _select(page, "wav", files, queue=False)
    before = _snapshot(page)
    held = []

    def hold(route):
        # Hold the real result so stopping the next check does not race a
        # fast FFprobe. A second request before release would be a bug.
        held.append((route, route.fetch()))
        page.evaluate("window.qaSummaryHeld = true")

    page.route("**" + PROBE, hold, times=1)
    report = page.locator(REPORT)
    page.locator("[data-batch-preflight]").click()
    page.wait_for_function("window.qaSummaryHeld === true")
    expect(report).to_have_attribute("data-state", "checking")
    expect(page.locator("[data-run]")).to_be_disabled()
    page.locator("[data-inspect-stop]").click()
    assert trace.uploads == ["first.wav"]
    route, response = held.pop()
    route.fulfill(response=response)
    expect(report).to_have_attribute("data-state", "paused")
    expect(page.locator("[data-run]")).to_be_disabled()
    assert trace.uploads == ["first.wav"] and _snapshot(page) == before
    _double_click(page.locator("[data-inspect-resume]"))
    rows = _report_ready(page)
    expect(rows).to_have_count(3)
    assert trace.uploads == ["first.wav", "next.wav", "last.wav"]
    token = trace.probes[1].response().json()["data"]["summary_id"]
    assert page.request.delete(page.evaluate("location.origin") + PROBE + "/" + token).ok
    page.locator("#field-format").select_option("flac")
    expect(rows.nth(1)).to_have_attribute("data-state", "error", timeout=WAIT)
    _report_ready(page)
    expect(rows.nth(1).locator('input[type="checkbox"]')).to_be_disabled()
    assert trace.uploads == ["first.wav", "next.wav", "last.wav"]
    page.locator("[data-inspect-retry]").click()
    expect(rows.nth(1)).to_have_attribute("data-state", "ready", timeout=WAIT)
    _report_ready(page)
    assert trace.uploads == ["first.wav", "next.wav", "last.wav", "next.wav"]
    assert not trace.jobs and _snapshot(page) == before
    released = trace.probes[-1].response().json()["data"]["summary_id"]
    with page.expect_response("**" + PROBE + "/" + released) as deletion:
        page.locator("[data-inspect-close]").click()
    assert deletion.value.request.method == "DELETE" and deletion.value.ok
    expect(report).to_be_hidden()
    page.reload()
    expect(page.locator(".tool-view[data-tool=convert]")).to_be_visible()
    expect(report).to_be_hidden()
    assert len(trace.uploads) == 4 and not trace.jobs


def batch_report_order(page):
    """Reorder identical names, then add a new item without reading earlier inputs again."""
    original = [_sound("same", 3200), _sound("same", 8000), _sound("third", 6400)]
    trace = _select(page, "wav", original, queue=False)
    page.locator("[data-batch-preflight]").click()
    rows = _report_ready(page)
    expect(rows.first).to_contain_text("0.2 秒")
    rows.first.locator("input").uncheck()
    page.locator('.file-queue [data-move="down"]').first.click()
    expect(rows.first).to_contain_text("0.5 秒")
    expect(rows.nth(1).locator("input")).not_to_be_checked()
    expect(rows.first.locator("input")).to_be_checked()
    page.locator(".file-queue-remove").last.click()
    expect(rows).to_have_count(2)
    expect(rows.nth(1).locator("input")).not_to_be_checked()
    page.locator("#primary-file-input").set_input_files(_sound("new", 7200))
    expect(page.locator(REPORT)).to_have_attribute("data-state", "paused")
    expect(page.locator("[data-run]")).to_be_disabled()
    assert len(trace.uploads) == 3
    page.locator("[data-inspect-resume]").click()
    _report_ready(page)
    assert trace.uploads == ["same.wav", "same.wav", "third.wav", "new.wav"]
    expect(rows.nth(1).locator("input")).not_to_be_checked()
    expect(page.locator(".panel-input .panel-tag")).to_have_text("已选 2/3 项")
    page.locator("[data-run]").click()
    expect(_row(page, "done")).to_have_count(2, timeout=WAIT)
    trace.check_jobs([1, 3])
    assert trace.uploads[-2:] == ["same.wav", "new.wav"]
    with page.expect_download() as download:
        _row(page, "done").first.locator("a").click()
    with wave.open(str(download.value.path()), "rb") as audio:
        assert audio.getnframes() == 8000
    _action(page, "清空队列")


def batch_invalid_acknowledgements(page):
    """Reject a stale format, then lose a real job reply at the desktop bridge."""
    trace = _select(page, "wav", [_sound("stale"), _sound("accepted"), _sound("waiting")])
    accepted = []

    def wrong_format(route):
        payload = route.fetch().json()
        payload["data"]["output"]["format"] = "mp3"
        route.fulfill(json=payload)

    def bridge_error(route):
        response = route.fetch()
        assert response.status == 202
        accepted.append(response.json()["data"]["task_id"])
        route.fulfill(status=503, json={
            "ok": False, "code": "desktop_unavailable", "error": "桌面后端暂不可用",
        })

    page.route("**" + PROBE, wrong_format, times=1)
    page.route("**" + JOBS, bridge_error, times=1)
    page.locator("[data-run]").click()
    expect(_row(page, "unknown")).to_contain_text("accepted.wav", timeout=WAIT)
    expect(_row(page, "error")).to_contain_text("stale.wav")
    expect(_row(page, "pending")).to_contain_text("waiting.wav")
    trace.check_jobs([2])
    page.locator("#tasksBtn").click()
    expect(page.locator(f'[data-task="{accepted[0]}"]')).to_have_attribute("data-phase", "done", timeout=WAIT)
    page.keyboard.press("Escape")
    _action(page, "重试失败项")
    expect(_row(page, "done")).to_contain_text("stale.wav", timeout=WAIT)
    expect(_row(page, "unknown")).to_contain_text("accepted.wav")
    trace.check_jobs([2, 1])
    _action(page, "清空队列")


def batch_resume_poll(page):
    """Repeated status failures must not turn a known job into a new POST."""
    trace = _select(page, "wav", [_sound("poll"), _sound("pending")])
    page.route("**" + JOBS + "/*", lambda route: route.fulfill(
        status=503, json={"ok": False, "code": "desktop_unavailable", "error": "暂不可用"}), times=3)
    page.locator("[data-run]").click()
    expect(_row(page, "disconnected")).to_have_count(1, timeout=WAIT)
    expect(_row(page, "pending")).to_have_count(1)
    expect(page.locator(QUEUE).get_by_text("重试失败项")).to_be_hidden()
    trace.check_jobs([1])
    page.reload()
    expect(_row(page, "disconnected")).to_have_count(1)
    _action(page, "继续查询")
    expect(_row(page, "done")).to_contain_text("poll.wav", timeout=WAIT)
    expect(_row(page, "missing")).to_have_count(1)
    trace.check_jobs([1])
    assert trace.uploads == ["poll.wav"]
    _action(page, "清空队列")


def batch_stalled_preflight(page):
    """An unresponsive probe can be retried without running later files."""
    trace = _select(page, "wav", [_sound("stuck"), _sound("later")])
    page.clock.install()
    held = []

    def hold(route):
        held.append(route)
        page.evaluate("window.qaUploadStalled = true")

    page.route("**" + PROBE, hold, times=1)
    page.locator("[data-run]").click()
    page.wait_for_function("window.qaUploadStalled === true")
    page.clock.fast_forward(91_000)
    expect(_row(page, "error")).to_contain_text("超时")
    held.pop().abort()
    expect(_row(page, "pending")).to_have_count(1)
    assert not trace.jobs
    _action(page, "重试失败项")
    expect(_row(page, "done")).to_have_count(1, timeout=WAIT)
    trace.check_jobs([1])
    _action(page, "继续队列")
    expect(_row(page, "done")).to_have_count(2, timeout=WAIT)
    trace.check_jobs([1, 2])
    _action(page, "清空队列")


def batch_format_race(page):
    """A delayed response for the old format cannot enable an obsolete selection."""
    trace = _select(page, "wav", [_sound("first"), _sound("next")], queue=False)
    page.locator("[data-batch-preflight]").click()
    rows = _report_ready(page)
    rows.first.locator("input").uncheck()
    held = []

    def hold(route):
        held.append((route, route.fetch()))
        page.evaluate("window.qaFormatHeld = true")

    page.route("**" + PROBE, hold, times=1)
    page.locator("#field-format").select_option("mp3")
    page.wait_for_function("window.qaFormatHeld === true")
    page.locator("#field-format").select_option("flac")
    expect(page.locator("[data-run]")).to_be_disabled()
    route, response = held.pop()
    route.fulfill(response=response)
    _report_ready(page)
    for row in rows.all():
        expect(row).to_contain_text("FLAC")
    expect(rows.first.locator("input")).not_to_be_checked()
    assert trace.uploads == ["first.wav", "next.wav"]
    page.locator("[data-run]").click()
    expect(_row(page, "done")).to_have_count(1, timeout=WAIT)
    trace.check_jobs([2])
    assert _fields(trace.jobs[0])["format"] == "flac"
    _action(page, "清空队列")


SCENARIOS = (
    batch_review, batch_blocked, batch_cancel_retry, batch_refresh,
    batch_report, batch_report_resume, batch_release_race, batch_report_order,
    batch_invalid_acknowledgements, batch_resume_poll, batch_stalled_preflight, batch_format_race,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5099)
    args = parser.parse_args()
    server = start_server(args.port)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for scenario in SCENARIOS:
                page = browser.new_page(viewport={"width": 1366, "height": 768}, locale="zh-CN")
                errors = []
                page.on("pageerror", lambda e, current=errors: current.append(str(e)))
                try:
                    page.goto(server.base + "/#/", wait_until="networkidle")
                    scenario(page)
                    assert not errors, errors
                    print("PASS", scenario.__name__, flush=True)
                finally:
                    page.close()
            browser.close()
    finally:
        server.stop()


if __name__ == "__main__":
    main()
