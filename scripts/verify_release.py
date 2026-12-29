"""Read-only verification of a complete local public release against this checkout."""
import argparse
from email.parser import BytesHeaderParser
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            h.update(block)
    return h.hexdigest()


def verify_portable(archive, stage, root, version, edition):
    """Verify the actual bytes, including runtime and notices, against staging."""
    names = set(archive.namelist())
    for info in archive.infolist():
        path = stage / info.filename
        with archive.open(info) as packed, path.open("rb") as local:
            require(path.stat().st_size == info.file_size, f"Wrong size: {info.filename}")
            for chunk in iter(lambda: packed.read(1024**2), b""):
                require(local.read(len(chunk)) == chunk, f"Staging mismatch: {info.filename}")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "installer/ChineseSimplified.LICENSE.txt"):
        require(archive.read(Path(name).name) == (root / name).read_bytes(), f"Notice differs: {name}")
    for name in ("runtime/LICENSE.txt", "prerequisites/WebView2-LICENSE.txt",
                 "prerequisites/WebView2-NOTICE.txt", "prerequisites/MicrosoftEdgeWebview2Setup.exe"):
        require(archive.getinfo(name).file_size > 0, f"Empty prerequisite: {name}")
    icon = archive.read("Toolbox.ico")
    count = int.from_bytes(icon[4:6], "little")
    require(icon[:4] == bytes((0, 0, 1, 0)) and count > 0 and len(icon) >= 6 + 16 * count,
            "Malformed icon directory")
    for i in range(count):
        entry = icon[6+i*16:22+i*16]
        length, start = int.from_bytes(entry[8:12], "little"), int.from_bytes(entry[12:], "little")
        require(length and start >= 6+16*count and start+length <= len(icon), "Invalid icon image")
    manifest = archive.read("COMPONENTS.txt").decode("utf8").splitlines()
    require(manifest[0] == f"Toolbox {version} {edition} (Windows x64)", "Incorrect edition")
    packages, vendored = [], []
    for name in names:
        if not name.startswith("runtime/Lib/site-packages/") or not name.endswith(".dist-info/METADATA"):
            continue
        folder = name.rsplit("/", 1)[0] + "/"
        headers = BytesHeaderParser().parsebytes(archive.read(name))
        inventory = packages if name.count("/") == 4 else vendored
        inventory.append(headers["Name"].lower() + "==" + headers["Version"])
        require(any(p.startswith(folder) and p[len(folder):].lower().startswith(("license", "copying"))
                    and archive.getinfo(p).file_size for p in names), f"Missing license in {folder}")
    require(packages and len({line.split("==")[0] for line in packages}) == len(packages)
            and sorted(packages, key=lambda line: line.split("==")[0]) == manifest[6:], "Package inventory mismatch")
    print(edition, len(packages), "distributions,", len(vendored), "vendored,", count, "icon sizes,",
          sum(info.file_size for info in archive.infolist()), "bytes unpacked")


def verify(work, root=ROOT):
    version = re.search(r'^VERSION = "([\d.]+)"', (root / "toolbox/config.py").read_text("utf8"), re.M)[1]
    prefix = f"Toolbox-{version}-"
    setup = f"Toolbox-Setup-{version}-Core-x64.exe"
    expected = {setup} | {prefix + label + "-x64.zip" for label in (
        "Whisper-portable", "Core-portable", "Whisper-runtime", "faster-runtime", "faster-base")}
    assets = work / "assets"
    names = {p.name for p in assets.iterdir()}
    require(names == expected | {"SHA256SUMS.txt"}, "Missing or unexpected release files")
    sums = {}
    for row in (assets / "SHA256SUMS.txt").read_text("ascii").splitlines():
        checksum, filename = row.split("  ", 1)
        require(filename in expected and filename not in sums, "Invalid or duplicate manifest path")
        sums[filename] = checksum
    require(set(sums) == expected, "Incomplete manifest")
    sources = {p.relative_to(root).as_posix() for name in ("static", "templates", "toolbox")
               for p in (root / name).rglob("*") if p.is_file() and "__pycache__" not in p.parts
               and p.suffix != ".pyc"}
    sources.update({"launcher.py", "app.py", "CHANGELOG.md"})
    for filename in sorted(sums):
        path = assets / filename
        require(digest(path) == sums[filename], f"Digest mismatch: {filename}")
        if filename == setup:
            require(digest(work / f"Core/Toolbox-Setup-{version}-x64.exe") == sums[filename],
                    "Installer differs from staged output")
        else:
            with ZipFile(path) as archive:
                members = set(archive.namelist())
                require(len({n.casefold() for n in members}) == len(archive.namelist())
                        and ("-portable-" in filename or archive.testzip() is None),
                        f"Invalid or duplicate ZIP entry: {filename}")
                require(not any(n.endswith((".pyc", ".part", ".pyo")) or "__pycache__" in n for n in members),
                        f"Temporary file in {filename}")
                if "-portable-" in filename:
                    edition = filename.split("-")[2]
                    stage = work / edition / f"Toolbox-Portable-{version}-x64"
                    require(members == {p.relative_to(stage).as_posix() for p in stage.rglob("*") if p.is_file()},
                            f"ZIP file list differs from {stage}")
                    verify_portable(archive, stage, root, version, edition)
                    require(("models/whisper/base.pt" in members) == (edition == "Whisper"),
                            "Unexpected bundled model")
                    for name in sources:
                        require(name in members and archive.read(name) == (root/name).read_bytes()
                                == (stage/name).read_bytes(), f"Source mismatch: {name}")
                    fast = json.loads(archive.read("toolbox/fast-assets.json"))
                    for key in ("faster-runtime", "faster-base"):
                        meta = fast[key]
                        require(meta["filename"] == prefix + key + "-x64.zip" and
                                sums[meta["filename"]] == meta["sha256"] and
                                (assets / meta["filename"]).stat().st_size == meta["size"],
                                f"Incorrect fast asset {key}")
                    if edition == "Core":
                        speech = json.loads(archive.read("toolbox/speech-runtime.json"))
                        runtime = prefix + "Whisper-runtime-x64.zip"
                        require(speech["sha256"] == sums[runtime] and speech["size"] == (assets/runtime).stat().st_size,
                                "Speech runtime mismatch")
        print("PASS", filename, path.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="Full release directory containing assets, Core and Whisper")
    verify(parser.parse_args().work)
