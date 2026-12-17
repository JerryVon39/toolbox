"""Exercise staged Inno builds with a disposable application ID and user data.

Windows only. Requires psutil, Inno Setup 6 and WebView2. No production uninstall
entry is used. Keep the workspace and logs if any assertion fails.
"""
import argparse
import ctypes as ct
import os
import shutil
import subprocess
import sys
import time
import uuid
import winreg
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
USER = ct.windll.user32
CALLBACK = ct.WINFUNCTYPE(ct.c_int, ct.c_void_p, ct.c_void_p)
USER.SendMessageW.restype = ct.c_ssize_t
HIDDEN = subprocess.STARTUPINFO()
HIDDEN.dwFlags |= subprocess.STARTF_USESHOWWINDOW
HIDDEN.wShowWindow = 0


def reginfo(key):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG + "\\" + key + "_is1") as h:
            return tuple(winreg.QueryValueEx(h, n)[0] for n in ("DisplayVersion", "InstallLocation"))
    except FileNotFoundError:
        return None


def windows(parent=0):
    handles = []

    @CALLBACK
    def visit(hwnd, _):
        handles.append(hwnd)
        return 1

    USER.EnumChildWindows(parent, visit, 0)
    return handles


def title(hwnd, kind=False):
    buf = ct.create_unicode_buffer(512)
    if kind:
        USER.GetClassNameW(hwnd, buf, len(buf))
    else:
        USER.SendMessageTimeoutW(hwnd, 13, len(buf), buf, 2, 400, None)
    return buf.value


def interactive(process, preset):
    deadline = time.monotonic() + 90
    clicked = set()
    seen = False
    descendants = set()
    while process.poll() is None or any(p.is_running() for p in descendants):
        if time.monotonic() > deadline:
            raise TimeoutError(f"uninstall timed out, controls seen: {clicked}")
        try:
            if process.poll() is None:
                descendants.update(psutil.Process(process.pid).children(recursive=True))
        except psutil.NoSuchProcess:
            pass
        pids = {p.pid for p in descendants if p.is_running()} | {process.pid}
        for hwnd in windows():
            pid = ct.c_ulong()
            USER.GetWindowThreadProcessId(hwnd, ct.byref(pid))
            if pid.value not in pids or not USER.IsWindowEnabled(hwnd):
                continue
            children = windows(hwnd)
            if not children:
                continue
            name = title(hwnd)
            if "选择保留的数据" in name:
                if seen:
                    continue
                combo = next((h for h in children if "COMBOBOX" in title(h, True).upper()), 0)
                submit = next((h for h in children if title(h) == "确认选择"), 0)
                if not combo or not submit:
                    continue
                assert USER.SendMessageW(combo, 0x147, 0, 0) == 0
                if preset:
                    USER.SendMessageW(combo, 0x14E, preset, 0)
                    USER.SendMessageW(hwnd, 0x111, (USER.GetDlgCtrlID(combo) & 65535) | 65536, combo)
                USER.PostMessageW(submit, 0xF5, 0, 0)
                seen = True
                print("cleanup preset", preset, flush=True)
            elif title(hwnd, True) == "#32770":
                for child in children:
                    code = USER.GetDlgCtrlID(child)
                    if (code in (1, 6) or title(child) in ("确定", "OK")) and (pid.value, hwnd, child) not in clicked and title(child, True) == "Button":
                        clicked.add((pid.value, hwnd, child))
                        print("uninstaller", name, title(child), flush=True)
                        USER.PostMessageW(child, 0xF5, 0, 0)
                        break
        time.sleep(.2)
    assert process.wait(10) == 0 and seen


FIXTURE = """
import sys, json
sys.path.insert(0,sys.argv[1])
from toolbox import config as c, ownership
for group, path in [
    ('components', c.COMPONENTS_DIR / 'managed/qa'),
    ('runtime', c.COMPONENTS_DIR / 'whisper-qa'),
    ('temp', c.DEFAULT_WHISPER_DIR / '.toolbox-base.pt.part'),
    ('models', c.DATA_DIR.parent / 'external/Toolbox-Whisper/base.pt'),
    ('outputs', c.OUTPUT_DIRS['documents'] / 'published.txt')
]:
    file = path / 'fixture' if group in {'components','runtime'} else path
    file.parent.mkdir(exist_ok=True,parents=True)
    file.write_bytes(b'qa-owned')
    ownership.record(path,group)
"""


