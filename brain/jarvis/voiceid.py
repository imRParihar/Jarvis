from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
import threading
import time
import urllib.request
import wave
from pathlib import Path

import numpy as np
import onnxruntime as ort

RATE = 16000
MODEL = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL
SHA256 = "aa3cfc16963a10586a9393f5035d6d6b57e98d358b347f80c2a30bf4f00ceba2"
KEEP = RATE * 120
MIN_VOICED = 0.3
SURE_VOICED = 1.0
ENROLL_VOICED = 1.5
WINDOW_AFTER = 4.0


def home() -> Path:
    return Path(os.environ.get("JARVIS_HOME") or Path.home() / "Library/Application Support/Jarvis")


def ensure_model(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / MODEL
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == SHA256:
        return path
    part = path.with_suffix(".part")
    urllib.request.urlretrieve(URL, part)
    if hashlib.sha256(part.read_bytes()).hexdigest() != SHA256:
        part.unlink(missing_ok=True)
        raise RuntimeError("the downloaded voice model doesn't match its checksum")
    part.replace(path)
    return path


def _mel_banks(bins: int = 80, nfft: int = 512, low: float = 20.0, high: float = RATE / 2) -> np.ndarray:
    def mel(f):
        return 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)

    lo, hi = mel(low), mel(high)
    delta = (hi - lo) / (bins + 1)
    freqs = mel(np.arange(nfft // 2) * RATE / nfft)
    banks = np.zeros((bins, nfft // 2 + 1))
    for b in range(bins):
        left, center, right = lo + b * delta, lo + (b + 1) * delta, lo + (b + 2) * delta
        up = (freqs - left) / (center - left)
        down = (right - freqs) / (right - center)
        banks[b, : nfft // 2] = np.maximum(0.0, np.minimum(up, down))
    return banks


BANKS = _mel_banks()
WINDOW = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85


def fbank(x: np.ndarray) -> np.ndarray:
    n = 1 + (len(x) - 400) // 160
    if n < 1:
        return np.zeros((0, 80), dtype=np.float32)
    idx = np.arange(400)[None, :] + 160 * np.arange(n)[:, None]
    f = x[idx].astype(np.float64)
    f -= f.mean(axis=1, keepdims=True)
    f[:, 1:] -= 0.97 * f[:, :-1]
    f[:, 0] *= 0.03
    power = np.abs(np.fft.rfft(f * WINDOW, 512)) ** 2
    feats = np.log(np.maximum(power @ BANKS.T, np.finfo(np.float32).eps))
    return (feats - feats.mean(axis=0)).astype(np.float32)


def voiced(pcm: np.ndarray) -> np.ndarray:
    x = pcm.astype(np.float32) / 32768.0
    hop = RATE // 50
    n = len(x) // hop
    if n == 0:
        return x[:0]
    frames = x[: n * hop].reshape(n, hop)
    db = 10 * np.log10(np.maximum((frames ** 2).mean(axis=1), 1e-12))
    keep = db > max(db.max() - 30, -55)
    keep = keep | np.roll(keep, 1) | np.roll(keep, -1)
    return frames[keep].reshape(-1)


class Voice:
    def __init__(self, folder: Path):
        self.folder = folder
        self.session: ort.InferenceSession | None = None
        self.lock = threading.Lock()
        self.print_path = folder / "voiceprint.json"
        self.print: dict | None = None
        self.load()
        if self.print:
            self.prepare()

    def prepare(self) -> None:
        with self.lock:
            if self.session is None:
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 2
                opts.inter_op_num_threads = 1
                self.session = ort.InferenceSession(str(ensure_model(self.folder)), opts, providers=["CPUExecutionProvider"])

    def load(self) -> None:
        try:
            data = json.loads(self.print_path.read_text())
            self.print = data if data.get("model") == MODEL else None
        except (OSError, ValueError):
            self.print = None

    @property
    def enrolled(self) -> bool:
        return self.print is not None

    def _vector(self, speech: np.ndarray) -> np.ndarray:
        self.prepare()
        e = self.session.run(None, {"x": fbank(speech)[None]})[0][0]
        return e / (np.linalg.norm(e) + 1e-9)

    def embed(self, pcm: np.ndarray) -> tuple[np.ndarray | None, float]:
        speech = voiced(pcm)
        secs = len(speech) / RATE
        if secs < MIN_VOICED:
            return None, secs
        return self._vector(speech[-RATE * 8:]), secs

    def parts(self, pcm: np.ndarray) -> list[np.ndarray]:
        speech = voiced(pcm)[-RATE * 12:]
        if len(speech) <= RATE * WINDOW_AFTER:
            return []
        step, size = RATE, RATE * 2
        return [self._vector(speech[k:k + size]) for k in range(0, len(speech) - size + 1, step)]

    def score(self, pcm: np.ndarray) -> dict:
        if not self.print:
            return {"enrolled": False}
        e, secs = self.embed(pcm)
        if e is None:
            return {"enrolled": True, "voiced": round(secs, 2), "match": None}
        mine = np.asarray(self.print["embedding"])
        s = float(e @ mine)
        t = float(self.print["threshold"])
        if s < t and secs > WINDOW_AFTER:
            s = max([s] + [float(w @ mine) - 0.05 for w in self.parts(pcm)])
        if secs >= SURE_VOICED:
            match = s >= t
        else:
            match = True if s >= t + 0.1 else None
        return {"enrolled": True, "voiced": round(secs, 2), "score": round(s, 3), "threshold": t, "match": match}

    def enroll(self, clips: list[np.ndarray]) -> dict:
        embs = []
        for pcm in clips:
            e, secs = self.embed(pcm)
            if e is not None and secs >= ENROLL_VOICED:
                embs.append(e)
        if len(embs) < 3:
            return {"ok": False, "error": f"heard enough speech in {len(embs)} of {len(clips)} recordings; need 3"}
        m = np.stack(embs)
        center = m.mean(axis=0)
        center /= np.linalg.norm(center)
        others = []
        for k in range(len(m)):
            rest = np.delete(m, k, axis=0).mean(axis=0)
            others.append(float(m[k] @ (rest / np.linalg.norm(rest))))
        threshold = round(float(min(0.6, max(0.45, min(others) - 0.3))), 3)
        self.print = {"model": MODEL, "embedding": [round(float(v), 6) for v in center], "threshold": threshold,
                      "clips": len(embs), "self": [round(v, 3) for v in others], "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
        tmp = self.print_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.print))
        os.chmod(tmp, 0o600)
        tmp.replace(self.print_path)
        return {"ok": True, "threshold": threshold, "self": self.print["self"]}

    def forget(self) -> dict:
        self.print_path.unlink(missing_ok=True)
        self.print = None
        return {"ok": True}


class Ring:
    def __init__(self):
        self.start = 0
        self.data = np.zeros(0, dtype=np.int16)

    def add(self, frame: int, pcm: np.ndarray) -> None:
        if frame != self.start + len(self.data):
            self.start, self.data = frame, pcm.copy()
        else:
            self.data = np.concatenate((self.data, pcm))
        if len(self.data) > KEEP:
            cut = len(self.data) - KEEP
            self.data = self.data[cut:]
            self.start += cut

    def span(self, a: int, b: int) -> np.ndarray:
        a, b = max(a, self.start), min(b, self.start + len(self.data))
        return self.data[a - self.start: b - self.start] if b > a else self.data[:0]


def read_wav(path: str) -> np.ndarray:
    with wave.open(path, "rb") as w:
        if w.getframerate() != RATE or w.getsampwidth() != 2:
            raise SystemExit("needs 16 kHz 16-bit audio")
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        return pcm.reshape(-1, w.getnchannels())[:, 0] if w.getnchannels() > 1 else pcm


OUT = threading.Lock()


def reply(o: dict) -> None:
    with OUT:
        sys.stdout.write(json.dumps(o) + "\n")
        sys.stdout.flush()


def prepare_later(voice: Voice, rid) -> None:
    def run():
        try:
            voice.prepare()
            reply({"id": rid, "ok": True})
        except Exception as e:
            reply({"id": rid, "ok": False, "error": f"couldn't get the voice model: {e}"})

    threading.Thread(target=run, daemon=True).start()


def handle(voice: Voice, ring: Ring, q: dict) -> dict:
    op = q.get("op")
    rid = {"id": q.get("id")}
    if op == "verify":
        if voice.print and voice.session is None:
            return {**rid, "enrolled": True, "match": None, "loading": True}
        return {**rid, **voice.score(ring.span(int(q["from"]), int(q["to"])))}
    if op == "prepare":
        prepare_later(voice, q.get("id"))
        return {}
    if op == "enroll":
        return {**rid, **voice.enroll([ring.span(int(a), int(b)) for a, b in q.get("spans", [])])}
    if op == "forget":
        return {**rid, **voice.forget()}
    if op == "status":
        voice.load()
        return {**rid, "enrolled": voice.enrolled}
    return {**rid, "error": f"unknown op {op}"}


def serve(voice: Voice) -> int:
    ring = Ring()
    stream = sys.stdin.buffer
    reply({"ready": True, "enrolled": voice.enrolled})
    while True:
        head = stream.read(5)
        if len(head) < 5:
            return 0
        kind, size = head[:1], struct.unpack("<I", head[1:])[0]
        body = stream.read(size)
        if len(body) < size:
            return 0
        if kind == b"A":
            frame = struct.unpack("<q", body[:8])[0]
            ring.add(frame, np.frombuffer(body[8: 8 + (size - 8) // 2 * 2], dtype="<i2"))
        elif kind == b"Q":
            try:
                out = handle(voice, ring, json.loads(body))
                if out:
                    reply(out)
            except Exception as e:
                reply({"id": None, "error": f"{type(e).__name__}: {e}"})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--enroll", nargs="+")
    ap.add_argument("--score", nargs="+")
    args = ap.parse_args()
    try:
        voice = Voice(home() / "voiceid")
    except Exception as e:
        reply({"error": f"{type(e).__name__}: {e}"})
        return 1
    if args.enroll:
        reply(voice.enroll([read_wav(p) for p in args.enroll]))
    if args.score:
        for p in args.score:
            reply({"file": p, **voice.score(read_wav(p))})
    if args.enroll or args.score:
        return 0
    return serve(voice)


if __name__ == "__main__":
    sys.exit(main())
