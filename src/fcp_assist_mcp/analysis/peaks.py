"""音のピーク (打球音や歓声) を見つける。

やっていること:
1. 音を 10 ミリ秒ごとの音量 (dB) にする (高い音を強調して、風やマイクの低い雑音を目立たせない)。
2. 周囲 (既定は前後 5 秒ずつ、合計 10 秒) の「いつもの音量」を中央値で求め、
   そこからの大きさをスコアにする。
3. スコアが閾値を超える山を、時間が近いものは強いほうだけ残して候補にする。

モデルの学習ではなく、数値の集計だけで作る。ジャンルごとの違いは PRESETS で差し替える。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from ..errors import FcpAssistError
from .ffmpeg import SAMPLE_RATE

HOP_SAMPLES = SAMPLE_RATE // 100  # 10 ミリ秒
HOP_S = HOP_SAMPLES / SAMPLE_RATE
_FLOOR_DB = -120.0
_PRE_EMPHASIS = 0.97


@dataclass(frozen=True)
class PeakParams:
    """検出の設定。値は dB (周囲の音量からどれだけ大きいか) と秒。"""

    threshold_db: float = 12.0
    min_separation_s: float = 4.0
    max_extent_before_s: float = 3.0  # 候補区間の開始を、ピークの何秒前まで広げるか
    max_extent_after_s: float = 6.0  # 候補区間の終了を、ピークの何秒後まで広げるか
    max_candidates: int = 100
    baseline_window_s: float = 10.0  # 「いつもの音量」を求める窓の全体の長さ (前後 5 秒ずつ)


# ジャンルごとの初期値。ここに足せば、他のスポーツ向けに差し替えられる。
PRESETS: dict[str, PeakParams] = {
    "softball": PeakParams(),
}


def get_params(genre: str, **overrides: Any) -> PeakParams:
    if genre not in PRESETS:
        names = "、".join(sorted(PRESETS))
        raise FcpAssistError(f"未対応のジャンルです: {genre!r}", hint=f"使えるジャンル: {names}")
    given = {k: v for k, v in overrides.items() if v is not None}
    return replace(PRESETS[genre], **given)


class EnvelopeBuilder:
    """PCM (16bit モノラル) を少しずつ受け取り、10 ミリ秒ごとの音量 (RMS) を作る。"""

    def __init__(self) -> None:
        self.samples = 0
        self._values: list[np.ndarray] = []
        self._leftover = b""
        self._prev_sample = 0.0
        self._carry = np.empty(0, dtype=np.float32)

    def feed(self, data: bytes) -> None:
        data = self._leftover + data
        usable = len(data) // 2 * 2
        self._leftover = data[usable:]
        if usable == 0:
            return
        x = np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
        self.samples += x.size
        # 高域を強調 (打球音のような鋭い音を目立たせ、低い雑音を弱める)
        y = np.empty_like(x)
        y[0] = x[0] - _PRE_EMPHASIS * self._prev_sample
        y[1:] = x[1:] - _PRE_EMPHASIS * x[:-1]
        self._prev_sample = float(x[-1])
        y = np.concatenate([self._carry, y])
        blocks = y.size // HOP_SAMPLES
        used = blocks * HOP_SAMPLES
        if blocks:
            rms = np.sqrt(np.mean(y[:used].reshape(blocks, HOP_SAMPLES) ** 2, axis=1))
            self._values.append(rms.astype(np.float32))
        self._carry = y[used:]

    def finish(self) -> np.ndarray:
        """10 ミリ秒ごとの音量 (dB)。端数は捨てる。"""
        if not self._values:
            return np.empty(0, dtype=np.float32)
        rms = np.concatenate(self._values)
        return np.maximum(20.0 * np.log10(np.maximum(rms, 1e-6)), _FLOOR_DB).astype(np.float32)


def baseline_db(env_db: np.ndarray, window_s: float) -> np.ndarray:
    """周囲の「いつもの音量」。0.1 秒ごとの平均を作り、その中央値を窓ごとに求める。"""
    decimate = 10
    n = env_db.size
    padded_len = -(-n // decimate) * decimate
    padded = np.pad(env_db, (0, padded_len - n), mode="edge")
    blocks = padded.reshape(-1, decimate).mean(axis=1)
    width = max(3, int(window_s / (decimate * HOP_S)) | 1)
    edged = np.pad(blocks, width // 2, mode="edge")
    median = np.median(sliding_window_view(edged, width), axis=1)
    return np.repeat(median, decimate)[:n].astype(np.float32)


def detect_peaks(env_db: np.ndarray, params: PeakParams) -> list[dict[str, float]]:
    """音量 (dB) の並びから、ピーク候補を返す。時刻は、先頭からの秒。"""
    n = env_db.size
    if n < 3:
        return []
    score = env_db - baseline_db(env_db, params.baseline_window_s)
    left = np.concatenate(([-np.inf], score[:-1]))
    right = np.concatenate((score[1:], [-np.inf]))
    candidates = np.flatnonzero((score >= params.threshold_db) & (score >= left) & (score >= right))
    if candidates.size == 0:
        return []

    separation = max(1, round(params.min_separation_s / HOP_S))
    taken = np.zeros(n, dtype=bool)
    chosen: list[int] = []
    for index in candidates[np.argsort(-score[candidates], kind="stable")]:
        if taken[index]:
            continue
        chosen.append(int(index))
        taken[max(0, index - separation) : index + separation + 1] = True
        if len(chosen) >= params.max_candidates:
            break

    edge = params.threshold_db * 0.5
    before = round(params.max_extent_before_s / HOP_S)
    after = round(params.max_extent_after_s / HOP_S)
    result: list[dict[str, float]] = []
    for index in sorted(chosen):
        first = index
        while first > 0 and index - first < before and score[first - 1] >= edge:
            first -= 1
        last = index
        while last < n - 1 and last - index < after and score[last + 1] >= edge:
            last += 1
        result.append(
            {
                "peak_s": index * HOP_S,
                "start_s": first * HOP_S,
                "end_s": (last + 1) * HOP_S,
                "score_db": float(score[index]),
            }
        )
    return result
