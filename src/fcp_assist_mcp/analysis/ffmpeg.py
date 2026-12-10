"""ffmpeg を安全に呼んで、音声を PCM で少しずつ受け取る。

- シェルを通さず、引数は配列で渡す。
- 入力に使えるプロトコルを file だけにする (再生リスト等に書かれた外部 URL を読みに行かせない)。
- 入力の形式 (demuxer) を拡張子から決めて固定する。中身から推測させると、他のファイルを読みに行く
  再生リストや concat として扱われ、許可フォルダの外を読まれてしまう。
- 長い素材でも全体をメモリに載せず、チャンクごとに処理する。
- 期限 (既定 30 分) が来たら、見張り役が ffmpeg を終了させる (出力せずに止まっても効く)。
"""

from __future__ import annotations

import os
import shutil
import subprocess  # noqa: S404
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

from ..errors import FcpAssistError
from ..security import MEDIA_DEMUXERS

SAMPLE_RATE = 16000
ENV_VAR = "FCP_FFMPEG"
# MCP クライアントから起動されると PATH に Homebrew が含まれないことがあるため、よくある場所も探す
_COMMON_LOCATIONS = ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg")
CHUNK_BYTES = 1 << 20  # 1 MiB (約 32 秒分の 16kHz モノラル 16bit)
DEFAULT_TIMEOUT_S = 1800.0


def find_ffmpeg() -> str:
    """ffmpeg の実行ファイルのパスを返す。"""
    configured = os.environ.get(ENV_VAR)
    if configured:
        path = Path(configured)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise FcpAssistError(
            f"{ENV_VAR} で指定された ffmpeg が見つからないか、実行できません。",
            hint="ffmpeg のフルパスを確認してください (`which ffmpeg` で調べられます)。",
        )
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in _COMMON_LOCATIONS:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise FcpAssistError(
        "ffmpeg が見つかりません。",
        hint=f"`brew install ffmpeg` で入れるか、{ENV_VAR} にフルパスを設定してください。",
    )


def stream_pcm(
    media: Path,
    *,
    start: float | None = None,
    duration: float | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> Iterator[bytes]:
    """media の最初の音声を、16kHz・モノラル・16bit (リトルエンディアン) で順に返す。

    start / duration (秒) で区間だけを処理できる。音声が無い、読めない、時間切れのときは
    FcpAssistError。
    """
    demuxer = MEDIA_DEMUXERS.get(media.suffix.lower())
    if demuxer is None:
        raise FcpAssistError(
            f"対応していないファイル形式です ({media.suffix or '拡張子なし'})。",
            hint="mov / mp4 / m4v / mkv / wav など、動画か音声のファイルを指定してください。",
        )
    cmd = [
        find_ffmpeg(),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
    ]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    # -f で入力の形式を固定する (中身から推測させない)。
    cmd += [
        "-f",
        demuxer,
        "-i",
        str(media),
        "-map",
        "0:a:0",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "s16le",
        "pipe:1",
    ]
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(  # noqa: S603
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err
        )
        # 見張り役: 期限が来たら ffmpeg を終了させる。ffmpeg が出力せずに止まっても、
        # 読み取り (read) が終了で戻るので、確実に時間切れにできる。
        timed_out = threading.Event()

        def _expire() -> None:
            timed_out.set()
            proc.kill()

        watchdog = threading.Timer(timeout_s, _expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            stdout = proc.stdout
            if stdout is None:  # PIPE を指定しているので起きないが、型のために確認する
                raise FcpAssistError("ffmpeg の出力を受け取れませんでした。")
            while True:
                chunk = stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk
            code = proc.wait()
        finally:
            watchdog.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
        if timed_out.is_set():
            raise FcpAssistError(
                "音声の読み込みが時間切れになりました。",
                hint="start_s と duration_s で区間を分けて分析してください。",
            )
        if code != 0:
            err.seek(0)
            detail = err.read().decode("utf-8", "replace")
            if "matches no streams" in detail or "does not contain any stream" in detail:
                raise FcpAssistError(
                    "この動画には音声がありません。",
                    hint="音声が入っている動画を指定してください。",
                )
            raise FcpAssistError(
                "ffmpeg が音声を読み込めませんでした。",
                hint="ファイルが壊れていないか、ffmpeg で再生できる形式か確認してください。",
            )
