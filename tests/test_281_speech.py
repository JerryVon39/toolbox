"""Offline speech selection, submission and SRT integrity checks."""

import io
from unittest.mock import patch

from test_rc5_speech import Isolated

from toolbox import fast_speech as fast
from toolbox import jobs, model_manager, storage, subtitles, whisper_service
from toolbox import qwen_components as qwen
from toolbox.blueprints import transcribe
from toolbox.helpers import fmt_srt, fmt_txt


class AutomaticModel(Isolated):
    def test_recommendation_uses_only_ready_backends(self):
        with (
            patch.object(whisper_service, "default_model", return_value="tiny"),
            patch.object(whisper_service, "model_is_cached", return_value=True),
            patch.object(whisper_service, "package_available") as package,
            patch.object(model_manager.components, "resolve") as ffmpeg,
            patch.object(model_manager, "start") as install,
        ):
            package.return_value = True
            both = {fast.MODEL, fast.RUNTIME, qwen.MODEL, qwen.RUNTIME}
            self.assertEqual(model_manager.recommended_model(ready=both), "tiny")
            self.assertEqual(
                model_manager.recommended_model("yue", ready=both), qwen.MODEL
            )
            ffmpeg.return_value = None
            self.assertEqual(model_manager.recommended_model(ready=both), fast.MODEL)
            package.return_value = False
            ffmpeg.return_value = "ffmpeg"
            self.assertEqual(
                model_manager.recommended_model(ready={qwen.MODEL, qwen.RUNTIME}),
                qwen.MODEL,
            )
            self.assertEqual(
                model_manager.recommended_model(ready={fast.RUNTIME, fast.MODEL}),
                fast.MODEL,
            )
            install.assert_not_called()

    def test_automatic_and_manual_submission_keep_output_and_queue_index(self):
        def send(**params):
            return self.client.post(
                "/api/transcribe", data={"file": (io.BytesIO(b"x"), "x.wav"), **params}
            )

        with (
            patch.object(whisper_service, "package_available", return_value=False),
            patch.object(fast, "ready", return_value=False),
            patch.object(qwen, "ready", return_value=True),
            patch.object(qwen, "interpreter"),
            patch.object(transcribe.components, "resolve", return_value="ffmpeg"),
            patch.object(transcribe, "_probe_duration", return_value=2),
            patch.object(transcribe.threading, "Thread"),
        ):
            self.assertEqual(send(model="tiny").json["code"], "whisper_unavailable")
            self.assertEqual(
                send(qwen_output="subtitles").json["code"], "alignment_missing"
            )
            self.assertEqual(send(batch_index="0").json["code"], "invalid_batch_index")
            for params in ({}, {"batch_index": "2"}):
                response = send(**params)
                self.assertEqual(response.status_code, 200, response.json)
                job = jobs.get(response.json["data"]["task_id"])
                self.assertEqual(job["params"]["model"], qwen.MODEL)
                self.assertEqual(job["params"]["qwen_output"], "text")
                self.assertEqual(
                    job["params"].get("batch_index"), 2 if params else None
                )


class SrtDownload(Isolated):
    def test_timestamp_carry_and_reopen(self):
        self.assertEqual(fmt_srt(1.16), "00:00:01,160")
        self.assertEqual(fmt_srt(59.9998), "00:01:00,000")
        self.assertEqual(fmt_srt(3599.9998), "01:00:00,000")
        self.assertEqual(fmt_txt(59.997), "00:01:00.00")
        data = {
            "text": "line",
            "segments": [{"start": 1.16, "end": 59.9998, "text": "line"}],
        }
        for position, expected in [(None, "review.srt"), (3, "03-review.srt")]:
            key = str(position)
            jobs.create(
                key, {"tool": "transcribe", "params": {"batch_index": position}}
            )
            with patch.object(whisper_service, "transcribe_file", return_value=data):
                transcribe._run_transcription(
                    task_id=key,
                    upload_path=self.root / "review.wav",
                    filename="review.wav",
                    language="en",
                    model_name="base",
                    duration=60,
                )
            result = self.client.get("/api/transcribe/" + key).json["data"]["result"]
            srt = next(f for f in result["files"] if f["name"].endswith(".srt"))
            self.assertEqual(srt["download_name"], expected)
            with self.client.get(srt["url"]) as response:
                self.assertIn(expected, response.headers["Content-Disposition"])
                cue = subtitles.editable_srt(response.data, "auto")[0]
            self.assertEqual(
                (cue["start"], cue["end"]), ("00:00:01,160", "00:01:00,000")
            )
            storage.output_path("transcriptions", srt["name"]).unlink()
            available = self.client.get("/api/transcribe/" + key).json["data"][
                "result"
            ]["files"]
            self.assertNotIn(srt, available)
