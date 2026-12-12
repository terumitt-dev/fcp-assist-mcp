"""パス制限と安全なファイル書き込み。

入出力は環境変数 FCP_PROJECTS_DIR で指定した許可フォルダの中に限る。
許可フォルダの外は、読み書きはもちろん、存在の有無も教えない。
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
from pathlib import Path

from .errors import FcpAssistError

ENV_VAR = "FCP_PROJECTS_DIR"
MAX_XML_BYTES = 50 * 1024 * 1024  # FCPXML の読み込み上限 (50 MiB)
BUNDLE_SUFFIX = ".fcpxmld"
BUNDLE_INNER = "Info.fcpxml"


# --- 画面アプリで、利用者がドロップして選んだファイル (読み取りだけ・そのファイルだけ) -----------
# MCP / コマンドでは使わない (環境変数の許可フォルダだけ)。アプリが、ドロップされたファイルを
# 1 つずつここに登録する。フォルダごとは許可しない (同じ場所の他のファイルは読めない)。
# 書き込みは常に許可フォルダ (FCP_PROJECTS_DIR) の中だけ。
_GRANTED: set[Path] = set()
_GRANTED_LOCK = threading.Lock()  # 画面 (登録) と、別スレッドの解析 (参照) が同時に触る


def grant_file(path_text: str) -> Path:
    """利用者が選んだ 1 つのファイル (か .fcpxmld パッケージ) を、読み取りだけ許可する。"""
    if not isinstance(path_text, str) or not path_text.strip() or "\x00" in path_text:
        raise FcpAssistError("パスが不正です。")
    try:
        resolved = Path(path_text).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise FcpAssistError(
            "選んだファイルが見つかりません。",
            hint="ファイルが移動・削除されていないか確認してください。",
        ) from None
    if resolved.is_dir() and resolved.suffix.lower() != BUNDLE_SUFFIX:
        raise FcpAssistError(
            "フォルダは選べません。", hint=f"ファイル、または {BUNDLE_SUFFIX} を選んでください。"
        )
    with _GRANTED_LOCK:
        _GRANTED.add(resolved)
    return resolved


def revoke_all_grants() -> None:
    with _GRANTED_LOCK:
        _GRANTED.clear()


def _granted_snapshot() -> tuple[Path, ...]:
    with _GRANTED_LOCK:
        return tuple(_GRANTED)


def _granted(resolved: Path) -> bool:
    """resolved が、選ばれたファイルそのもの (パッケージなら、その中) か。"""
    return any(
        resolved == g or (g.is_dir() and resolved.is_relative_to(g)) for g in _granted_snapshot()
    )


def allowed_root() -> Path:
    """許可フォルダを返す。未設定なら使わせない (既定のフォルダは持たない)。"""
    raw = os.environ.get(ENV_VAR)
    if not raw:
        raise FcpAssistError(
            f"環境変数 {ENV_VAR} が設定されていません。",
            hint=f"FCPXML を置くフォルダを {ENV_VAR} に設定してからサーバを起動してください。",
        )
    try:
        root = Path(raw).expanduser().resolve(strict=True)
    except OSError:
        raise FcpAssistError(
            f"{ENV_VAR} で指定されたフォルダが見つかりません。",
            hint="フォルダが存在するか、パスの綴りを確認してください。",
        ) from None
    if not root.is_dir():
        raise FcpAssistError(
            f"{ENV_VAR} はフォルダを指す必要があります。",
            hint="ファイルではなくフォルダのパスを指定してください。",
        )
    return root


def _outside_error() -> FcpAssistError:
    return FcpAssistError(
        f"指定されたパスは許可フォルダ ({ENV_VAR}) の外か、見つかりません。",
        hint=f"{ENV_VAR} の中にあるファイルを、そこからの相対パスで指定してください。",
    )


def resolve_inside(path_text: str, root: Path) -> Path:
    """path_text を許可フォルダ内の実在するパスに解決する。

    シンボリックリンクと `..` は解決してから判定する。
    外側のパスと存在しないパスは、同じエラーにして存在の有無を漏らさない。
    """
    if not isinstance(path_text, str) or not path_text.strip():
        raise FcpAssistError("パスが空です。", hint="FCPXML のパスを指定してください。")
    if "\x00" in path_text:
        raise FcpAssistError("パスに使えない文字が含まれています。")
    candidate = Path(path_text).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError):
        raise _outside_error() from None
    if resolved != root and not resolved.is_relative_to(root) and not _granted(resolved):
        raise _outside_error()
    if not resolved.exists():
        raise _outside_error()
    return resolved


def resolve_fcpxml_file(path_text: str, root: Path) -> tuple[Path, Path]:
    """FCPXML ファイルを解決し、(読み込む実ファイル, 出力先フォルダの基準となる元パス) を返す。

    `.fcpxmld` (パッケージ) が渡された場合は、中の Info.fcpxml を読む。
    パッケージの中身が許可フォルダの外を指すシンボリックリンクでも、ここで弾く。
    """
    resolved = resolve_inside(path_text, root)
    source = resolved
    if resolved.is_dir():
        if resolved.suffix.lower() != BUNDLE_SUFFIX:
            raise FcpAssistError(
                "フォルダが指定されました。",
                hint=f".fcpxml ファイル、または {BUNDLE_SUFFIX} パッケージを指定してください。",
            )
        inner = resolve_inside(str(resolved / BUNDLE_INNER), root)
        resolved = inner
    if not resolved.is_file():
        raise FcpAssistError(
            "通常のファイルではありません。", hint=".fcpxml ファイルを指定してください。"
        )
    size = resolved.stat().st_size
    if size > MAX_XML_BYTES:
        raise FcpAssistError(
            f"ファイルが大きすぎます ({size // (1024 * 1024)} MiB)。"
            f"上限は {MAX_XML_BYTES // (1024 * 1024)} MiB です。",
            hint="プロジェクトを分けて書き出してください。",
        )
    return resolved, source


def rel_to_root(path: Path, root: Path) -> str:
    """利用者に返すパスは、許可フォルダからの相対にする (絶対パスを返さない)。"""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return path.name


def write_new_file(dest: Path, data: bytes, mode: int | None = None) -> None:
    """dest に新規作成で書く。既存ファイルは絶対に上書きしない (あれば FileExistsError)。

    通常は一時ファイルに書いてから os.link で配置するので、途中までしか書かれていない
    ファイルが残らない。exFAT の外付けドライブやネットワークボリュームのように
    ハードリンクが作れない場所では、排他的な新規作成 (O_EXCL) に切り替える。
    mode はファイルの権限 (省略時は一時ファイルの 0600 のまま)。
    """
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-scissaihands-", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            tmp.chmod(mode)
        try:
            os.link(tmp, dest)
        except FileExistsError:
            raise
        except OSError:
            _write_exclusive(dest, data, mode)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


def _write_exclusive(dest: Path, data: bytes, mode: int | None) -> None:
    """ハードリンクが使えない場所用。既存ファイルは上書きせず、失敗したら書きかけを消す。"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(dest, flags, 0o600 if mode is None else mode)  # 既存なら FileExistsError
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            dest.unlink()
        raise


