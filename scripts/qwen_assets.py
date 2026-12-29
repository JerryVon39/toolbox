"""Explicit, isolated trial weight management. Never imported by the workbench."""
import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

SPEC = json.loads((Path(__file__).resolve().parents[1] / "toolbox/qwen-assets.json").read_text("ascii"))
RECEIPT = ".qwen-trial.json"


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024**2), b""):
            h.update(chunk)
    return h.hexdigest()


def target(root, role):
    return root / "components" / ("qwen-" + role + "-" + SPEC[role]["revision"][:12])


def _physical_directory(folder):
    # resolve() also expands Windows 8.3 names such as RUNNER~1. Inspect each
    # directory itself so a different spelling is allowed but links are not.
    if ".." in folder.parts:
        return False
    for part in (*reversed(folder.parents), folder):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return True  # A new installation may create the remaining directories.
        except OSError:
            return False
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return False
    return True


def validate(folder, role):
    """Only a complete pinned set is usable. No extra Python files or alternate weights."""
    # The isolated inference interpreter has no application dependencies.
    folder = folder.absolute()
    required = SPEC[role]["files"]
    if (not _physical_directory(folder) or not folder.is_dir()
            or {p.name for p in folder.iterdir()} - {RECEIPT} != set(required)):
        raise ValueError(f"Unexpected or missing files in {folder}")
    for name, spec in required.items():
        f = folder / name
        info = f.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or info.st_size != spec["size"] or digest(f) != spec["sha256"]):
            raise ValueError(f"Invalid or changed file: {name}")


def remove(root, role):
    from toolbox import ownership

    folder = target(root, role)
    if not ownership.plain(folder):
        raise ValueError("Linked installation retained")
    validate(folder, role)
    path = folder / RECEIPT
    if not ownership.plain(path) or not ownership.identity(path):
        raise ValueError("Missing installation record")
    record = json.loads(path.read_text("ascii"))
    if record.get("folder") != str(folder) or record.get("revision") != SPEC[role]["revision"]:
        raise ValueError("Wrong installation record")
    for name in SPEC[role]["files"]:
        if ownership.identity(folder/name) != record["files"][name]:
            raise ValueError(f"Changed file retained: {name}")
    for name in SPEC[role]["files"]:
        if not ownership.plain(folder/name) or ownership.identity(folder/name) != record["files"][name]:
            raise ValueError(f"Changed file retained: {name}")
        (folder/name).unlink()
    path.unlink()
    folder.rmdir()


def install(root, role, source=None):
    from toolbox import model_manager as manager
    from toolbox import ownership

    spec = SPEC[role]
    folder = target(root, role)
    folder.parent.mkdir(exist_ok=True, parents=True)
    if not ownership.plain(folder.parent) or os.path.lexists(folder):
        raise ValueError("Destination exists or is a link")
    base = f"https://huggingface.co/{spec['source']}/resolve/{spec['revision']}/"
    pieces = tuple(dict(filename=name, url=base+name, **meta) for name, meta in spec["files"].items())
    total = sum(piece["size"] for piece in pieces)
    item = manager.Asset(folder.name, folder, "", base, total, total, pieces)
    needed = total
    if source is None:
        manager._check_part(item, creating=True)
        needed += max(0, total - manager._size(item.part))
    if shutil.disk_usage(folder.parent).free < needed:
        raise OSError(f"Need {needed} free bytes")
    if source is None:
        manager._download(item)
        if not manager._verify_partial(item):
            raise ValueError("Invalid download. Check the quarantined partial before retrying.")
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        stage = Path(tmp) / "new"
        stage.mkdir()
        if source is not None:
            for piece in pieces:
                filename = piece["filename"]
                f = source / filename
                if not ownership.plain(f) or not f.is_file() or f.stat().st_size != piece["size"]:
                    raise ValueError(f"Invalid source file {filename}")
                shutil.copyfile(f, stage / filename)
        else:
            with item.part.open("rb") as stream:
                for piece in pieces:
                    left = piece["size"]
                    with (stage / piece["filename"]).open("xb") as out:
                        while left:
                            chunk = stream.read(min(left, manager.CHUNK))
                            if not chunk:
                                raise ValueError("Short read")
                            out.write(chunk)
                            left -= len(chunk)
        validate(stage, role)
        inventory = {name: ownership.identity(stage / name) for name in spec["files"]}
        (stage/RECEIPT).write_text(json.dumps({"folder": str(folder), "revision": spec["revision"],
                                                  "files": inventory}), encoding="ascii")
        if os.path.lexists(folder):
            raise FileExistsError(folder)
        stage.rename(folder)
    if source is None:
        ownership.remove(item.part, "temp")
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install","verify","remove"])
    parser.add_argument("role", choices=SPEC)
    parser.add_argument("--root", type=Path, required=True, help="Dedicated trial data folder")
    parser.add_argument("--source", type=Path, help="Offline source, copied and verified")
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args()
    root = args.root.absolute()
    if args.source and args.action != "install":
        parser.error("--source is for offline installation only")
    if not _physical_directory(root) or root == Path(root.anchor):
        parser.error("Choose a physical folder, not a link or volume root")
    root = root.resolve()  # Keep the receipt stable across short and long path spellings.
    spec = SPEC[args.role]
    print(args.action, target(root,args.role))
    print(spec["source"], spec["revision"], spec["license"], sum(v["size"] for v in spec["files"].values()), "bytes")
    if args.action != "verify" and not args.confirm:
        if args.action == "install":
            print("Source:", args.source or "Hugging Face")
        print("Preview only. Add --confirm to proceed.")
        return
    os.environ["TOOLBOX_DATA_DIR"] = str(root)
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    if args.action == "install":
        install(root, args.role, args.source)
    elif args.action == "remove":
        remove(root,args.role)
    else:
        validate(target(root,args.role),args.role)
    print("OK")


if __name__ == "__main__":
    main()
