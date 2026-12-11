"""テスト用の合成映像。動く時間と場面の切り替わりが分かっているので、結果と突き合わせられる。"""

from __future__ import annotations

import subprocess  # noqa: S404
from pathlib import Path

import numpy as np

WIDTH = 160
HEIGHT = 90
FPS = 30


def frames(
    seconds: float = 30.0,
    *,
    moving: tuple[float, float] | None = (10.0, 20.0),
    cut_at: float | None = 25.0,
) -> np.ndarray:
    """(枚数, 高さ, 幅) の 8bit グレースケール。

    - いつもは暗い背景 (明るさ 30) に、白い四角が止まっている。
    - moving (開始秒, 終了秒) の間だけ、四角が左右に大きく往復する。
    - cut_at 秒から、背景が明るく (200) なる (場面の切り替わり)。
    """
    n = int(seconds * FPS)
    out = np.empty((n, HEIGHT, WIDTH), dtype=np.uint8)
    for i in range(n):
        t = i / FPS
        background = 200 if cut_at is not None and t >= cut_at else 30
        out[i] = background
        x = 65
        if moving is not None and moving[0] <= t < moving[1]:
            x = int(65 + 55 * np.sin(2 * np.pi * (t - moving[0])))
        out[i, 30:60, x : x + 30] = 255 if background < 128 else 0
    return out


def write_video(ffmpeg: str, dest: Path, data: np.ndarray, wav: Path | None = None) -> Path:
    """data を mp4 / mov などに書き出す (コーデックは ffmpeg に必ず入っている mpeg4)。"""
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
    ]
    if wav is not None:
        cmd += ["-i", str(wav), "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p", str(dest)]
    subprocess.run(cmd, input=data.tobytes(), check=True, capture_output=True)  # noqa: S603
    return dest


def mean_brightness(ffmpeg: str, image: Path) -> float:
    """画像ファイルの明るさの平均 (0〜255)。ffmpeg で読み直して確かめる。"""
    raw = subprocess.run(  # noqa: S603
        [ffmpeg, "-loglevel", "error", "-i", str(image), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        check=True,
        capture_output=True,
    ).stdout
    return float(np.frombuffer(raw, dtype=np.uint8).mean())
