"""Run with the staged Core runtime. Import add-ons, transcribe locally, then remove."""
import argparse
import json
import os
import sys
import tempfile
import time
import wave
from pathlib import Path


def install(stage, assets, root, wheels=None):
    sys.path.insert(0, str(stage))
    os.environ.update(TOOLBOX_DATA_DIR=str(root), TOOLBOX_WHISPER_DIR="")
    from toolbox import create_app, config, fast_speech as fast, model_manager as manager
    app = create_app({"TESTING": True})
    client = app.test_client()

    def post(path, **values):
        response = client.post(path, json={**values, "confirm": True})
        assert response.status_code < 300, response.json
        return response.json["data"]

    old = config.DEFAULT_WHISPER_DIR / "tiny.pt"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"external fixture")
    assert not fast.ready() and not client.get("/api/models").json["data"]["fast_ready"]
    for key in (fast.RUNTIME, fast.MODEL):
        archive = assets / fast.ASSETS[key]["filename"]
        parts = [archive] + [(wheels or assets) / part["filename"] for part in fast.ASSETS[key].get("wheels", [])]
        info = post("/api/models/install", name=key, source="file", size=sum(p.stat().st_size for p in parts))
        offset = 0
        for part in parts:
            with part.open("rb") as stream:
                while chunk := stream.read(manager.CHUNK):
                    response = client.post(f"/api/models/import/{info['id']}?offset={offset}", data=chunk,
                                           content_type="application/octet-stream")
                    assert response.status_code == 200, response.json
                    offset += len(chunk)
        deadline = time.monotonic() + 120
        while manager._busy() and time.monotonic() < deadline:
            time.sleep(.1)
        assert manager._job["status"] == "done", manager._job
        print("PASS import", key, flush=True)
    assert fast.ready()
    return client, post, old


def test(stage, assets, audio, gpu, root, wheels=None):
    client, post, old = install(stage, assets, root, wheels)
    from toolbox import config, fast_speech as fast, storage

    with wave.open(str(audio)) as wav:
        duration = wav.getnframes() / wav.getframerate()
    def transcribe(path, mode, segmentation):
        if mode == "fallback":
            os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
        with path.open("rb") as file:
            response = client.post("/api/transcribe", data={
                "file": (file, "sample.wav"), "model": fast.MODEL, "language": "en",
                "device": "cpu" if mode == "cpu" else "cuda",
                "segmentation": segmentation,
            })
        assert response.status_code == 200, response.json
        job = response.json["data"]["task_id"]
        deadline = time.monotonic() + 120
        while True:
            response = client.get("/api/transcribe/" + job)
            assert response.status_code == 200, response.json
            row = response.json["data"]
            if row["status"] == "done":
                break
            assert time.monotonic() < deadline
            time.sleep(.2)
        result = row["result"]
        assert result["device"] == ("cuda" if mode == "cuda" else "cpu")
        assert result["fallback"] == (mode == "fallback")
        assert result["segmentation"] == segmentation
        return result

    silence = root / "silence.wav"
    with wave.open(str(silence), "wb") as empty:
        empty.setparams((1, 2, 16000, 0, "NONE", ""))
        empty.writeframes(bytes(320000))
    silent = transcribe(silence, "cpu", "whole")
    assert silent["empty"] and not silent["text"] and not silent["segments"]
    assert len(silent["files"]) == 1 and not list(config.OUTPUT_DIRS["transcriptions"].glob("*.srt"))
    print("PASS digital silence without subtitles", flush=True)

    states = ["cpu", "cuda", "fallback"] if gpu else ["cpu", "fallback"]
    for mode in states:
        result = transcribe(audio, mode, "pauses" if mode == "fallback" else "whole")
        assert result["text"] and result["language"] == "en"
        assert len(result["files"]) == 3
        end = 0
        for segment in result["segments"]:
            assert end <= segment["start"] < segment["end"] <= duration + .01, segment
            end = segment["end"]
        directory = config.OUTPUT_DIRS["transcriptions"]
        subtitle = max(directory.glob("*.srt"), key=lambda f: f.stat().st_mtime_ns)
        assert subtitle.read_text("utf-8").count("-->") == len(result["segments"])
        exported = json.loads(subtitle.with_suffix(".json").read_text("utf-8"))
        assert exported["segments"] == result["segments"] and exported["device"] == result["device"]
        assert exported["segmentation"] == result["segmentation"]
        print("PASS", mode, result["processing_time_seconds"], result["precision"], len(result["segments"]),
              "segments", round(duration, 2), "seconds", flush=True)
    for key in (fast.MODEL, fast.RUNTIME):
        post("/api/models/remove", name=key)
        assert not fast.location(key).exists()
    assert old.read_bytes() == b"external fixture" and subtitle.is_file()
    storage._close_work_dirs()
    print("PASS removal and cache protection")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for argument in ("stage", "assets", "audio"):
        parser.add_argument(argument, type=lambda p: Path(p).resolve())
    parser.add_argument("--wheels", type=Path)
    parser.add_argument("--gpu", action="store_true")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        test(**vars(parser.parse_args()), root=Path(temp))
