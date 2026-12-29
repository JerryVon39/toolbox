"""Build local GitHub release candidates. Never publish or modify an existing release."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from email.parser import BytesHeaderParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
VERSION = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"', (ROOT / "toolbox/config.py").read_text("utf-8"), re.M)[1]
STAGE = f"Toolbox-Portable-{VERSION}-x64"
# Review new dependencies before including them in public downloads.
CORE = set("""blinker cffi charset-normalizer click colorama cryptography flask itsdangerous
jinja2 markdown markupsafe packaging pdfminer.six pdfplumber pillow pycparser pypdf
pypdfium2 qrcode six waitress werkzeug""".split())
SPEECH = set("""certifi filelock fsspec idna llvmlite more-itertools mpmath networkx numba
numpy openai-whisper regex requests sympy tiktoken torch tqdm typing_extensions urllib3""".split())


def powershell(script: str, *args: str) -> None:
    shell = shutil.which("pwsh.exe") or "powershell.exe"
    subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(SCRIPTS / script), *args], cwd=ROOT, check=True)


def skip_files(directory, names):
    path = Path(directory)
    ignored = {"__pycache__", "run.bat"}
    if path.name == "runtime":
        ignored.add("Scripts")
    if path.name == "site-packages":
        for name in names:
            if name.split("-", 1)[0].lower() in {"pystray", "pytesseract", "openpyxl", "et_xmlfile"}:
                ignored.add(name)
    return ignored | {n for n in names if n.endswith((".pyc", ".pyo"))}


def manifest(stage: Path, voice: bool) -> None:
    packages = {}
    for meta in (stage / "runtime/Lib/site-packages").glob("*.dist-info/METADATA"):
        headers = BytesHeaderParser().parsebytes(meta.read_bytes())
        name = headers["Name"].lower()
        if name in packages or not any(
            p.is_file() and ("licenses" in p.parts or p.name.lower().startswith(("license", "copying")))
            for p in meta.parent.rglob("*")
        ):
            raise ValueError(f"Check duplicate distribution or missing license: {name}")
        packages[name] = headers["Version"]
    expected = CORE | SPEECH if voice else CORE
    if packages.keys() != expected:
        raise ValueError(f"Review changes in packaged dependencies: {sorted(expected ^ packages.keys())}")
    if voice != (stage / "models/whisper/base.pt").is_file():
        raise ValueError("Expected the base model in the Whisper edition only")
    for filename in ("LICENSE", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md", "installer/ChineseSimplified.LICENSE.txt"):
        shutil.copy2(ROOT / filename, stage)
    for required in ("Toolbox.exe", "runtime/LICENSE.txt", "runtime/pythonw.exe", "toolbox/speech_segments.py",
                     "prerequisites/WebView2-LICENSE.txt", "prerequisites/WebView2-NOTICE.txt",
                     "prerequisites/MicrosoftEdgeWebview2Setup.exe"):
        if not (stage / required).is_file():
            raise FileNotFoundError(required)
    python = str(stage / "runtime/python.exe")
    version = subprocess.check_output([python, "-I", "-B", "--version"], text=True).strip()
    sdk = re.search(r'\$sdkVersion = "([\d.]+)"', (SCRIPTS / "build-desktop.ps1").read_text("utf-8"))[1]
    lines = [f"Toolbox {VERSION} {'Whisper' if voice else 'Core'} (Windows x64)",
             "https://github.com/JerryVon39/toolbox", version + " (runtime/LICENSE.txt)",
             f"WebView2 SDK {sdk} (prerequisites/WebView2-LICENSE.txt, WebView2-NOTICE.txt)",
             "", "Python distributions (runtime/Lib/site-packages/*.dist-info/)"]
    lines.extend(f"{name}=={packages[name]}" for name in sorted(packages))
    (stage / "COMPONENTS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def runtime_pack(core: Path, voice: Path, assets: Path) -> None:
    """Only package the optional Python packages, never a model or a second interpreter."""
    libs = Path("runtime/Lib/site-packages")
    filename = f"Toolbox-{VERSION}-Whisper-runtime-x64.zip"
    target = assets / filename
    unpacked = 0
    if not all((folder / "runtime/python312.dll").is_file() for folder in (core, voice)):
        raise ValueError("Incompatible Core and Whisper runtimes")
    with ZipFile(target, "x", ZIP_DEFLATED) as archive:
        for path in sorted((voice / libs).rglob("*")):
            relative = path.relative_to(voice / libs)
            if path.is_file() and not (core / libs / relative.parts[0]).exists():
                archive.write(path, relative.as_posix())
                unpacked += path.stat().st_size
        required = {"whisper/__init__.py", "torch/__init__.py", "numpy/__init__.py"}
        if not required.issubset(archive.namelist()):
            raise ValueError("Incomplete speech extension")
    digest = hashlib.sha256()
    with target.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    metadata = dict(sha256=digest.hexdigest(), size=target.stat().st_size, unpacked=unpacked)
    (core / "toolbox/speech-runtime.json").write_text(json.dumps(metadata), encoding="ascii")


def fast_packages(directory, assets):
    spec = json.loads((directory / "fast-assets.json").read_text("ascii"))
    if set(spec) != {"faster-runtime", "faster-base"}:
        raise ValueError("Incomplete accelerated speech package")
    from build_fast import WHEELS
    if spec["faster-runtime"].get("wheels") != WHEELS:
        raise ValueError("Rebuild the optional runtime with the pinned PyPI dependencies")
    for key, meta in spec.items():
        filename = f"Toolbox-{VERSION}-{key}-x64.zip"
        path = directory / filename
        if (filename != meta["filename"] or path.stat().st_size != meta["size"]
                or hashlib.sha256(path.read_bytes()).hexdigest() != meta["sha256"]):
            raise ValueError(f"Mismatched accelerated speech file: {filename}")
        if key == "faster-runtime":
            with ZipFile(path) as archive:
                if any(n.lower().startswith(("av/", "av.libs/", "ctranslate2/"))
                       or n.lower().endswith(".whl") for n in archive.namelist()):
                    raise ValueError("Do not redistribute the PyAV or CTranslate2 wheels")
        shutil.copy2(path, assets / filename)


def build(work: Path, assets: Path, edition: str, runtime: Path | None, fast_dir=None) -> None:
    voice = edition == "Whisper"
    raw = work / edition / "build"
    args = ["-OutDir", str(raw), "-SkipEngines", "-SkipZip"]
    if runtime:
        args.extend(["-RuntimePython", str(runtime.resolve()), "-SkipDeps"])
    if voice:
        args.extend(["-IncludeWhisper", "-WhisperModels", "base"])
    powershell("build-portable.ps1", *args)
    stage = work / edition / STAGE
    shutil.copytree(raw / STAGE, stage, ignore=skip_files)
    if (stage / "bin").exists():
        raise ValueError("Public builds must not bundle external engines")
    manifest(stage, voice)
    if fast_dir:
        if not (stage / "runtime/python312.dll").is_file():
            raise ValueError("Accelerated backend requires Windows CPython 3.12")
        shutil.copy2(fast_dir / "fast-assets.json", stage / "toolbox/fast-assets.json")
    if not voice and (work / "Whisper" / STAGE).is_dir():
        runtime_pack(stage, work / "Whisper" / STAGE, assets)
    with ZipFile(assets / f"Toolbox-{VERSION}-{edition}-portable-x64.zip", "x", ZIP_DEFLATED) as archive:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                if path.name.lower() in {"preferences.json", ".history.json", "runtime.json", ".env",
                                         "direct_url.json", "ffmpeg.exe", "ffprobe.exe", "pandoc.exe",
                                         "tesseract.exe"} or path.suffix.lower() in {".log", ".key", ".pfx"}:
                    raise ValueError(f"Unexpected release file: {path}")
                archive.write(path, path.relative_to(stage).as_posix())
    if not voice:
        powershell("build-installer.ps1", "-OutDir", str(stage.parent))
        shutil.copy2(stage.parent / f"Toolbox-Setup-{VERSION}-x64.exe",
                     assets / f"Toolbox-Setup-{VERSION}-Core-x64.exe")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast-dir", type=Path, help="Verified output of scripts/build_fast.py")
    parser.add_argument("--edition", choices=("Core", "Whisper", "Both"), default="Both")
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / f"public-{VERSION}")
    for edition in ("core", "whisper"):
        parser.add_argument(f"--{edition}-runtime", type=Path, help="Trusted standalone runtime with dependencies")
    args = parser.parse_args()
    work = args.out.resolve()
    from build_space import preflight
    editions = ("Whisper", "Core") if args.edition == "Both" else (args.edition,)
    preflight(work, [(getattr(args, name.lower() + "_runtime"), 150 if name == "Whisper" else 0)
                     for name in editions], public=True)
    work.mkdir(parents=True, exist_ok=False)
    assets = work / "pending"
    assets.mkdir()
    if args.fast_dir:
        fast_packages(args.fast_dir, assets)
    for edition in editions:
        build(work, assets, edition, getattr(args, edition.lower() + "_runtime"), args.fast_dir)
    lines = []
    for path in sorted(assets.iterdir()):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {path.name}")
    (assets / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    print(assets.rename(work / "assets"))


if __name__ == "__main__":
    main()
