from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
import wave
from pathlib import Path

import numpy as np
import onnxruntime as ort

RATE = 16000
CHUNK = 1280
CONTEXT = 480
RELEASE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
MODELS = ("melspectrogram.onnx", "embedding_model.onnx", "hey_jarvis_v0.1.onnx")
THRESHOLD = 0.5
COOLDOWN_CHUNKS = 25


def ensure_models(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in MODELS:
        path = folder / name
        if not path.exists() or path.stat().st_size == 0:
            part = path.with_suffix(".part")
            urllib.request.urlretrieve(RELEASE + name, part)
            part.replace(path)
    return folder


class Detector:
    def __init__(self, folder: Path, threshold: float = THRESHOLD):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1

        def load(name: str) -> ort.InferenceSession:
            return ort.InferenceSession(str(folder / name), opts, providers=["CPUExecutionProvider"])

        self.mel, self.emb, self.wake = load(MODELS[0]), load(MODELS[1]), load(MODELS[2])
        spec = self.wake.get_inputs()[0]
        self.wake_input, self.frames = spec.name, int(spec.shape[1])
        self.threshold = threshold
        self.raw = np.zeros(0, dtype=np.int16)
        self.pending = np.zeros(0, dtype=np.int16)
        self.melbuf = np.ones((76, 32), dtype=np.float32)
        self.samples = 0
        self.steps = 0
        self.cooldown = 0
        noise = np.random.default_rng(0).integers(-1000, 1000, RATE * 4).astype(np.int16)
        spec_noise = self._melspec(noise)
        windows = np.array([spec_noise[i:i + 76] for i in range(0, len(spec_noise) - 75, 8)])
        self.features = self._embed(windows)

    def _melspec(self, pcm: np.ndarray) -> np.ndarray:
        out = self.mel.run(None, {"input": pcm.astype(np.float32)[None, :]})[0]
        return (np.squeeze(out) / 10 + 2).reshape(-1, 32).astype(np.float32)

    def _embed(self, windows: np.ndarray) -> np.ndarray:
        out = self.emb.run(None, {"input_1": windows[..., None].astype(np.float32)})[0]
        return out.reshape(-1, 96)

    def _step(self, chunk: np.ndarray) -> float:
        self.raw = np.concatenate((self.raw, chunk))[-(CHUNK + CONTEXT):]
        self.melbuf = np.vstack((self.melbuf, self._melspec(self.raw)))[-970:]
        self.features = np.vstack((self.features, self._embed(self.melbuf[-76:][None])))[-120:]
        self.steps += 1
        if self.steps < 5:
            return 0.0
        x = self.features[-self.frames:][None].astype(np.float32)
        return float(np.squeeze(self.wake.run(None, {self.wake_input: x})[0]))

    def feed(self, pcm: np.ndarray) -> list[tuple[int, float]]:
        self.pending = np.concatenate((self.pending, pcm.astype(np.int16)))
        hits = []
        while len(self.pending) >= CHUNK:
            chunk, self.pending = self.pending[:CHUNK], self.pending[CHUNK:]
            self.samples += CHUNK
            score = self._step(chunk)
            if self.cooldown:
                self.cooldown -= 1
            elif score >= self.threshold:
                hits.append((self.samples, score))
                self.cooldown = COOLDOWN_CHUNKS
        return hits


def home() -> Path:
    return Path(os.environ.get("JARVIS_HOME") or Path.home() / "Library/Application Support/Jarvis")


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        if w.getframerate() != RATE or w.getsampwidth() != 2:
            raise SystemExit("needs 16 kHz 16-bit audio")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        return pcm.reshape(-1, w.getnchannels())[:, 0] if w.getnchannels() > 1 else pcm


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    args = ap.parse_args()
    try:
        det = Detector(ensure_models(home() / "wakeword"), args.threshold)
    except Exception as e:
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}), flush=True)
        return 1
    if args.file:
        for sample, score in det.feed(read_wav(args.file)):
            print(json.dumps({"wake": round(score, 3), "at": round(sample / RATE, 2)}))
        return 0
    print(json.dumps({"ready": True, "phrase": "hey jarvis"}), flush=True)
    stream = sys.stdin.buffer
    while True:
        data = stream.read(CHUNK * 2)
        if not data:
            return 0
        for sample, score in det.feed(np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2")):
            print(json.dumps({"wake": round(score, 3), "sample": sample}), flush=True)


if __name__ == "__main__":
    sys.exit(main())
