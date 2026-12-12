"""映像の動きの量と、場面の切り替わりを数値にする。

やっていること:
1. 映像を小さなグレースケール (既定 128x72) にして、1 秒あたり既定 10 枚で受け取る。
2. 1 つ前の画像との明るさの差の平均を「動きの量」(0〜100) にする。
   画面全体が止まっていれば 0 に近く、大きく動くほど大きい。
3. 明るさの分布 (ヒストグラム) が大きく変わった所を、場面の切り替わりとする。
4. 区間 (既定 2 秒) ごとに、動きの量の平均と最大をまとめる。

モデルの学習ではなく、数値の集計だけで作る。ジャンルごとの違いは PRESETS で差し替える。
手持ち撮影の揺れやカメラを振った動きも「動き」に数える (被写体の動きと区別しない)。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from ..errors import FcpAssistError

FRAME_WIDTH = 128
FRAME_HEIGHT = 72
_HIST_BINS = 32


@dataclass(frozen=True)
class MotionParams:
    """分析の設定。"""

    fps: float = 10.0  # 1 秒あたりに見る枚数
    segment_s: float = 2.0  # まとめる区間の長さ (秒)
    scene_threshold: float = 0.5  # 明るさの分布がどれだけ変わったら切り替わりとするか (0〜1)
    top: int = 10  # 動きの大きい区間を、上位いくつ返すか


PRESETS: dict[str, MotionParams] = {
    "softball": MotionParams(),
}


def get_params(genre: str, **overrides: Any) -> MotionParams:
    if genre not in PRESETS:
        names = "、".join(sorted(PRESETS))
        raise FcpAssistError(f"未対応のジャンルです: {genre!r}", hint=f"使えるジャンル: {names}")
    given = {k: v for k, v in overrides.items() if v is not None}
    return replace(PRESETS[genre], **given)


def _histogram(frame: np.ndarray) -> np.ndarray:
    counts = np.bincount(frame.ravel() >> 3, minlength=_HIST_BINS)
    return counts.astype(np.float32) / frame.size


class MotionBuilder:
    """グレースケールの生データを少しずつ受け取り、1 枚ごとの動きの量と分布の変化を作る。

    i 枚目の値は「i-1 枚目から i 枚目への変化」。0 枚目は比べる相手がないので 0。
    """

    def __init__(self, width: int = FRAME_WIDTH, height: int = FRAME_HEIGHT) -> None:
        self.frame_bytes = width * height
        self.frames = 0
        self._leftover = b""
        self._prev: np.ndarray | None = None
        self._prev_hist: np.ndarray | None = None
        self._motion: list[float] = []
        self._change: list[float] = []

    def feed(self, data: bytes) -> None:
        data = self._leftover + data
        count = len(data) // self.frame_bytes
        used = count * self.frame_bytes
        self._leftover = data[used:]
        if count == 0:
            return
        frames = np.frombuffer(data[:used], dtype=np.uint8).reshape(count, self.frame_bytes)
        for frame in frames:
            hist = _histogram(frame)
            if self._prev is None or self._prev_hist is None:
                self._motion.append(0.0)
                self._change.append(0.0)
            else:
                diff = np.abs(frame.astype(np.int16) - self._prev.astype(np.int16))
                self._motion.append(float(diff.mean()) / 255.0 * 100.0)
                self._change.append(float(np.abs(hist - self._prev_hist).sum()) / 2.0)
            self._prev = frame
            self._prev_hist = hist
            self.frames += 1

    def finish(self) -> tuple[np.ndarray, np.ndarray]:
        """(1 枚ごとの動きの量 0〜100, 1 枚ごとの明るさの分布の変化 0〜1)。端数は捨てる。"""
        return (
            np.asarray(self._motion, dtype=np.float32),
            np.asarray(self._change, dtype=np.float32),
        )


def summarize(
    motion: np.ndarray, change: np.ndarray, params: MotionParams
) -> tuple[list[dict[str, float]], list[float]]:
    """区間ごとのまとめと、場面の切り替わりの時刻を返す。時刻は分析した範囲の先頭からの秒。

    区間の値は、その区間に入る変化の平均と最大。比べる相手のない 1 枚目と、場面の切り替わりの
    瞬間 (画面全体が入れ替わるだけで、動きではない) は除く。切り替わりを含む区間は
    scene_change で分かるようにする。
    """
    n = motion.size
    if n == 0:
        return [], []
    times = np.arange(n, dtype=np.float64) / params.fps
    scenes = [float(times[i]) for i in np.flatnonzero(change >= params.scene_threshold)]
    total_s = n / params.fps
    count = max(1, int(np.ceil(total_s / params.segment_s - 1e-9)))
    index = np.minimum((times / params.segment_s).astype(np.int64), count - 1)
    is_scene = change >= params.scene_threshold
    valid = (np.arange(n) > 0) & ~is_scene  # 0 枚目は比べる相手がない
    segments: list[dict[str, float]] = []
    for k in range(count):
        in_segment = index == k
        mask = in_segment & valid
        start = k * params.segment_s
        end = min((k + 1) * params.segment_s, total_s)
        values = motion[mask]
        segments.append(
            {
                "start_s": start,
                "end_s": end,
                "motion": float(values.mean()) if values.size else 0.0,
                "peak": float(values.max()) if values.size else 0.0,
                "scene_change": bool(np.any(in_segment & is_scene)),
            }
        )
    return segments, scenes
