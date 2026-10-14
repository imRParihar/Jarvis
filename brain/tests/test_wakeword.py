import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from jarvis.wakeword import MODELS, RATE, Detector, home, read_wav

FOLDER = home() / "wakeword"
READY = all((FOLDER / m).exists() for m in MODELS) and shutil.which("say") is not None


def speak(text: str, folder: Path) -> np.ndarray:
    path = folder / "clip.wav"
    subprocess.run(["say", "-o", str(path), "--data-format=LEI16@16000", text], check=True)
    pcm = read_wav(str(path))
    return np.concatenate((np.zeros(RATE, np.int16), pcm, np.zeros(RATE, np.int16)))


@unittest.skipUnless(READY, "wake word models or the say command are not available")
class WakeWordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detects_the_phrase_and_reports_when(self):
        pcm = speak("Hey Jarvis, pause the video", self.folder)
        hits = Detector(FOLDER).feed(pcm)
        self.assertEqual(len(hits), 1)
        sample, score = hits[0]
        self.assertGreater(score, 0.5)
        self.assertTrue(RATE * 1.3 < sample < RATE * 2.6)

    def test_ignores_ordinary_speech(self):
        pcm = speak("That is positive. The video is about entrepreneurs pitching their business to investors.", self.folder)
        self.assertEqual(Detector(FOLDER).feed(pcm), [])

    def test_streams_in_odd_sized_pieces(self):
        pcm = speak("Hey Jarvis, what time is it", self.folder)
        det = Detector(FOLDER)
        hits = []
        for i in range(0, len(pcm), 1000):
            hits += det.feed(pcm[i:i + 1000])
        self.assertEqual(len(hits), 1)


if __name__ == "__main__":
    unittest.main()
