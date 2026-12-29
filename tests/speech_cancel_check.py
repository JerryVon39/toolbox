"""Verify cancellation, queue release and model reuse in an isolated test application."""
import argparse
import os
import sys
import tempfile
import time
import wave
from pathlib import Path


def check(stage, sample, root, fast, device):
    sys.path.insert(0, str(stage))
    os.environ.update(TOOLBOX_DATA_DIR=str(root), TOOLBOX_WHISPER_DIR="")
    from toolbox import create_app, config, fast_speech, whisper_service
    client = create_app({"TESTING": True}).test_client()
    model = fast_speech.MODEL if fast else "base"
    if fast:
        assert fast_speech.ready()
    with wave.open(str(sample)) as source, wave.open(str(root / "long.wav"), "wb") as target:
        target.setparams(source.getparams())
        target.writeframes(source.readframes(source.getnframes()) * 12)

    def submit(path):
        with path.open("rb") as audio:
            row = client.post("/api/transcribe", data={
                "file": (audio, path.name), "language": "en", "device": device, "model": model,
            }).json
        assert row["ok"], row
        return "/api/transcribe/" + row["data"]["task_id"]

    def wait(url, state):
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            row = client.get(url).json
            assert row["ok"], row
            task = row["data"]
            if state in (task["status"], task.get("stage")):
                return task
            assert task["status"] not in ("done", "cancelled"), task["status"]
            time.sleep(.05)
        raise TimeoutError(state)

    def cancel(path):
        started = time.monotonic()
        assert client.delete(path).json["data"]["status"] in ("cancelling", "cancelled")
        wait(path, "cancelled")
        return round(time.monotonic() - started, 2)

    before = set(config.OUTPUT_DIRS["transcriptions"].iterdir())
    active = submit(root / "long.wav")
    wait(active, "transcribing")
    queued = submit(sample)
    wait(queued, "queued")
    print("queue cancel", cancel(queued), flush=True)
    time.sleep(3 if fast else 1.2)
    loaded = whisper_service.current_model()
    print("inference cancel", cancel(active), flush=True)
    assert set(config.OUTPUT_DIRS["transcriptions"].iterdir()) == before
    assert not list(config.UPLOAD_DIR.rglob("*.wav"))
    done = wait(submit(sample), "done")["result"]
    assert done["text"] and done["segments"]
    if fast:
        assert done["device"] == device and not done["fallback"]
    else:
        assert loaded == whisper_service.current_model() == model
    print("PASS", model, device, "next job", len(done["segments"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", type=Path)
    parser.add_argument("sample", type=Path)
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--wheels", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        if args.fast:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from fast_check import install
            install(args.stage.resolve(), args.assets.resolve(), root, args.wheels)
        check(args.stage.resolve(), args.sample.resolve(), root, args.fast, args.device)
