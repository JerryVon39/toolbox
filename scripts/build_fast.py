"""Build optional Windows CPython 3.12 faster-whisper add-ons. Never run on app startup."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
from email.parser import BytesHeaderParser
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
REV = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
WHEELS = [
  {
    "filename": "av-16.1.0-cp312-cp312-win_amd64.whl",
    "url": "https://files.pythonhosted.org/packages/c8/b9/275df9607f7fb44317ccb1d4be74827185c0d410f52b6e2cd770fe209118/av-16.1.0-cp312-cp312-win_amd64.whl",
    "size": 31752045,
    "sha256": "f49243b1d27c91cd8c66fdba90a674e344eb8eb917264f36117bf2b6879118fd"
  },
  {
    "filename": "ctranslate2-4.8.1-cp312-cp312-win_amd64.whl",
    "url": "https://files.pythonhosted.org/packages/c0/82/0a5f7f2b03b4e10aacb3146715724e1b96bb993cc7d199be28c9825aa120/ctranslate2-4.8.1-cp312-cp312-win_amd64.whl",
    "size": 19220789,
    "sha256": "49f96e861b57301f0b76a082109bde2cac8204a6b4fedc870883008271e82251"
  }
]
WEIGHTS = {
    "config.json": "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a",
    "model.bin": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
    "tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    "vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
}
NOTICES = {
    "ctranslate2": ("OpenNMT/CTranslate2/v4.8.1/LICENSE", "54aa79d9fe3c09e67a16dcd95b9e88676405a6ec174efda31036983cf7672ecb"),
    "tokenizers": ("huggingface/tokenizers/v0.23.3/LICENSE", "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"),
    "tqdm": ("tqdm/tqdm/v4.70.2/LICENCE", "fcff87c3a47ce8028a8512aa182d4fcf0ad1c90544ee75cf9b343684cac194de"),
    "whisper": ("openai/whisper/main/LICENSE", "b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d"),
}


def verify(path, url, digest):
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(url, timeout=90) as source, path.open("xb") as target:
            shutil.copyfileobj(source, target)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Invalid digest: {path}")


def build(out, runtime, weights, notices):
    out.mkdir(parents=True, exist_ok=False)
    lock = ROOT / "requirements-faster-whisper.txt"
    if runtime is None:
        runtime = out / "dependencies"
        subprocess.run(["uv", "pip", "install", "--target", str(runtime), "--python-version", "3.12",
                        "--python-platform", "windows", "--only-binary", ":all:", "--link-mode", "copy",
                        "-r", str(lock)], check=True)
    packages = set()
    for meta in runtime.glob("*.dist-info/METADATA"):
        headers = BytesHeaderParser().parsebytes(meta.read_bytes())
        name = headers["Name"].lower().replace("_", "-")
        packages.add(name + "==" + headers["Version"])
        if name not in NOTICES and name != "onnxruntime" and not any(
            file.is_file() and file.name.lower().startswith(("license", "copying"))
            for file in meta.parent.rglob("*")
        ):
            raise ValueError(f"Review license: {name}")
    if packages != set(lock.read_text("utf-8").split()) or not (runtime / "onnxruntime/LICENSE").is_file():
        raise ValueError("Check fast runtime dependencies")
    weights = weights or out / "weights"
    notices = notices or out / "licenses"
    for name, sha in WEIGHTS.items():
        verify(weights / name, f"https://huggingface.co/Systran/faster-whisper-base/resolve/{REV}/{name}", sha)
    for name, (url, sha) in NOTICES.items():
        verify(notices / (name + ".txt"), "https://raw.githubusercontent.com/" + url, sha)
    metadata = {}
    version = re.search(r'^VERSION = "([\d.]+)"', (ROOT / "toolbox/config.py").read_text("utf-8"), re.M)[1]
    for key, folder in (("faster-runtime", runtime), ("faster-base", weights)):
        target = out / f"Toolbox-{version}-{key}-x64.zip"
        with ZipFile(target, "x", ZIP_DEFLATED) as archive:
            for path in sorted(folder.rglob("*")):
                name = path.relative_to(folder)
                if not path.is_file() or name.parts[0] == "bin" or "__pycache__" in name.parts:
                    continue
                # End users obtain these two native distributions from PyPI directly.
                if folder == runtime and (name.parts[0] in {"av", "av.libs", "ctranslate2"}
                                          or name.parts[0].startswith(("av-", "ctranslate2-"))):
                    continue
                if folder == weights and name.as_posix() not in WEIGHTS:
                    continue
                if path.is_symlink() or path.suffix.lower() in (".pth", ".pyc", ".exe"):
                    continue
                archive.write(path, name.as_posix())
            for item in NOTICES:
                if (item == "whisper") == (folder == weights):
                    archive.write(notices / (item + ".txt"), "licenses/" + item + ".txt")
            size = sum(member.file_size for member in archive.infolist())
        metadata[key] = dict(filename=target.name, size=target.stat().st_size, unpacked=size,
                             sha256=hashlib.sha256(target.read_bytes()).hexdigest())
    meta = metadata["faster-runtime"]
    meta["wheels"] = WHEELS
    meta["unpacked"] += sum(path.stat().st_size for name in ("av", "av.libs", "ctranslate2")
                            for path in (runtime / name).rglob("*") if path.is_file()) + 1024**2
    (out / "fast-assets.json").write_text(json.dumps(metadata, indent=2), encoding="ascii")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    for name in ("runtime", "weights", "notices"):
        parser.add_argument("--" + name, type=Path)
    build(**vars(parser.parse_args()))
