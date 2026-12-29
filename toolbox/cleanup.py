"""Local-only data cleanup for the desktop launcher, after the backend exits."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from toolbox import config, ownership

GROUPS = ("components", "runtime", "models", "temp", "logs", "settings", "history", "outputs")


def known_files():
    return {
        "settings": [config.DATA_DIR / n for n in ("preferences.json", "engine-paths.json", "model-directory.json")],
        "logs": [config.LOG_DIR / n for n in ("desktop.log", "launcher.log", "toolbox.log")],
        "history": [config.HISTORY_FILE, config.HISTORY_FILE.with_suffix(".json.lock")],
    }


def output_token():
    digest = hashlib.sha256()
    for entry in sorted(ownership.records("outputs"), key=lambda row: row["path"]):
        digest.update(json.dumps(entry, sort_keys=True).encode())
    return digest.hexdigest()


def scan(selected=(), confirm_outputs=False, token=None, original_only=False):
    selected = set(selected)
    if not selected.issubset(GROUPS) or ("outputs" in selected and not confirm_outputs):
        raise ValueError("清理范围无效或尚未单独确认删除输出。")
    groups, errors, freed = [], [], 0
    snapshot = output_token()
    if "outputs" in selected and token != snapshot:
        selected.remove("outputs")
        errors.append("预览后输出清单已改变，已保留成果。请重新选择清理范围。")
    fixed = known_files()
    for key in GROUPS:
        paths = []
        size = 0
        apply = key in selected
        if selected and not apply:
            continue
        for path in fixed.get(key, ()):
            try:
                if not path.exists():
                    continue
                if not ownership.plain(path) or not (identity := ownership.identity(path)):
                    errors.append(f"{path}（链接或共享文件，已跳过）")
                    continue
                paths.append(str(path))
                size += identity[2]
                if apply and identity == ownership.identity(path):
                    path.unlink()
                    freed += identity[2]
            except OSError as exc:
                errors.append(str(exc))
        if key not in fixed:
            for data in ownership.records(key):
                if original_only and key == "runtime" and data.get("name") != "whisper-runtime":
                    continue
                try:
                    if apply:
                        amount, skipped = ownership.erase(data)
                        freed += amount
                    else:
                        available, skipped = ownership.inspect(data)
                        if not skipped and (available or (data["directory"] and Path(data["path"]).is_dir())):
                            paths.append(data["path"])
                            size += sum(identity[2] for _, identity in available)
                    errors.extend(skipped)
                except OSError as exc:
                    errors.append(str(exc))
            if apply:
                remove_empty(config.DATA_DIR / ".toolbox-owned" / key)
        groups.append(dict(key=key, paths=paths, size=size))
    if selected:
        folders = {
            "components": [config.COMPONENTS_DIR / "managed", config.COMPONENTS_DIR],
            "runtime": [config.COMPONENTS_DIR],
            "models": [config.MODELS_DIR / "whisper", config.MODELS_DIR / "faster-whisper", config.MODELS_DIR / "qwen", config.MODELS_DIR],
            "logs": [config.LOG_DIR],
            "outputs": [*config.OUTPUT_DIRS.values(), config.OUTPUT_DIR],
        }
        for key in GROUPS:
            if key in selected:
                for folder in folders.get(key, ()):
                    if config.DATA_DIR in folder.parents:
                        remove_empty(folder)
        remove_empty(config.DATA_DIR / ".toolbox-owned")
    return dict(groups=groups, errors=errors, freed=freed, token=snapshot)


def remove_empty(path):
    if ownership.plain(path):
        try:
            path.rmdir()
        except OSError:
            pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--remove", nargs="+", choices=GROUPS, default=[])
    parser.add_argument("--confirm-outputs", action="store_true")
    parser.add_argument("--snapshot")
    parser.add_argument("--original-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(scan(args.remove, args.confirm_outputs, args.snapshot, args.original_only), ensure_ascii=True))
