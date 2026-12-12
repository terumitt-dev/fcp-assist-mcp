"""画面に依存しない、アプリの判断 (ドロップされたファイルの仕分けと、作業フォルダ)。

画面を出さずにテストできるよう、Qt は import しない。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .. import security
from ..errors import FcpAssistError

KIND_FCPXML = "fcpxml"
KIND_VIDEO = "video"
KIND_UNSUPPORTED = "unsupported"
PAST = "past"  # 過去の編集 (癖の学習に使う)
SOURCE = "source"  # 素材の動画 (これから編集する)


@dataclass(frozen=True)
class Dropped:
    """ドロップされた 1 つのファイルの判定結果。"""

    path: Path
    kind: str
    reason: str = ""  # 受け付けなかった理由 (利用者に見せる)

    @property
    def accepted(self) -> bool:
        return self.kind != KIND_UNSUPPORTED


def validate_workspace(folder: Path) -> Path:
    """利用者が選んだ保存先を検査して、実体のパスを返す。無ければ (選ばれた場所に) 作る。

    結果の書き込み先になるので、ルートやホームフォルダそのものは選べない。
    """
    try:
        target = folder.expanduser().resolve()
    except (OSError, RuntimeError):
        raise FcpAssistError("保存先のパスを解決できませんでした。") from None
    if target.parent == target or target == Path.home().resolve():
        raise FcpAssistError(
            "この場所は保存先にできません。",
            hint="ルートやホームフォルダではなく、専用のフォルダを選んでください。",
        )
    try:
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise FcpAssistError(
            "保存先のフォルダを作れませんでした。",
            hint="別の場所を選ぶか、書き込み権限を確認してください。",
        ) from None
    if not target.is_dir() or not os.access(target, os.W_OK | os.X_OK):
        raise FcpAssistError(
            "保存先に書き込めません。", hint="書き込める別のフォルダを選んでください。"
        )
    return target


def apply_workspace(folder: Path) -> Path:
    """保存先を検査して、このプロセスの許可フォルダ (FCP_PROJECTS_DIR) にする。"""
    target = validate_workspace(folder)
    os.environ[security.ENV_VAR] = str(target)
    return target


def resolve_workspace(saved: str | None) -> Path | None:
    """起動時の保存先を決める。環境変数 > 前回選んだ場所。どちらも無い (使えない) なら None。

    None のときは、画面が利用者に選んでもらう。黙って既定のフォルダを作ることはしない。
    """
    configured = os.environ.get(security.ENV_VAR)
    for candidate in (configured, saved):
        if candidate:
            try:
                return apply_workspace(Path(candidate))
            except FcpAssistError:
                continue
    return None


def classify(path: Path) -> Dropped:
    """ドロップされたものが、FCPXML か動画か、受け付けないものかを判定する。

    シンボリックリンクは、リンクの名前ではなく、指している実体で判定する
    (許可を付けるのも実体なので、判定と許可を食い違わせない)。
    """
    shown = path  # 画面に出すのは、ドロップされた名前のまま
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return Dropped(shown, KIND_UNSUPPORTED, "ファイルが見つかりません。")
    suffix = path.suffix.lower()
    if path.is_dir():
        if suffix == security.BUNDLE_SUFFIX:
            return Dropped(shown, KIND_FCPXML)
        return Dropped(
            shown, KIND_UNSUPPORTED, "フォルダは受け付けません。ファイルを選んでください。"
        )
    if suffix == ".fcpxml":
        return Dropped(shown, KIND_FCPXML)
    if suffix in security.ALLOWED_MEDIA_SUFFIXES:
        return Dropped(shown, KIND_VIDEO)
    return Dropped(shown, KIND_UNSUPPORTED, f"対応していない形式です ({suffix or '拡張子なし'})。")


def accept(paths: list[Path], role: str) -> list[Dropped]:
    """ドロップされたファイルを仕分けて、受け付けたものだけを読み取り許可にする。

    role が PAST なら FCPXML だけ、SOURCE なら動画だけを受け付ける。
    """
    wanted = KIND_FCPXML if role == PAST else KIND_VIDEO
    results: list[Dropped] = []
    for path in paths:
        item = classify(path)
        if item.accepted and item.kind != wanted:
            label = "FCPXML" if wanted == KIND_FCPXML else "動画"
            item = Dropped(path, KIND_UNSUPPORTED, f"ここには {label} を入れてください。")
        if item.accepted:
            try:
                security.grant_file(str(path))
            except FcpAssistError as exc:
                item = Dropped(path, KIND_UNSUPPORTED, str(exc))
        results.append(item)
    return results
