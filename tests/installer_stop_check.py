"""Verify that a running workbench can veto a disposable Inno uninstall."""

import argparse
import ctypes as ct
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import wave
from pathlib import Path

import psutil
from desktop_check import open_tool, run_tool
from desktop_preflight_check import _desktop, _records
from installer_cycle import HIDDEN, ROOT, USER, reginfo, title, windows
from playwright.sync_api import expect

SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]


def setup(root, stage, app, key, env):
    """A random AppId, private install path, no shortcuts or shared runtime changes."""
    original = (ROOT / "installer/toolbox.iss").read_text("utf-8-sig")
    prod = original.split('#define MyAppId "{{')[1].split("}")[0]
    script = original.replace(prod, key).replace("多媒体工具箱", "Toolbox QA " + key)
    script = script.replace(r"{localappdata}\Programs\Toolbox", str(app))
    script = re.sub(r"(?s)\[Icons\].*?\[Run\]", "[Run]", script)
    if prod in script or "{autoprograms}" in script or str(app) not in script or reginfo("{" + key + "}"):
        raise ValueError("Unrecognized installer or invalid QA isolation")
    (root / "test.iss").write_text(script, encoding="utf-8-sig")
    shutil.copy2(ROOT / "installer/ChineseSimplified.isl", root)
    (root / "webview2.iss").write_text("function EnsureWebView2(): String; begin Result := ''; end;",
                                       encoding="utf-8-sig")
    version = re.search(r'^VERSION = "([\d.]+)"', (stage / "toolbox/config.py").read_text("utf8"), re.MULTILINE)[1]
    compiler = Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe"
    subprocess.run([compiler, "/Q", "/O" + str(root), "/Fsetup", "/DMyAppVersion=" + version,
                    "/DStageDir=" + str(stage), root / "test.iss"], check=True, timeout=180, env=env)
    subprocess.run([root / "setup.exe", *SILENT, "/CURRENTUSER", "/TASKS=", "/LANG=english",
                    "/DIR=" + str(app)], check=True, timeout=120, env=env, startupinfo=HIDDEN)
    assert Path(reginfo("{" + key + "}")[1]) == app


def veto(app, env, desktop, *, silent):
    """Answer only dialogs belonging to this temporary app and uninstaller."""
    args = SILENT if silent else ["/NORESTART"]
    process = subprocess.Popen([app / "unins000.exe", *args], env=env, startupinfo=HIDDEN)
    deadline = time.monotonic() + 35
    descendants = set()
    clicked = set()
    refusals = 0
    while process.poll() is None:
        if time.monotonic() > deadline:
            raise TimeoutError(f"Uninstall didn't stop. QA dialogs: {clicked}")
        try:
            descendants.update(psutil.Process(process.pid).children(recursive=True))
        except psutil.NoSuchProcess:
            pass
        pids = {p.pid for p in descendants if p.is_running()} | {process.pid, desktop.pid}
        for hwnd in windows():
            pid = ct.c_ulong()
            USER.GetWindowThreadProcessId(hwnd, ct.byref(pid))
            if pid.value not in pids or not USER.IsWindowEnabled(hwnd) or title(hwnd, True) != "#32770":
                continue
            draft = pid.value == desktop.pid
            label = title(hwnd)
            if draft and label != "未保存的更改":
                continue
            for child in windows(hwnd):
                code = USER.GetDlgCtrlID(child)
                marker = (pid.value, hwnd, label, code)
                if marker in clicked or title(child, True) != "Button":
                    continue
                if (draft and code == 7) or (not draft and code in (1, 6)):
                    clicked.add(marker)
                    refusals += int(draft)
                    USER.PostMessageW(child, 0xF5, 0, 0)
                    break
        time.sleep(.06)
    print("uninstall exit", process.returncode, "draft prompts", refusals, "dialogs", len(clicked), flush=True)
    assert process.returncode != 0 and desktop.poll() is None
    if silent:
        assert not clicked
    else:
        assert refusals == 1


def _prepare_speech(stage, data, release, sample):
    archive = next((release / "assets").glob("Toolbox-*-Whisper-runtime-x64.zip"))
    model = next((release / "Whisper").glob("Toolbox-Portable-*/models/whisper/base.pt"))
    # Reuse the packaged offline importer and its checksum/ownership checks.
    install = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from toolbox import model_manager as manager
for key, path in zip(('whisper-runtime', 'base'), map(Path, sys.argv[2:])):
    info = manager.start(key, 'file', path.stat().st_size)
    with path.open('rb') as stream:
        offset = 0
        while chunk := stream.read(manager.CHUNK):
            manager.accept_chunk(info['id'], offset, chunk)
            offset += len(chunk)
    while manager._busy():
        time.sleep(.1)
    assert manager._job['status'] == 'done', manager._job
    print('PASS offline import', key, flush=True)
