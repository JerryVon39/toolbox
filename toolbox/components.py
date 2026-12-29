"""Windows tool discovery, explicit preferences and verified portable installs."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from . import config, jobs, ownership
from .component_catalog import PACKAGES
from .helpers import ToolError

PROGRAMS = ("ffmpeg", "ffprobe", "pandoc", "tesseract")
_guard = threading.RLock()
_users = 0
_fallback = {}


@contextmanager
def using():
    global _users
    with _guard:
        _users += 1
    try:
        yield
    finally:
        with _guard:
            _users -= 1


@contextmanager
def changing():
    with _guard:
        if _users or jobs.count("processing"):
            raise ToolError("工具正在运行或检测中，请稍后重试。", "component_busy", 409)
        yield


def package_path(name):
    return config.COMPONENTS_DIR / "managed" / (name + "-" + PACKAGES[name]["sha"][:16])


def preferences():
    try:
        data = json.loads((config.DATA_DIR / "engine-paths.json").read_text("ascii"))
        return {k: v for k, v in data.items() if isinstance(v, str)}
    except (AttributeError, ValueError, OSError):
        return {}


def _registry(name):
    import winreg as reg
    prefix = r"Software\Microsoft\Windows\CurrentVersion"
    for hive in (reg.HKEY_CURRENT_USER, reg.HKEY_LOCAL_MACHINE):
        for view in (reg.KEY_WOW64_64KEY, reg.KEY_WOW64_32KEY):
            access = reg.KEY_READ | view
            try:
                with reg.OpenKey(hive, prefix + "\\App Paths\\" + name + ".exe", 0, access) as key:
                    yield Path(reg.QueryValue(key, None).strip('"')).parent
            except OSError:
                pass
            try:
                with reg.OpenKey(hive, prefix + "\\Uninstall", 0, access) as root:
                    for i in range(reg.QueryInfoKey(root)[0]):
                        try:
                            with reg.OpenKey(root, reg.EnumKey(root, i), 0, access) as key:
                                if reg.QueryValueEx(key, "DisplayName")[0].lower().startswith(name):
                                    yield Path(reg.QueryValueEx(key, "InstallLocation")[0].strip('"'))
                        except (AttributeError, OSError):
                            continue
            except OSError:
                continue


@lru_cache(maxsize=4)
def _windows_dirs(name):
    if os.name != "nt":
        return []
    app = {"ffmpeg": "ffmpeg", "pandoc": "Pandoc", "tesseract": "Tesseract-OCR"}[name]
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    dirs = [(path, "安装记录") for path in _registry(name)]
    for base in [Path(os.getenv("ProgramFiles", "C:/Program Files")), Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")),
                 local, local / "Programs", Path("C:/")]:
        dirs.append((base / app, "常用目录"))
    dirs.extend([(local / "Microsoft/WinGet/Links", "WinGet"),
                 (Path(os.getenv("ChocolateyInstall", "C:/ProgramData/chocolatey")) / "bin", "Chocolatey"),
                 (Path(os.getenv("SCOOP", Path.home() / "scoop")) / "apps" / name / "current", "Scoop")])
    packages = local / "Microsoft/WinGet/Packages"
    for directory in packages.glob("*" + name + "*"):
        dirs.append((directory, "WinGet"))
        dirs.extend((p, "WinGet") for p in directory.glob(name + "*"))
    return [(d, origin) for base, origin in dirs for d in (base, base / "bin")]


def candidates(name):
    key = "ffmpeg" if name == "ffprobe" else name
    manual = preferences().get(name)
    if manual and manual != "off":
        yield Path(manual), "指定路径"
    managed = package_path(key)
    if ownership.directory_status(managed, ownership.lookup(managed, "components"), PACKAGES[key]["sha"])["installed"]:
        yield managed / (name + ".exe"), "Toolbox 安装"
    for directory in config.BIN_DIRS:
        for suffix in ((".exe",) if os.name == "nt" else ("", ".exe")):
            yield directory / (name + suffix), "应用内置" if directory == config.APP_DIR / "bin" else "用户目录"
    found = shutil.which(name)
    if found and (os.name != "nt" or Path(found).suffix.lower() == ".exe"):
        yield Path(found), "系统 PATH"
    for directory in os.get_exec_path():
        if Path(directory).is_absolute():
            yield Path(directory) / (name + ".exe"), "系统 PATH"
    for directory, source in _windows_dirs(key):
        yield directory / (name + ".exe"), source
    for data in ownership.records("components"):
        if (data.get("name") == key and Path(data["path"]) != managed
                and ownership.directory_status(Path(data["path"]), data)["installed"]):
            yield Path(data["path"]) / (name + ".exe"), "Toolbox 旧版"


def options(name):
    seen = set()
    for path, origin in candidates(name):
        try:
            if path.is_absolute() and not str(path).startswith("\\\\") and path not in seen and path.is_file():
                seen.add(path)
                yield dict(path=str(path), source=origin)
        except OSError:
            continue


def reset_discovery():
    _fallback.clear()
    _windows_dirs.cache_clear()


def fallback(name, failed, validate):
    """Pin the first working alternative only when auto-detection is in use."""
    if name in preferences() or not Path(failed).is_absolute():
        return failed, ""
    for candidate in options(name):
        if Path(candidate["path"]) != Path(failed):
            version = validate(candidate["path"])
            if version:
                _fallback[name] = candidate["path"]
                return candidate["path"], version
    return failed, ""


def resolve(name):
    if name not in PROGRAMS:
        return shutil.which(name)
    choice = preferences().get(name)
    if choice == "off":
        return None
    alternate = _fallback.get(name)
    if not choice and alternate and Path(alternate).is_file():
        return alternate
    entry = next(options(name), None)
    return entry["path"] if entry and (not choice or entry["source"] == "指定路径") else None


def select(name, value):
    from . import capabilities
    if name not in (*PROGRAMS, "tessdata", "cuda") or not isinstance(value, str) or (name in ("tessdata", "cuda") and value == "off"):
        raise ToolError("请选择有效的工具和路径。")
    settings = preferences()
    if value and value != "off":
        path = Path(value.strip().strip('"'))
        if not path.is_absolute() or str(path).startswith("\\\\") or ".." in path.parts or "\x00" in str(path):
            raise ToolError("请选择本地文件或目录的绝对路径。")
        if name == "cuda":
            if not any((path / dll).is_file() for dll in ("cublas64_12.dll", "cudnn64_9.dll")):
                raise ToolError("目录中未找到 CUDA 12 的 cuBLAS 或 cuDNN 9 动态库。")
        elif name == "tessdata":
            if not any(path.glob("*.traineddata")):
                raise ToolError("目录中未找到 OCR 语言包。")
        else:
            if path.is_dir():
                path /= name + ".exe"
                if not path.exists():
                    path = path.parent / "bin" / path.name
            if (path.name.lower() != name + ".exe" or not path.is_file() or
                    not capabilities.validated_version(name, str(path), flag(name))):
                if name == "pandoc":
                    raise ToolError("无法验证 Pandoc 的启动和文档转换，请检查路径并选择兼容版本。")
                raise ToolError(f"无法验证 {name}.exe，请检查路径和版本。")
        value = str(path)
    with changing():
        if value:
            settings[name] = value
        else:
            settings.pop(name, None)
        ownership.atomic_json(config.DATA_DIR / "engine-paths.json", settings)
    capabilities.invalidate()


def flag(name):
    return "-version" if name.startswith("ff") else "--version"


def languages():
    choice = preferences().get("tessdata")
    dirs = [Path(choice)] if choice else []
    dirs += [package_path(key) for key in PACKAGES if key.startswith("ocr-") and key != "ocr-helper"
             and ownership.directory_status(package_path(key), ownership.lookup(package_path(key), "components"),
                                            PACKAGES[key]["sha"])["installed"]]
    dirs.extend(Path(v["path"]) for v in ownership.records("components")
                if v.get("name", "").startswith("ocr-") and v.get("name") != "ocr-helper"
                and ownership.directory_status(Path(v["path"]), v)["installed"])
    if os.environ.get("TESSDATA_PREFIX"):
        dirs.append(Path(os.environ["TESSDATA_PREFIX"]))
    if exe := resolve("tesseract"):
        dirs.append(Path(exe).parent / "tessdata")
    dirs.extend(config.TESSDATA_DIRS)
    found = {}
    for folder in dict.fromkeys(dirs):
        for path in folder.glob("*.traineddata"):
            if path.is_file():
                found.setdefault(path.stem, path)
    return found


@contextmanager
def language_args(language):
    with using():
        available = languages()
        paths = [available.get(code) for code in language.split("+")]
        if not all(paths):
            yield []
        elif len({p.parent for p in paths}) == 1:
            yield ["--tessdata-dir", str(paths[0].parent)]
        else:
            with tempfile.TemporaryDirectory() as temp:
                for path in paths:
                    shutil.copyfile(path, Path(temp) / path.name)
                yield ["--tessdata-dir", temp]


def _extract_ocr(part, stage):
    from .subprocess_utils import run
    msi = package_path("ocr-helper") / "7z.msi"
    if not msi.is_file():
        raise ToolError("请先导入 7-Zip 解包工具。")
    data = msi.read_bytes()
    if hashlib.sha256(data).hexdigest() != PACKAGES["ocr-helper"]["sha"]:
        raise ToolError("解包工具损坏，请重新安装。")
    # This pinned MSI embeds a CAB. Neither the MSI nor the NSIS setup is launched.
    index = data.index(b"MSCF")
    size = int.from_bytes(data[index + 8:index + 12], "little")
    tmp = stage.parent
    cab = tmp / "helper.cab"
    cab.write_bytes(data[index:index + size])
    expand = Path(os.environ["SystemRoot"]) / "System32/expand.exe"
    if run([str(expand), str(cab), "-F:*", str(tmp)], timeout=30).returncode:
        raise ToolError("无法解包 7-Zip。")
    for ext in ("exe", "dll"):
        (tmp / ("_7z." + ext)).rename(tmp / ("7z." + ext))
    if run([str(tmp / "7z.exe"), "e", "-y", "-o" + str(stage), str(part),
            "tesseract.exe", "*.dll"], timeout=90).returncode:
        raise ToolError("无法提取 Tesseract。")


def extract(item, stage, check):
    from . import capabilities
    stage.mkdir()
    name = item.name
    if name.startswith("ocr-"):
        target = "7z.msi" if name == "ocr-helper" else name[4:] + ".traineddata"
        shutil.copyfile(item.part, stage / target)
        return
    programs = PROGRAMS[:2] if name == "ffmpeg" else [name]
    if name == "tesseract":
        _extract_ocr(item.part, stage)
    else:
        with ZipFile(item.part) as archive:
            for member in archive.infolist():
                basename = Path(member.filename).name
                if basename in [p + ".exe" for p in programs]:
                    with archive.open(member) as src, (stage / basename).open("xb") as out:
                        while block := src.read(1024 * 1024):
                            check()
                            out.write(block)
    for program in programs:
        check()
        if not capabilities.validated_version(program, str(stage / (program + ".exe")), flag(program)):
            if program == "pandoc":
                raise ToolError("Pandoc 启动或文档转换检查失败，未切换版本。请在组件管理中指定兼容版本。")
            raise ToolError(f"{program} 启动检查失败，未切换版本。")
