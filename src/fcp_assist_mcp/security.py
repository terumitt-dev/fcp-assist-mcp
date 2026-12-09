"""パス制限と安全なファイル書き込み。

入出力は環境変数 FCP_PROJECTS_DIR で指定した許可フォルダの中に限る。
許可フォルダの外は、読み書きはもちろん、存在の有無も教えない。
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

from .errors import FcpAssistError

ENV_VAR = "FCP_PROJECTS_DIR"
MAX_XML_BYTES = 50 * 1024 * 1024  # FCPXML の読み込み上限 (50 MiB)
BUNDLE_SUFFIX = ".fcpxmld"
BUNDLE_INNER = "Info.fcpxml"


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
    if resolved != root and not resolved.is_relative_to(root):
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
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".tmp-fcp-assist-", suffix=".part")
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
    """source と同じフォルダに置く出力名の候補を順に返す (stem.suffix.fcpxml, -2, -3 ...)。"""
    stem = source.name
    if source.suffix.lower() in (".fcpxml", BUNDLE_SUFFIX):
        stem = source.stem
    parent = source.parent
    candidates = [parent / f"{stem}.{suffix}.fcpxml"]
    candidates += [parent / f"{stem}.{suffix}-{n}.fcpxml" for n in range(2, 100)]
    return candidates
