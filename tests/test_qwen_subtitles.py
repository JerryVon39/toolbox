"""Regression checks for the offline subtitle trial. Core needs neither Torch nor Qwen."""

import importlib.util
import itertools
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import qwen_trial
from toolbox import qwen_timeline as tl


def unit(start, end, text):
    return {"start": start, "end": end, "text": text}


class SubtitleLayout(unittest.TestCase):
    def test_preserve_punctuation_and_non_latin_text(self):
        text = "「你好，World!」 Don't split 42。"
        pieces = tl.fragments(text, ["你", "好", "World", "Don't", "split", "42"])
        self.assertEqual("".join(pieces), text)
        with self.assertRaises(ValueError):
            tl.fragments(text, ["你好", "World", "split", "42"])

    def test_no_flash_after_pause_or_at_clip_end(self):
        units = [unit(0, 80, "Yes."), unit(2600, 2680, " 好。"), unit(4800, 4880, " 行。")]
        cues = tl.layout(units, 5000)
        self.assertEqual(len(cues), 3)
        tl.validate(cues, "Yes. 好。 行。", 5000, [1300, 3700])

    def test_digital_silence_and_rapid_speech(self):
        units = [unit(100, 500, "左边。"), unit(1000, 1300, "Right.")]
        cues = tl.layout(units, 1600, barriers=[750])
        self.assertEqual(len(cues), 2)
        tl.validate(cues, "左边。 Right.", 1600, [750])
        # There is not enough screen time to show this text at any allowed rate.
        with self.assertRaises(ValueError):
            tl.layout([unit(0, 160, "A" * 38)], 400)

    def test_no_unreadable_single_frame_or_cross_block_overlap(self):
        units = [unit(0, 350, "Hello "), unit(350, 400, "there. "), unit(400, 520, "Hi!")]
        cues = tl.layout(units, 1500)
        tl.validate(cues, "Hello there. Hi!", 1500)
        with self.assertRaises(ValueError):
            tl.layout([unit(0, 800, "First"), unit(799, 1200, "second")], 2000)

    def test_wrap_two_lines_and_do_not_break_english_words(self):
        text = "A short phrase followed by a longer phrase with punctuation."
        wrapped = tl.wrap(text)
        self.assertEqual(len(wrapped.splitlines()), 2)
        self.assertEqual(wrapped.replace("\n", " "), text)
        self.assertIsNone(tl.wrap("A" * 41))
        self.assertEqual(tl.width("字幕AB"), 6)
        self.assertTrue(all(tl.width(s) <= 40 for s in tl.wrap("字幕示例，" * 7).splitlines()))

    def test_bad_export_refused(self):
        for cues, source, limit, barriers in (
            ([], "", 1000, []),
            ([unit(0, 0.399, "A")], "A", 500, []),
            ([unit(0, 0.8, "A")], "A", 799, []),
            ([unit(0, 0.8, "A")], "A", 800, [400]),
            ([unit(0, 6.001, "A")], "A", 7000, []),
            ([unit(0, 0.8, "a\nb\nc")], "abc", 800, []),
            ([unit(0, 0.8, "This is much too long to show.")], "This is much too long to show.", 800, []),
            ([unit(0, 0.8, "A")], "A!", 800, []),
            ([unit(0, 0.8, "A"), unit(0.799, 1.2, "B")], "AB", 1300, []),
        ):
            with self.subTest(cues=cues), self.assertRaises(ValueError):
                tl.validate(cues, source, limit, barriers)

    def test_only_explicit_subtitle_flag_enables_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "output"
            for flags in (["--subtitles"], ["--subtitles", "--reference", __file__, "--diagnostic-words"]):
                with (
                    patch.object(sys, "argv", ["trial", __file__, str(root), str(target), *flags]),
                    patch("sys.stderr"),
                    self.assertRaises(SystemExit),
                ):
                    qwen_trial.main()
                self.assertFalse(target.exists())

    def test_timeout_leaves_no_subtitle_or_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "original.json"
            source.write_text("keep", "utf8")
            argv = [
                "trial",
                __file__,
                str(folder),
                str(folder / "output"),
                "--reference",
                str(source),
                "--subtitles",
            ]
            with (
                patch.object(sys, "argv", argv),
                patch.object(qwen_trial, "run_worker", side_effect=subprocess.TimeoutExpired("test", 1)),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                qwen_trial.main()
            self.assertEqual(list(folder.iterdir()), [source])
            self.assertEqual(source.read_text("utf8"), "keep")


@unittest.skipUnless(importlib.util.find_spec("numpy"), "optional Qwen trial requires NumPy")
class AlignmentDecoder(unittest.TestCase):
    def test_collapsed_words_and_extreme_span(self):
        import numpy as np

        scores = np.zeros((6, 251))
        scores[:, 10] = 8
        scores[1, 230] = 9
        pcm = np.full(250 * 640, 0.04)
        units = tl.decode("One, two. 三！", ["One", "two", "三"], scores, pcm)
        self.assertEqual("".join(v["text"] for v in units), "One, two. 三！")
        self.assertTrue(all(0 < r["end"] - r["start"] <= 1600 for r in units))
        self.assertTrue(all(a["end"] <= b["start"] for a, b in itertools.pairwise(units)))

    def test_unusable_inputs_rejected(self):
        import numpy as np

        for scores, pcm in (
            (np.zeros((2, 11)), np.zeros(6400)),
            (np.full((2, 11), np.nan), np.ones(6400)),
            (np.ones((2, 12)), np.ones(6400)),
        ):
            with self.assertRaises(ValueError):
                tl.decode("First", ["First"], scores, pcm)

    def test_silence_never_becomes_word(self):
        import numpy as np

        pcm = np.repeat([0.04, 0, 0.04], [16000, 8000, 16000])
        barriers = tl.quiet_boundaries(pcm)
        self.assertEqual(barriers, [1250])
        scores = np.zeros((4, 63))
        scores[0, 5] = scores[1, 40] = scores[2, 45] = scores[3, 55] = 12
        units = tl.decode("A B", ["A", "B"], scores, pcm)
        self.assertFalse(any(u["start"] < 1250 < u["end"] for u in units))

    def test_confidence_protects_real_pause(self):
        import numpy as np

        units = [unit(40, 160, "Oh "), unit(180, 360, "good "), unit(3200, 3400, "news.")]
        scores = np.zeros((6, 200))
        scores[:, 2] = 20
        self.assertEqual(tl.repair_splits(units, scores, self.fail), 0)
        new = [unit(2670, 2800, "Oh "), unit(2900, 3160, "good "), unit(3200, 3400, "news.")]
        self.assertEqual(tl.repair_splits(units, np.zeros_like(scores), lambda *_: new), 1)
        self.assertEqual(units, new)
