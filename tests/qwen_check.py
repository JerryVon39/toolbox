"""Opt-in local Qwen acceptance: use isolated data and the Python 3.12 Core interpreter."""

import argparse
import json
import os
import sys
import time
from pathlib import Path


def install(client, name, source):
    from toolbox import model_manager as mm
    from toolbox import qwen_components as assets

    if assets.installed_bytes(name):
        print("Already installed", name, flush=True)
        return
    item = mm._asset(name)
    response = client.post(
        "/api/models/install", json={"name": name, "confirm": True, "source": "file", "size": item.size}
    )
    assert response.status_code == 202, response.json
    job = response.json["data"]["id"]
    offset = 0
    started = time.monotonic()
    for part in item.pieces:
        path = source / part["filename"]
        assert path.stat().st_size == part["size"], path
        with path.open("rb") as src:
            while chunk := src.read(mm.CHUNK):
                result = client.post(
                    f"/api/models/import/{job}?offset={offset}",
                    data=chunk,
                    content_type="application/octet-stream",
                )
                assert result.status_code == 200, result.json
                offset += len(chunk)
    assert offset == item.size
    while mm._busy() and time.monotonic() - started < 900:
        time.sleep(0.25)
    assert mm._job["status"] == "done", mm._job
    assert assets.installed_bytes(name) > 0
    print("PASS import", name, offset, round(time.monotonic() - started, 1), flush=True)


def transcribe(client, sample, mode, device="cpu", **kwargs):
    with sample.open("rb") as f:
        job = client.post(
            "/api/transcribe",
            data=dict(
                file=(f, sample.name),
                model="qwen-asr",
                device=device,
                language="en",
                qwen_output=mode,
                **kwargs,
            ),
        )
    assert job.status_code == 200, job.json
    task = job.json["data"]["task_id"]
    started = time.monotonic()
    stages = []
    while time.monotonic() - started < 600:
        response = client.get("/api/transcribe/" + task)
        assert response.status_code == 200, response.json
        data = response.json["data"]
        if data["status"] == "done":
            result = data["result"]
            print(
                "PASS",
                mode,
                device,
                result["device"],
                len(result["segments"]),
                result.get("warnings"),
                stages,
                round(time.monotonic() - started, 1),
                flush=True,
            )
            return result
        if not stages or data["stage"] != stages[-1]:
            stages.append(data["stage"])
            print("stage", data["stage"], flush=True)
        time.sleep(0.25)
    raise TimeoutError(task)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("stage", "data", "wheels", "model", "align", "sample"):
        parser.add_argument(k, type=lambda p: Path(p).resolve())
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--install-only", action="store_true")
    args = parser.parse_args()
    assert args.data.name.startswith("toolbox-qa-") and not args.data.is_symlink()
    os.environ.update(TOOLBOX_DATA_DIR=str(args.data), TOOLBOX_WHISPER_DIR="")
    sys.path.insert(0, str(args.stage))
    from toolbox import config, create_app, storage
    from toolbox.subtitles import editable_srt

    assert config.DATA_DIR == args.data
    client = create_app({"TESTING": True}).test_client()
    for key, folder in (
        ("qwen-runtime", args.wheels),
        ("qwen-asr", args.model),
        ("qwen-align", args.align),
    ):
        install(client, key, folder)
    if args.gpu:
        install(client, "qwen-cuda", args.wheels.parent)
    if not args.install_only:
        for mode in ("text", "subtitles"):
            res = transcribe(client, args.sample, mode, "cuda" if args.gpu else "cpu")
            assert res["text"] and res["engine"] == "Qwen3-ASR"
            paths = {
                Path(file["name"]).suffix: config.OUTPUT_DIRS["transcriptions"] / file["name"]
                for file in res["files"]
            }
            assert paths[".txt"].read_text("utf8") == res["text"]
            assert json.loads(paths[".json"].read_text("utf8"))["segments"] == res["segments"]
            if mode == "subtitles":
                assert res["segments"] and len(editable_srt(paths[".srt"].read_bytes(), "utf-8")) == len(
                    res["segments"]
                )
            else:
                assert not res["segments"] and ".srt" not in paths
            if args.gpu:
                assert res["device"] == "cuda" and not res["fallback"]
    storage._close_work_dirs()
