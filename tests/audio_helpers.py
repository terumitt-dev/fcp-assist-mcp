"""テスト用の合成音声。位置が分かっているので、検出結果と突き合わせられる。"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000


def synth(
    seconds: float = 60.0,
    *,
    impacts: tuple[tuple[float, float], ...] = ((12.0, 0.8), (40.0, 0.3)),
    cheer: tuple[float, float] | None = (50.0, 55.0),
    background: float = 0.01,
    seed: int = 0,
) -> np.ndarray:
    """背景の雑音 + 鋭い音 (打球音のつもり) + 徐々に大きくなる歓声。16bit の配列を返す。

    impacts: (時刻の秒, 振幅)。30 ミリ秒の減衰するノイズバースト。
    cheer: (開始秒, 終了秒)。この間に振幅が背景から 0.15 まで大きくなり、終わると静かになる。
    """
    rng = np.random.default_rng(seed)
    n = int(seconds * SAMPLE_RATE)
    x = rng.normal(0.0, background, n)
    for at, amplitude in impacts:
        i = int(at * SAMPLE_RATE)
        length = int(0.03 * SAMPLE_RATE)
        burst = rng.normal(0.0, 1.0, length) * np.exp(-np.linspace(0, 5, length)) * amplitude
        x[i : i + length] += burst
    if cheer is not None:
        a, b = (int(t * SAMPLE_RATE) for t in cheer)
        ramp = np.linspace(background, 0.15, b - a)
        x[a:b] += rng.normal(0.0, 1.0, b - a) * ramp
    return np.clip(x * 32767, -32768, 32767).astype("<i2")


def write_wav(path: Path, samples: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(SAMPLE_RATE)
        f.writeframes(samples.tobytes())
    return path
