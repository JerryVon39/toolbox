"""Generated media shared by the API and browser preflight tests."""
import json

from _harness import background_run


def run(program, *args):
    result = background_run([program, "-v", "error", *map(str, args)], capture_output=True, timeout=45)
    if result.returncode:
        raise AssertionError(result.stderr.decode("utf8", "replace"))
    return result.stdout


def inspect(path):
    return json.loads(run("ffprobe", "-show_streams", "-show_format", "-of", "json", path))


def multitrack(root):
    english = root / "early.srt"
    english.write_text(
        "1\n00:00:00,500 --> 00:00:03,750\nFirst cue\n\n"
        "2\n00:00:04,000 --> 00:00:05,400\nSecond cue\n", encoding="utf8")
    japanese = root / "late.srt"
    japanese.write_text("1\n00:00:04,800 --> 00:00:05,900\n日本語\n", encoding="utf8")
    attachment = root / "proof.ttf"
    attachment.write_bytes(b"opaque attachment for a lossless copying check")
    target = root / "双音轨.mkv"
    run("ffmpeg",
        "-f", "lavfi", "-i", "color=size=320x180:rate=25:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=6",
        "-itsoffset", "2", "-f", "lavfi", "-i", "sine=frequency=700:sample_rate=16000:duration=4",
        "-i", english, "-i", japanese,
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-map", "4:s",
        "-c:v", "libx264", "-g", "50", "-bf", "0", "-sc_threshold", "0", "-c:a", "pcm_s16le", "-c:s", "srt",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn", "-metadata:s:a:1", "title=Original",
        "-disposition:a:0", "0", "-disposition:a:1", "default",
        "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=jpn",
        "-disposition:s:0", "default", "-disposition:s:1", "forced",
        "-attach", attachment, "-metadata:s:t:0", "filename=proof.ttf",
        "-metadata:s:t:0", "mimetype=application/x-truetype-font", target)
    return target