def run(root, old, current, compile_only):
    spec = ROOT / "installer/toolbox.iss"
    template = spec.read_text("utf-8-sig")
    prod = template.split('#define MyAppId "{{')[1].split('}')[0]
    production = reginfo("{" + prod + "}")
    root.mkdir(parents=True, exist_ok=True)
    app, data = root / "app", root / "data"
    if root == ROOT or not root.name.startswith("toolbox-qa-"):
        raise ValueError("Use a dedicated toolbox-qa- directory")
    key_path = root / "id"
    if not key_path.exists():
        key_path.write_text(str(uuid.uuid4()), "ascii")
    key = str(uuid.UUID(key_path.read_text("ascii"))).upper()
    if key == prod.upper() or reginfo("{" + key + "}") is not None or app.exists():
        raise ValueError("Refusing to touch an existing installation")
    env = dict(os.environ, TOOLBOX_DATA_DIR=str(data), TOOLBOX_WHISPER_DIR="")
    script = root / "test.iss"
    script.write_text(template.replace(prod, key).replace("多媒体工具箱", "Toolbox QA " + key),
                      encoding="utf-8-sig")
    for file in ("ChineseSimplified.isl", "webview2.iss"):
        shutil.copyfile(spec.with_name(file), root / file)
    iscc = Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe"
    builds = []
    for stage in [old, current]:
        if not (stage / "Toolbox.exe").is_file() or not stage.name.startswith("Toolbox-Portable-"):
            raise ValueError(f"Expected a staged desktop build: {stage}")
        version = stage.name.split("-")[-2]
        setup = root / ("setup-" + version + ".exe")
        if setup.exists():
            raise FileExistsError("Use a fresh workspace")
        subprocess.run([str(iscc), "/Q", "/O" + str(root), "/F" + setup.stem,
                        "/DMyAppVersion=" + version, "/DStageDir=" + str(stage), str(script)],
                       check=True, timeout=150, env=env)
        builds.append((setup, version))
    if compile_only:
        return

    def install(index):
        binary, version = builds[index]
        subprocess.run([str(binary), "/CURRENTUSER", "/VERYSILENT", "/SUPPRESSMSGBOXES",
                        "/NORESTART", "/TASKS=", "/LANG=english", "/DIR=" + str(app),
                        "/LOG=" + str(root / ("install-" + str(time.time_ns()) + ".log"))],
                       timeout=120, check=True, env=env, startupinfo=HIDDEN)
        ver, location = reginfo("{" + key + "}")
        assert ver == version and Path(location) == app and (app / "unins000.exe").is_file()
        print("installed", version, flush=True)

    def uninstall(preset):
        silent = ["/VERYSILENT", "/SUPPRESSMSGBOXES"] if preset is None else []
        process = subprocess.Popen([str(app / "unins000.exe"), *silent, "/NORESTART",
                                    "/LOG=" + str(root / ("remove-" + str(preset) + ".log"))],
                                   env=env, startupinfo=HIDDEN)
        if silent:
            assert process.wait(90) == 0
        else:
            interactive(process, preset)
        assert reginfo("{" + key + "}") is None
        deadline = time.monotonic() + 12
        while app.exists() and time.monotonic() < deadline:
            time.sleep(.2)
        remaining = list(app.rglob("*")) if app.exists() else []
        leftovers = [p for p in remaining if p.is_file()]
        assert not leftovers, leftovers[:6]
        assert reginfo("{" + prod + "}") == production

    install(0)
    keep = {data / "preferences.json": b'{"favorites":["ocr"]}',
            data / "output/.history.json": b'{"version":1,"items":[]}',
            data / "models/whisper/tiny.pt": b"unregistered",
            data / "output/documents/original.txt": b"original",
            root / "external/source.pt": b"external"}
    for path, body in keep.items():
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(body)
    install(1)
    assert all(p.read_bytes() == content for p, content in keep.items())
    print("PASS upgrade and original files", flush=True)
    for mode in (None, 0, 1, 2):
        existing_bytecode = set(app.rglob("*.pyc"))
        subprocess.run([str(app / "Toolbox.exe"), "--verify-backend"], env=env, check=True,
                       startupinfo=HIDDEN, timeout=90)
        generated = set(app.rglob("*.pyc")) - existing_bytecode
        assert not generated, f"Backend wrote bytecode to install directory: {sorted(generated)[:3]}"
        subprocess.run([str(app / "runtime/python.exe"), "-I", "-B", "-c", FIXTURE, str(app)],
                       env=env, check=True, timeout=60)
        owned = [data / "components/managed/qa/fixture", data / "components/whisper-qa/fixture",
                 data / "models/whisper/.toolbox-base.pt.part", root / "external/Toolbox-Whisper/base.pt"]
        published = data / "output/documents/published.txt"
        uninstall(mode)
        assert published.read_bytes() == b"qa-owned"
        for i, (path, body) in enumerate(keep.items()):
            if mode == 2 and i < 2:
                assert not path.exists(), path
            else:
                assert path.read_bytes() == body, path
        for path in owned:
            assert path.exists() == (mode in (None, 0)), path
        print("PASS uninstall", mode, flush=True)
        if mode != 2:
            install(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("root", "old", "current"):
        parser.add_argument(arg, type=lambda x: Path(x).resolve())
    parser.add_argument("--compile-only", action="store_true")
    args = parser.parse_args()
    run(args.root, args.old, args.current, args.compile_only)
