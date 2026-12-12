"""画面に依存しない、アプリの判断 (ドロップされたファイルの仕分けと、作業フォルダ)。

画面を出さずにテストできるよう、Qt は import しない。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .. import security
from ..errors import FcpAssistError

WORKSPACE_NAME = "ScissAIhands"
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


def default_workspace() -> Path:
    """作業フォルダ (結果の保存先)。環境変数があればそれ、無ければホームの ScissAIhands。"""
    configured = os.environ.get(security.ENV_VAR)
    folder = Path(configured).expanduser() if configured else Path.home() / WORKSPACE_NAME
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def prepare_workspace() -> Path:
    """作業フォルダを用意して、このプロセスの許可フォルダ (FCP_PROJECTS_DIR) にする。"""
    folder = default_workspace()
    os.environ[security.ENV_VAR] = str(folder)
    return folder.resolve()


def classify(path: Path) -> Dropped:
    """ドロップされたものが、FCPXML か動画か、受け付けないものかを判定する。"""
    suffix = path.suffix.lower()
    if path.is_dir():
        if suffix == security.BUNDLE_SUFFIX:
            return Dropped(path, KIND_FCPXML)
        return Dropped(
            path, KIND_UNSUPPORTED, "フォルダは受け付けません。ファイルを選んでください。"
        )
    if suffix == ".fcpxml":
        return Dropped(path, KIND_FCPXML)
    if suffix in security.ALLOWED_MEDIA_SUFFIXES:
        return Dropped(path, KIND_VIDEO)
    return Dropped(path, KIND_UNSUPPORTED, f"対応していない形式です ({suffix or '拡張子なし'})。")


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
