"""Check the opt-in Qwen subtitle export against its transcript and optional AMI annotations."""

import argparse
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def render(client, folder, audio, cues, name):
    """Use the application's stored subtitle hand-off and check decoded video frames."""
    from toolbox import config
    from toolbox.helpers import fmt_srt

    fps = 8
    video = folder / "black.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s=640x360:r={fps}",
            "-i",
            str(audio),
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-threads",
            "3",
            "-c:a",
            "aac",
            str(video),
        ],
        check=True,
        timeout=300,
    )
    with (
        video.open("rb") as f,
        client.post(
            "/api/media/burn-subtitles",
            data={"file": (f, video.name), "srt_category": "media", "srt_name": name},
        ) as response,
    ):
        response.request.input_stream.close()
        assert response.status_code == 200, response.json
        output = config.OUTPUT_DIRS["media"] / response.json["data"]["files"][0]["name"]
    probe = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(output),
            "-an",
            "-vf",
            "signalstats,metadata=print:key=lavfi.signalstats.YMAX:file=-",
            "-f",
            "null",
            "-",
        ],
        text=True,
        timeout=300,
    )
    visible = [
        float(line.split("=")[1]) > 64
        for line in probe.splitlines()
        if line.startswith("lavfi.signalstats.YMAX=")
    ]
    hits = set()
    index = 0
    for frame, on in enumerate(visible):
        pos = frame / fps
        while index < len(cues) and pos >= cues[index]["end"]:
            index += 1
        # libass boundaries are rounded to centiseconds.
        if index < len(cues) and cues[index]["start"] + 0.02 < pos < cues[index]["end"] - 0.02:
            assert on, f"Missing text at {fmt_srt(pos)}"
            hits.add(index)
        elif (not index or pos > cues[index - 1]["end"] + 0.02) and (
            index == len(cues) or pos < cues[index]["start"] - 0.02
        ):
            assert not on, f"Unexpected text at {fmt_srt(pos)}"
    assert len(hits) == len(cues), (len(hits), len(cues))
    return {"frames": len(visible), "captioned_frames": sum(visible), "rendered": len(hits)}


def check(args, folder):
    os.environ["TOOLBOX_DATA_DIR"] = str(folder)
    from toolbox import config, create_app, storage
    from toolbox.helpers import fmt_srt
    from toolbox.qwen_timeline import validate, width

    assert config.DATA_DIR == folder.resolve()
    ref = json.loads(args.reference.read_text("utf8"))
    data = json.loads((args.result / "subtitles.json").read_text("utf8"))
    cues = data["segments"]
    if "pcm_hash" in data:
        assert data["pcm_hash"] == ref["pcm_hash"] and data["duration"] == ref["duration"]
    assert (
        data["chunks"] == len(ref["blocks"])
        and 0 < data["shortest_word_ms"] <= data["longest_word_ms"] <= 1600
    )
    original = "\n".join(b["text"] for b in ref["blocks"] if b["text"])
    if "text" in ref:
        assert original == ref["text"]
    validate(cues, original, round(ref["duration"] * 1000))
    if args.silences:
        midpoints = json.loads(args.silences.read_text())
        assert not any(c["start"] < s < c["end"] for s in midpoints for c in cues)
    times = [round(1000 * (c["end"] - c["start"])) for c in cues]
    result = {
        "cues": len(cues),
        "min_ms": min(times),
        "max_ms": max(times),
        "width": max(width(c["text"]) for c in cues),
        "max_cps": round(max(width(c["text"]) * 1000 / ms for c, ms in zip(cues, times)), 3),
    }
    if args.annotations:
        from qwen_timing_check import ami_reference, score, tokens

        refs = ami_reference(args.annotations, args.meeting, ref["duration"])
        result.update(score(cues, refs))
        assert result["edits"] == score([{"text": original, "start": 0}], refs)["edits"]
        assert [s for c in cues for s in tokens(c["text"])] == tokens(original)
        assert (
            result["matched"] / len(cues) >= 0.73
            and result["median_abs"] <= 0.1
            and result["p90_abs"] <= 0.5
        ), result

    client = create_app({"TESTING": True}).test_client()
    raw = (args.result / "subtitles.srt").read_bytes()
    for mode in ("open", "save"):
        with client.post(
            "/api/media/subtitles/edit",
            data={
                "file": (io.BytesIO(raw), "test.srt"),
                "mode": mode,
                "count": str(len(cues)),
                "encoding": "utf-8",
            },
        ) as response:
            assert response.status_code == 200, response.json
            if mode == "open":
                restored = response.json["data"]["cues"]
                assert len(restored) == len(cues)
                for row, cue in zip(restored, cues):
                    assert (
                        row["text"] == cue["text"]
                        and row["start"] == fmt_srt(cue["start"])
                        and row["end"] == fmt_srt(cue["end"])
                    )
            else:
                name = response.json["data"]["files"][0]["name"]
                assert (config.OUTPUT_DIRS["media"] / name).read_bytes() == raw
    if args.burn:
        result.update(render(client, folder, args.burn, cues, name))
    storage._close_work_dirs()
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--annotations", type=Path)
    parser.add_argument("--meeting", default="ES2004c")
    parser.add_argument("--silences", type=Path, help="JSON list of known pause midpoints (seconds)")
    parser.add_argument(
        "--burn", type=Path, help="Use this audio to generate a test video and burn subtitles"
    )
    if not __debug__:
        parser.error("Do not disable assertions")
    with tempfile.TemporaryDirectory(prefix="qwen-caption-check-") as temp:
        try:
            check(parser.parse_args(), Path(temp))
        finally:
            logging.shutdown()
