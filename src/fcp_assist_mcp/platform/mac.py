"""Mac 専用の処理: 起動中の Final Cut Pro (FCP) に FCPXML を取り込ませる (Live Mode)。

FCP には、FCPXML を開かせると取り込む動きがある (Finder でダブルクリックしたときと同じ)。
ここでは macOS の open コマンドで、ファイルを FCP に渡すだけにする。

- open にはシェルを通さず、引数のリストで渡す。
- FCP の画面の自動操作はしない (要件定義のスコープ外)。取り込みの確認は FCP の画面で人が行う。
- open は FCP にファイルを渡した時点で戻るので、取り込みが終わったかどうかは分からない。
"""

from __future__ import annotations

import subprocess  # noqa: S404  (シェルを通さず、決まったコマンドだけを実行する)
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..errors import FcpAssistError

APP_NAME = "Final Cut Pro"
OPEN_COMMAND = "/usr/bin/open"
TIMEOUT_S = 60  # FCP の起動に時間がかかっても待つ上限

Runner = Callable[..., Any]


def is_mac() -> bool:
    return sys.platform == "darwin"


def open_in_fcp(target: Path, *, runner: Runner | None = None) -> None:
    """target (.fcpxml か .fcpxmld) を FCP に渡す。FCP が起動していなければ起動する。"""
    run = runner or subprocess.run
    if not is_mac():
        raise FcpAssistError(
            "FCP への取り込みは Mac 専用です。",
            hint="Final Cut Pro の入った Mac で、このサーバを起動してください。",
        )
    if not target.is_absolute():
        # 先頭が "-" のパスを open がオプションと取り違えないよう、絶対パスだけを渡す
        raise FcpAssistError("内部エラー: 取り込むファイルのパスが絶対パスではありません。")
    try:
        done = run(
            [OPEN_COMMAND, "-a", APP_NAME, str(target)],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        raise FcpAssistError(
            f"macOS の open コマンド ({OPEN_COMMAND}) が見つかりません。",
            hint="macOS の標準の環境で実行してください。",
        ) from None
    except subprocess.TimeoutExpired:
        raise FcpAssistError(
            f"Final Cut Pro が {TIMEOUT_S} 秒以内に応答しませんでした。",
            hint="FCP を先に起動しておいてから、もう一度試してください。",
        ) from None
    if done.returncode != 0:
        detail = (done.stderr or "").strip()
        if "Unable to find application" in detail or "can't find application" in detail.lower():
            raise FcpAssistError(
                "Final Cut Pro が見つかりません。",
                hint="Final Cut Pro が「アプリケーション」フォルダに入っているか確認してください。",
            )
        raise FcpAssistError(
            f"Final Cut Pro にファイルを渡せませんでした (open の終了コード {done.returncode})。",
            hint="FCP を起動した状態で、もう一度試してください。",
        )
