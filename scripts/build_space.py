"""Read-only build inventory and volume-aware preflight. Standard library only."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MIB = 1024**2


def linked(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def usage(path, seen):
    """Never follow a child link or charge hard-linked bytes twice."""
    info = path.lstat()
    if linked(info):
        return 0, 1
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink > 1:
            identity = (info.st_dev, info.st_ino)
            if identity in seen:
                return 0, 0
            seen.add(identity)
        return info.st_size, 0
    total = ignored = 0
    if stat.S_ISDIR(info.st_mode):
        with os.scandir(path) as entries:
            for entry in entries:
                entry_info = entry.stat(follow_symlinks=False)
                if linked(entry_info):
                    ignored += 1
                elif entry.is_file(follow_symlinks=False) and entry_info.st_nlink == 1:
                    total += entry_info.st_size
                else:
                    size, skipped = usage(Path(entry.path), seen)
                    total += size
                    ignored += skipped
    return total, ignored


def inventory(roots):
    seen, visited = set(), set()
    for folder in roots:
        root = Path(folder).resolve(strict=True)
        if root in visited:
            continue
        visited.add(root)
        for child in sorted(root.iterdir()):
            groups = [(child, "保留 · 其他")]
            if not linked(child.lstat()) and child.is_dir():
                if child.name == ".cache":
                    groups = [(child, "共享缓存")]
                elif child.name.startswith(("release-", "public-")):
                    groups = []
                    for part in sorted(child.iterdir()):
                        if part.name in ("Core", "Whisper") and not linked(part.lstat()) and part.is_dir():
                            for item in sorted(part.iterdir()):
                                purpose = "构建中间目录" if item.name == "build" else (
                                    "验收用便携目录" if item.name.startswith("Toolbox-Portable-") else "安装器及其他")
                                groups.append((item, purpose))
                        else:
                            groups.append((part, "发行附件" if part.name == "assets" else "保留 · 其他"))
                elif child.name.startswith(("dev-", "qa-", "windows-desktop-", "Toolbox-Portable-")):
                    groups = [(child, "开发或验收目录")]
            for path, purpose in groups:
                version = re.search(r"\d+\.\d+\.\d+", child.name)
                size, ignored = usage(path, seen)
                yield dict(version=version[0] if version else "-", path=str(path), purpose=purpose,
                           bytes=size, skipped_links=ignored)


def volume(path):
    ancestor = path
    while not ancestor.exists():
        if ancestor == ancestor.parent:
            raise OSError(f"找不到目标磁盘 {path}")
        ancestor = ancestor.parent
    return ancestor.stat().st_dev, shutil.disk_usage(ancestor).free


def check_space(requests, lookup=volume):
    groups = {}
    for label, path, needed in requests:
        if needed <= 0:
            continue
        resolved = Path(path).resolve()
        identity, free = lookup(resolved)
        group = groups.setdefault(identity, {"paths": [], "required": 0, "free": free})
        group["paths"].append(f"{label} {resolved}")
        group["required"] += needed
        group["free"] = min(free, group["free"])
    errors = []
    for group in groups.values():
        line = " / ".join(group["paths"]) + (
            f" · 预计需 {(group['required']+MIB-1)//MIB} MiB，剩余 {group['free']//MIB} MiB")
        print(line)
        if group["free"] < group["required"]:
            errors.append(line)
    if errors:
        raise OSError("构建空间不足，请更换目录或释放空间。\n" + "\n".join(errors))
    return list(groups.values())


def preflight(out, editions, *, public=False, engines=False, archive=True, offline=None):
    # Allow space for staging, optional model copies, archive and installer.
    output = 0
    for runtime, weights in editions:
        size = usage(Path(runtime).resolve(strict=True), set())[0] if runtime else (
            2304 if weights else 640) * MIB
        size += (96 + (640 if engines else 0) + weights) * MIB
        if offline:
            size += Path(offline).stat().st_size
        output += size * (4 if public else 2 if archive else 1)
    uncached = any(not runtime for runtime, _ in editions)
    temp = Path(tempfile.gettempdir())
    return check_space([
        ("构建输出", out, output),
        ("临时目录", temp, (1024 if uncached else 256) * MIB),
        ("构建缓存", ROOT / "dist/.cache", (256 if uncached else 32) * MIB),
    ])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", nargs="+", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--offline", type=Path)
    parser.add_argument("--engines", action="store_true")
    parser.add_argument("--no-zip", action="store_true")
    parser.add_argument("--models", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.out:
        sizes = {"tiny": 80, "base": 150, "small": 500, "medium": 1600, "turbo": 1700}
        mb = sum(sizes.get(x.strip(), 3200) for x in args.models.split(",") if x.strip())
        preflight(args.out, [(args.runtime, mb)], engines=args.engines, archive=not args.no_zip,
                  offline=args.offline)
    else:
        rows = list(inventory(args.inventory or [ROOT / "dist"]))
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for row in rows:
                print(row["version"], row["purpose"], f"{row['bytes']/MIB:,.1f} MiB",
                      row["path"], "跳过链接", row["skipped_links"])
            print("只读盘点，共 %.2f GiB" % (sum(r["bytes"] for r in rows) / 1024**3))
