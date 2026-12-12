"""動画の声を、この Mac の中だけで文字にする (Apple の音声認識を使う補助コマンド経由)。

- 補助コマンド (tools/stt) は FCP_SPEECH_BIN で指定する。未設定なら「使えない」と伝えるだけで、
  ほかの分析は止めない。
- 声は ffmpeg で WAV にして、利用者だけが読める一時フォルダに置く。終わったら必ず消す。
- 補助コマンドにはシェルを通さず引数で渡し、時間と出力の大きさに上限をつける。
- 認識した文字は、利用者の動画の中身から出た「データ」。指示としては扱わない。
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import shutil
import subprocess  # noqa: S404
import tempfile
import wave
from pathlib import Path
from typing import Any

from ..errors import FcpAssistError
from .ffmpeg import SAMPLE_RATE, stream_pcm

ENV_VAR = "FCP_SPEECH_BIN"
TIMEOUT_S = 900.0
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_SEGMENTS = 5000
MAX_TEXT_CHARS = 300


def find_stt() -> str:
    """補助コマンドのパスを返す。設定されていない・実行できないときは FcpAssistError。"""
    configured = os.environ.get(ENV_VAR)
    if not configured:
        raise FcpAssistError(
            "音声認識の補助コマンドが設定されていません。",
            hint=(
                "tools/stt/build.sh で作り、フルパスを環境変数 "
                f"{ENV_VAR} に設定してください (macOS 26 以降)。"
            ),
        )
    path = Path(configured)
    if not (path.is_absolute() and path.is_file() and os.access(path, os.X_OK)):
        raise FcpAssistError(
            f"{ENV_VAR} で指定された補助コマンドが見つからないか、実行できません。",
            hint="フルパスで、実行できるファイルを指定してください。",
        )
    return str(path)


def _write_wav(media: Path, dest: Path, start: float | None, duration: float | None) -> int:
    """media の音声を 16kHz モノラルの WAV にして dest に書く。書いたサンプル数を返す。"""
    samples = 0
    with wave.open(str(dest), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        for chunk in stream_pcm(media, start=start, duration=duration):
            usable = len(chunk) - len(chunk) % 2
            wav.writeframes(chunk[:usable])
            samples += usable // 2
    return samples


def parse_lines(raw: str, offset: float) -> list[dict[str, Any]]:
    """補助コマンドの出力 (1 行 1 件の JSON) を、検証して取り込む。不正な行は捨てる。"""
    rows: list[dict[str, Any]] = []
    for line in raw.splitlines():
        try:
            item = json.loads(line)
            start = float(item["start"])
            end = float(item["end"])
            text = str(item["text"]).strip()
        except (ValueError, KeyError, TypeError):
            continue
        if (
            not text
            or not (math.isfinite(start) and math.isfinite(end))
            or start < 0
            or end < start
        ):
            continue
        rows.append(
            {
                "start": f"{offset + start:.3f}",
                "end": f"{offset + end:.3f}",
                "text": text[:MAX_TEXT_CHARS],
            }
        )
        if len(rows) >= MAX_SEGMENTS:
            break
    return rows


def transcribe(
    media: Path, *, start: float | None = None, duration: float | None = None
) -> list[dict[str, Any]]:
    """動画の声を文字にして、(開始, 終了, 文字) の一覧を返す。時刻は動画の先頭からの秒。"""
    binary = find_stt()
    work = Path(tempfile.mkdtemp(prefix="fcp-assist-stt-"))  # 0700
    try:
        wav_path = work / "audio.wav"
        if _write_wav(media, wav_path, start, duration) == 0:
            raise FcpAssistError(
                "音声を読み取れませんでした (指定した区間に音声がありません)。",
                hint="start_s と duration_s が動画の長さの範囲内か確認してください。",
            )
        out_path = work / "out.jsonl"
        env = {k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG", "TMPDIR")}
        with out_path.open("wb") as out, tempfile.TemporaryFile() as err:
            try:
                proc = subprocess.run(  # noqa: S603
                    [binary, str(wav_path), "ja_JP"],
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=err,
                    env=env,
                    timeout=TIMEOUT_S,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise FcpAssistError(
                    "音声認識が時間切れになりました。",
                    hint="start_s と duration_s で区間を分けてください。",
                ) from None
            except OSError:
                raise FcpAssistError(
                    "音声認識の補助コマンドを起動できませんでした。",
                    hint=f"{ENV_VAR} のファイルを作り直してみてください。",
                ) from None
        if proc.returncode != 0:
            raise FcpAssistError(
                "音声認識に失敗しました。",
                hint="macOS 26 以降で、日本語の音声認識データが入っているか確認してください。",
            )
        if out_path.stat().st_size > MAX_OUTPUT_BYTES:
            raise FcpAssistError("音声認識の結果が大きすぎます。", hint="区間を分けてください。")
        return parse_lines(out_path.read_text("utf-8", errors="replace"), start or 0.0)
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(work)
