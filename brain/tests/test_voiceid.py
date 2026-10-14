import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

from jarvis import voiceid
from jarvis.voiceid import RATE, Ring, Voice


def unit(*xs):
    v = np.array(xs, dtype=np.float64)
    return v / np.linalg.norm(v)


def tone(secs, db=-20.0):
    t = np.arange(int(RATE * secs)) / RATE
    amp = 32768 * 10 ** (db / 20)
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.int16)


class FakeVoice(Voice):
    def __init__(self, folder: Path, answers: list):
        self.folder = folder
        self.print_path = folder / "voiceprint.json"
        self.print = None
        self.session = object()
        self.answers = list(answers)

    def embed(self, pcm):
        return self.answers.pop(0)


class RingTests(unittest.TestCase):
    def test_spans_follow_the_frame_numbers_and_restart_after_a_gap(self):
        r = Ring()
        r.add(1000, np.arange(10, dtype=np.int16))
        r.add(1010, np.arange(10, 20, dtype=np.int16))
        self.assertEqual(r.span(1005, 1012).tolist(), [5, 6, 7, 8, 9, 10, 11])
        self.assertEqual(len(r.span(0, 999)), 0)
        r.add(5000, np.ones(4, dtype=np.int16))
        self.assertEqual((r.start, len(r.data)), (5000, 4))

    def test_keeps_only_the_last_two_minutes(self):
        r = Ring()
        chunk = np.zeros(RATE * 10, dtype=np.int16)
        for k in range(15):
            r.add(k * len(chunk), chunk)
        self.assertEqual(len(r.data), voiceid.KEEP)
        self.assertEqual(r.start, 15 * len(chunk) - voiceid.KEEP)


class FeatureTests(unittest.TestCase):
    def test_silence_is_trimmed_but_steady_background_is_kept(self):
        quiet = np.zeros(RATE, dtype=np.int16)
        speech = np.concatenate([quiet, tone(1.0), quiet])
        self.assertAlmostEqual(len(voiceid.voiced(speech)) / RATE, 1.0, delta=0.1)
        steady = tone(2.0, db=-30) + tone(2.0, db=-25)
        self.assertAlmostEqual(len(voiceid.voiced(steady)) / RATE, 2.0, delta=0.05)

    def test_fbank_has_80_mean_free_bands(self):
        f = voiceid.fbank(tone(1.0).astype(np.float32) / 32768)
        self.assertEqual(f.shape, (98, 80))
        self.assertLess(float(np.abs(f.mean(axis=0)).max()), 1e-3)


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def enrolled(self, answers):
        clips = [(unit(1, 0.05 * k, 0), 3.0) for k in range(3)]
        v = FakeVoice(self.folder, clips + answers)
        out = v.enroll([np.zeros(1)] * 3)
        self.assertTrue(out["ok"], out)
        return v

    def test_enrolling_needs_three_long_clips_and_stores_a_private_voiceprint(self):
        short = FakeVoice(self.folder, [(unit(1, 0), 3.0), (unit(1, 0), 1.0), (None, 0.1)])
        self.assertFalse(short.enroll([np.zeros(1)] * 3)["ok"])
        v = self.enrolled([])
        self.assertEqual(oct(os.stat(v.print_path).st_mode & 0o777), "0o600")
        self.assertTrue(0.45 <= v.print["threshold"] <= 0.6)
        v.forget()
        self.assertFalse(v.print_path.exists())
        self.assertEqual(v.score(np.zeros(1)), {"enrolled": False})

    def test_long_speech_is_judged_and_short_speech_never_rejected(self):
        v = self.enrolled([(unit(1, 0.1, 0), 2.0), (unit(0, 1, 0), 2.0), (unit(0, 1, 0), 0.6), (unit(1, 0, 0), 0.6), (None, 0.2)])
        self.assertTrue(v.score(np.zeros(1))["match"])
        self.assertFalse(v.score(np.zeros(1))["match"])
        self.assertIsNone(v.score(np.zeros(1))["match"])
        self.assertTrue(v.score(np.zeros(1))["match"])
        self.assertIsNone(v.score(np.zeros(1))["match"])

    def test_queries_and_audio_share_one_stream(self):
        v = self.enrolled([(unit(1, 0, 0), 2.0)])
        pcm = tone(2.0)

        def frame(kind, body):
            return kind + struct.pack("<I", len(body)) + body

        stream = frame(b"A", struct.pack("<q", 32000) + pcm.tobytes())
        stream += frame(b"Q", json.dumps({"id": 7, "op": "verify", "from": 32000, "to": 64000}).encode())
        stream += frame(b"Q", json.dumps({"id": 8, "op": "status"}).encode())
        out = io.StringIO()
        old = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.TextIOWrapper(io.BytesIO(stream)), out
        try:
            voiceid.serve(v)
        finally:
            sys.stdin, sys.stdout = old
        lines = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual(lines[0], {"ready": True, "enrolled": True})
        self.assertEqual((lines[1]["id"], lines[1]["match"]), (7, True))
        self.assertEqual(lines[2], {"id": 8, "enrolled": True})


if __name__ == "__main__":
    unittest.main()