"""
    subprocess.run([stage / "runtime/python.exe", "-I", "-B", "-c", install, stage, archive, model],
                   env=dict(os.environ, TOOLBOX_DATA_DIR=str(data), TOOLBOX_WHISPER_DIR=""),
                   check=True, timeout=180, startupinfo=HIDDEN)
    audio = data.parent / "long.wav"
    with wave.open(str(sample)) as source, wave.open(str(audio), "wb") as target:
        target.setparams(source.getparams())
        target.writeframes(source.readframes(source.getnframes()) * 18)
    return audio


def exercise(root, app, data, key, env, audio):
    sentinel = data / "output/documents/existing.txt"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_bytes(b"existing")
    before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in app.rglob("*") if p.is_file()}

    def intact():
        assert Path(reginfo("{" + key + "}")[1]) == app
        assert sentinel.read_bytes() == b"existing"
        assert before == {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in app.rglob("*") if p.is_file()}

    with _desktop(app, data) as (page, desktop):
        try:
            source = root / "sample.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\nOriginal\n", encoding="utf8")
            open_tool(page, "subtitle-convert")
            page.locator(".editor-launch input").set_input_files(str(source))
            dialog = page.locator(".subtitle-editor[open]")
            dialog.get_by_label("字幕正文").fill("unsaved edit")
            for silent in (True, False):
                veto(app, env, desktop, silent=silent)
                intact()
                expect(dialog.get_by_label("字幕正文")).to_have_value("unsaved edit")
            print("PASS silent and interactive refusal retained draft, app files and registration", flush=True)
            dialog.get_by_text("放弃草稿").click()
            dialog.get_by_text("确认放弃").click()
            if audio:
                open_tool(page, "transcribe")
                page.locator("#field-model").select_option("base")
                page.locator("#primary-file-input").set_input_files(str(audio))
                run_tool(page)
                page.wait_for_function("""async () => {
                    const tasks = (await (await fetch('/api/tasks')).json()).data.items;
                    if (tasks.some(t => t.status === 'error')) throw new Error(tasks[0].error);
                    return tasks.some(t => t.stage === 'transcribing' && t.status === 'processing');
                }""", timeout=90000)
                veto(app, env, desktop, silent=True)
                intact()
                task = _records(page, "/api/tasks")[0]
                assert task["status"] == "processing", task
                page.locator("[data-cancel]").click()
                expect(page.locator("[data-status]")).to_contain_text("转写已取消", timeout=60000)
                print("PASS uninstall left Whisper running until explicit task cancellation", flush=True)
            # Once the draft and any active task are resolved, the same
            # maintenance signal must close the host, including a nonempty
            # task list containing only finished jobs.
            subprocess.run([app / "Toolbox.exe", "--stop", "--maintenance", "--silent"],
                           env=env, startupinfo=HIDDEN, check=True, timeout=20)
            desktop.wait(timeout=10)
            print("PASS maintenance stop after pending work was resolved", flush=True)
        except BaseException:
            if desktop.poll() is None:
                desktop.kill()
                desktop.wait(timeout=10)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="Local unpacked Core directory")
    parser.add_argument("--release", type=Path, help="Matching release with Whisper and assets directories")
    parser.add_argument("--sample", type=Path, help="About 10 seconds of English speech, PCM WAV")
    args = parser.parse_args()
    if bool(args.release) != bool(args.sample):
        parser.error("Supply both --release and --sample for real transcription")
    stage = args.stage.resolve()
    subprocess.run([stage / "Toolbox.exe", "--runtime-check"], check=True, timeout=15)
    with tempfile.TemporaryDirectory(prefix="toolbox-qa-veto-", ignore_cleanup_errors=True) as folder:
        root = Path(folder).resolve()
        app, data = root / "app", root / "data"
        key = str(uuid.uuid4()).upper()
        env = dict(os.environ, TOOLBOX_DATA_DIR=str(data), TOOLBOX_WHISPER_DIR="")
        print("QA workspace", root, "AppId", key, flush=True)
        audio = _prepare_speech(stage, data, args.release, args.sample) if args.sample else None
        setup(root, stage, app, key, env)
        try:
            exercise(root, app, data, key, env, audio)
        finally:
            registration = reginfo("{" + key + "}")
            if registration and Path(registration[1]) == app:
                subprocess.run([app / "unins000.exe", *SILENT], env=env, check=True,
                               startupinfo=HIDDEN, timeout=90)
        assert not reginfo("{" + key + "}")
        assert not (app / "Toolbox.exe").exists()
        assert (data / "output/documents/existing.txt").read_bytes() == b"existing"
        print("PASS final silent uninstall after exit, data preserved")


if __name__ == "__main__":
    main()