def unique_output_path(source: Path, suffix: str) -> list[Path]:
    """出力名の候補を順に返す (stem.suffix.fcpxml, -2, -3 ...)。

    source が許可フォルダの中なら同じフォルダに置く。アプリでドロップされた、許可フォルダの
    外のファイルが source のときは、その場所には書かず、許可フォルダ (FCP_PROJECTS_DIR) に置く。
    """
    stem = source.name
    if source.suffix.lower() in (".fcpxml", BUNDLE_SUFFIX):
        stem = source.stem
    parent = source.parent
    root = allowed_root()
    if parent != root and not parent.is_relative_to(root):
        parent = root
    candidates = [parent / f"{stem}.{suffix}.fcpxml"]
    candidates += [parent / f"{stem}.{suffix}-{n}.fcpxml" for n in range(2, 100)]
    return candidates


# --- 動画・音声ファイル (読み取り専用) ---------------------------------------------------

MEDIA_ENV_VAR = "FCP_MEDIA_DIRS"
# ffmpeg に渡してよい拡張子と、その拡張子で使う入力の形式 (demuxer)。
# 形式を拡張子から決めて固定する。ffmpeg に中身から形式を推測させると、他のファイルを
# 読みに行く形式 (再生リスト、concat など) として扱われ、許可フォルダの外を読まれてしまう。
MEDIA_DEMUXERS = {
    ".mov": "mov",
    ".mp4": "mov",
    ".m4v": "mov",
    ".m4a": "mov",
    ".mkv": "matroska",
    ".webm": "matroska",
    ".avi": "avi",
    ".mts": "mpegts",
    ".m2ts": "mpegts",
    ".mxf": "mxf",
    ".wav": "wav",
    ".aif": "aiff",
    ".aiff": "aiff",
    ".mp3": "mp3",
    ".aac": "aac",
    ".flac": "flac",
}
ALLOWED_MEDIA_SUFFIXES = frozenset(MEDIA_DEMUXERS)


