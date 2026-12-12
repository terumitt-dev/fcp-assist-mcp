"""ffmpeg を安全に呼んで、音声 (PCM) や映像 (グレースケールの生データ、静止画) を受け取る。

- シェルを通さず、引数は配列で渡す。
- 入力に使えるプロトコルを file だけにする (再生リスト等に書かれた外部 URL を読みに行かせない)。
- 入力の形式 (demuxer) を拡張子から決めて固定する。中身から推測させると、他のファイルを読みに行く
  再生リストや concat として扱われ、許可フォルダの外を読まれてしまう。
- 長い素材でも全体をメモリに載せず、チャンクごとに処理する。
- ffmpeg にはファイルを書かせない (出力は常に標準出力)。ファイルへの保存は、呼び出し側が
  security.write_new_file で新規作成だけを行う。
- 期限 (既定 30 分) が来たら、見張り役が ffmpeg を終了させる (出力せずに止まっても効く)。
"""

from __future__ import annotations

import contextlib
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


class _Timeout(Exception):
    """ffmpeg が期限までに終わらなかった (内部用。利用者には FcpAssistError で伝える)。"""


class _Failed(Exception):
    """ffmpeg が失敗した (内部用)。detail は ffmpeg のエラー出力で、利用者には返さない。"""

    def __init__(self, detail: str) -> None:
        super().__init__("ffmpeg failed")
        self.detail = detail


def _no_stream(detail: str) -> bool:
    return "matches no streams" in detail or "does not contain any stream" in detail


def _input_args(media: Path, start: float | None, duration: float | None) -> list[str]:
    """入力側の引数。形式 (demuxer) は拡張子から決めて固定し、プロトコルは file だけにする。"""
    demuxer = MEDIA_DEMUXERS.get(media.suffix.lower())
    if demuxer is None:
        raise FcpAssistError(
            f"対応していないファイル形式です ({media.suffix or '拡張子なし'})。",
            hint="mov / mp4 / m4v / mkv / wav など、動画か音声のファイルを指定してください。",
        )
    args = [
        find_ffmpeg(),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
    ]
    if start:
        args += ["-ss", f"{start:.3f}"]
    if duration:
        args += ["-t", f"{duration:.3f}"]
    # -f で入力の形式を固定する (中身から推測させない)。
    args += ["-f", demuxer, "-i", str(media)]
    return args


def _run_streaming(cmd: list[str], *, timeout_s: float, chunk_bytes: int) -> Iterator[bytes]:
    """cmd を実行し、標準出力を chunk_bytes ずつ返す。時間切れは _Timeout、失敗は _Failed。"""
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
                chunk = stdout.read(chunk_bytes)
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
            raise _Timeout
        if code != 0:
            err.seek(0)
            raise _Failed(err.read().decode("utf-8", "replace"))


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
    cmd = _input_args(media, start, duration) + [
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
    try:
        yield from _run_streaming(cmd, timeout_s=timeout_s, chunk_bytes=CHUNK_BYTES)
    except _Timeout:
        raise FcpAssistError(
            "音声の読み込みが時間切れになりました。",
            hint="start_s と duration_s で区間を分けて分析してください。",
        ) from None
    except _Failed as exc:
        if _no_stream(exc.detail):
            raise FcpAssistError(
                "この動画には音声がありません。",
                hint="音声が入っている動画を指定してください。",
            ) from None
        raise FcpAssistError(
            "ffmpeg が音声を読み込めませんでした。",
            hint="ファイルが壊れていないか、ffmpeg で再生できる形式か確認してください。",
        ) from None


def _no_video_error() -> FcpAssistError:
    return FcpAssistError(
        "このファイルには映像がありません。",
        hint="映像が入っている動画 (mov / mp4 など) を指定してください。",
    )


def stream_gray_frames(
    media: Path,
    *,
    fps: float,
    width: int,
    height: int,
    start: float | None = None,
    duration: float | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> Iterator[bytes]:
    """media の最初の映像を、fps 枚/秒・width x height・8bit グレースケールの生データで順に返す。

    フレームの境目はチャンクの境目と一致しないので、呼び出し側で width*height バイトずつに区切る。
    縦横比は保たない (動きの量を見るだけなので、形の歪みは問題にならない)。
    """
    cmd = _input_args(media, start, duration) + [
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        f"fps={fps:g},scale={width}:{height},format=gray",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    try:
        yield from _run_streaming(cmd, timeout_s=timeout_s, chunk_bytes=CHUNK_BYTES)
    except _Timeout:
        raise FcpAssistError(
            "映像の読み込みが時間切れになりました。",
            hint="start_s と duration_s で区間を分けて分析してください。",
        ) from None
    except _Failed as exc:
        if _no_stream(exc.detail):
            raise _no_video_error() from None
        raise FcpAssistError(
            "ffmpeg が映像を読み込めませんでした。",
            hint="ファイルが壊れていないか、ffmpeg で再生できる形式か確認してください。",
        ) from None


MAX_FRAME_BYTES = 20 * 1024 * 1024
FRAME_TIMEOUT_S = 60.0


def grab_frame(
    media: Path, at: float, *, width: int, timeout_s: float = FRAME_TIMEOUT_S
) -> tuple[bytes, str] | None:
    """media の at 秒の位置の 1 枚を、横幅 width 以下の画像にして返す。(画像のバイト列, 形式)。

    まず JPEG で作り、この ffmpeg で JPEG を作れなかったときだけ PNG にする。
    at が動画の長さを超えているなど、その位置に画像が無いときは None。
    """
    scale = f"scale='min({width},iw)':-2"
    attempts = (
        ("jpeg", [scale + ",format=yuvj420p", "-c:v", "mjpeg", "-q:v", "3"]),
        ("png", [scale, "-c:v", "png"]),
    )
    for fmt, (vf, *codec) in attempts:
        cmd = _input_args(media, at, None) + [
            "-map",
            "0:v:0",
            "-an",
            "-sn",
            "-dn",
            "-frames:v",
            "1",
            "-vf",
            vf,
            *codec,
            "-f",
            "image2pipe",
            "pipe:1",
        ]
        data = bytearray()
        # 途中で止めるとき (画像が大きすぎるなど) に、ffmpeg をすぐ終わらせるため、
        # closing で読み取り側を必ず閉じる (閉じると _run_streaming の後始末が走る)。
        try:
            with contextlib.closing(
                _run_streaming(cmd, timeout_s=timeout_s, chunk_bytes=CHUNK_BYTES)
            ) as chunks:
                for chunk in chunks:
                    data += chunk
                    if len(data) > MAX_FRAME_BYTES:
                        raise FcpAssistError(
                            "画像が大きすぎます。", hint="width を小さくしてください。"
                        )
        except _Timeout:
            raise FcpAssistError(
                "画像の取り出しが時間切れになりました。",
                hint="ファイルが大きすぎないか、外付けドライブの接続を確認してください。",
            ) from None
        except _Failed as exc:
            if _no_stream(exc.detail):
                raise _no_video_error() from None
            if fmt == "jpeg":
                continue  # この ffmpeg で JPEG を作れないときは PNG で試す
            raise FcpAssistError(
                "ffmpeg が画像を取り出せませんでした。",
                hint="ファイルが壊れていないか、ffmpeg で再生できる形式か確認してください。",
            ) from None
        return (bytes(data), fmt) if data else None
    return None  # pragma: no cover (PNG の試行は必ず return か raise で終わる)


METADATA_TIMEOUT_S = 60.0
MAX_METADATA_BYTES = 256 * 1024


def read_creation_time(media: Path) -> str | None:
    """動画に記録されている撮影 (作成) 日時を、ISO 形式の文字列で返す。無ければ None。"""
    cmd = _input_args(media, None, None) + ["-map_metadata", "0", "-f", "ffmetadata", "pipe:1"]
    data = bytearray()
    try:
        with contextlib.closing(
            _run_streaming(cmd, timeout_s=METADATA_TIMEOUT_S, chunk_bytes=CHUNK_BYTES)
        ) as chunks:
            for chunk in chunks:
                data += chunk
                if len(data) > MAX_METADATA_BYTES:
                    return None
    except (_Timeout, _Failed):
        return None
    for line in data.decode("utf-8", "replace").splitlines():
        key, _, value = line.partition("=")
        if key.strip().lower() == "creation_time" and value.strip():
            return value.strip()[:40]
    return None