def media_roots() -> list[Path]:
    """動画を読んでよいフォルダの一覧。FCP_PROJECTS_DIR に加え、FCP_MEDIA_DIRS (区切りは `:`)。

    どちらも読み取りにだけ使う。動画への書き込みは、このツールには存在しない。
    """
    roots = [allowed_root()]
    for raw in os.environ.get(MEDIA_ENV_VAR, "").split(os.pathsep):
        if not raw.strip():
            continue
        try:
            root = Path(raw).expanduser().resolve(strict=True)
        except OSError:
            raise FcpAssistError(
                f"{MEDIA_ENV_VAR} に、見つからないフォルダが含まれています。",
                hint="パスの綴りと、外付けドライブが接続されているかを確認してください。",
            ) from None
        if not root.is_dir():
            raise FcpAssistError(f"{MEDIA_ENV_VAR} にはフォルダを指定してください。")
        if root not in roots:
            roots.append(root)
    return roots


def _media_outside_error() -> FcpAssistError:
    return FcpAssistError(
        f"指定された動画は、許可フォルダ ({ENV_VAR} / {MEDIA_ENV_VAR}) の外か、見つかりません。",
        hint=f"動画のあるフォルダを {MEDIA_ENV_VAR} に設定してから、サーバを起動し直してください。",
    )


def resolve_media_file(path_text: str, roots: list[Path]) -> tuple[Path, str]:
    """動画・音声ファイルを許可フォルダ内で解決する。(実ファイル, 表示用の名前) を返す。

    相対パスは、許可フォルダを順に探す。シンボリックリンクは解決してから判定する。
    """
    if not isinstance(path_text, str) or not path_text.strip():
        raise FcpAssistError("パスが空です。", hint="動画のパスを指定してください。")
    if "\x00" in path_text:
        raise FcpAssistError("パスに使えない文字が含まれています。")
    given = Path(path_text).expanduser()
    candidates = [given] if given.is_absolute() else [root / given for root in roots]
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        for root in roots:
            if (resolved == root or resolved.is_relative_to(root)) and resolved.exists():
                _check_media_file(resolved)
                return resolved, f"{root.name}/{resolved.relative_to(root)}"
        if resolved in _granted_snapshot() and resolved.exists():
            _check_media_file(resolved)
            return resolved, resolved.name
    raise _media_outside_error()


def _check_media_file(path: Path) -> None:
    if not path.is_file():
        raise FcpAssistError(
            "通常のファイルではありません。", hint="動画ファイルを指定してください。"
        )
    if path.suffix.lower() not in ALLOWED_MEDIA_SUFFIXES:
        raise FcpAssistError(
            f"対応していないファイル形式です ({path.suffix or '拡張子なし'})。",
            hint="mov / mp4 / m4v / mkv / wav など、動画か音声のファイルを指定してください。",
        )
    if path.stat().st_size == 0:
        raise FcpAssistError("ファイルが空です。")
