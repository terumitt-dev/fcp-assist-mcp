"""MCP ツールの中身。パス制限・読み込み・書き出しをここで束ねる (MCP に依存しない)。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .errors import FcpAssistError
from .fcpxml import document, markers, reader
from .fcpxml.timecode import parse_user_time
from .security import (
    allowed_root,
    rel_to_root,
    resolve_fcpxml_file,
    unique_output_path,
    write_new_file,
)


def read_timeline_file(path: str) -> dict[str, Any]:
    """FCPXML を読んで構造を返す。ファイルは変更しない。"""
    root_dir = allowed_root()
    file_path, _ = resolve_fcpxml_file(path, root_dir)
    doc = document.load(file_path)
    result = reader.read_timeline(doc.root, doc.version)
    result["file"] = rel_to_root(file_path, root_dir)
    return result


def add_markers_file(
    path: str, marker_inputs: list[dict[str, Any]], project: str | None = None
) -> dict[str, Any]:
    """FCPXML にマーカーを追加し、新しいファイルとして保存する。元のファイルは変更しない。"""
    root_dir = allowed_root()
    file_path, source = resolve_fcpxml_file(path, root_dir)

    specs: list[markers.MarkerSpec] = []
    for number, item in enumerate(marker_inputs, start=1):
        if not isinstance(item, dict):
            raise FcpAssistError(
                f"{number} 件目: マーカーの形式が不正です。",
                hint='各マーカーは {"time": ..., "label": ...} の形で指定してください。',
            )
        try:
            time = parse_user_time(item["time"])
            label = item["label"]
            duration_text = item.get("duration")
        except KeyError as exc:
            raise FcpAssistError(
                f"{number} 件目: {exc.args[0]} が指定されていません。",
                hint='各マーカーは {"time": ..., "label": ...} の形で指定してください。',
            ) from None
        duration = parse_user_time(duration_text) if duration_text is not None else None
        specs.append(markers.MarkerSpec(time=time, label=label, duration=duration))

    doc = document.load(file_path)
    placed = markers.add_markers(doc.root, specs, project)
    data = document.dump(doc)

    # 出力の権限は元ファイルに合わせる (実行権限は付けない)
    mode = file_path.stat().st_mode & 0o666
    saved: Path | None = None
    for candidate in unique_output_path(source, "markers"):
        try:
            write_new_file(candidate, data, mode)
        except FileExistsError:
            continue
        except OSError:
            raise FcpAssistError(
                "出力ファイルを保存できませんでした。",
                hint="保存先のフォルダの書き込み権限と空き容量を確認してください。",
            ) from None
        saved = candidate
        break
    if saved is None:
        raise FcpAssistError(
            "出力ファイル名の空きが見つかりません。",
            hint="フォルダ内の古い出力ファイル (*.markers*.fcpxml) を整理してください。",
        )
    return {
        "output": rel_to_root(saved, root_dir),
        "added": len(placed),
        "markers": placed,
        "note": (
            "元のファイルは変更していません。"
            "FCP で取り込む前に、プロジェクトのバックアップを取ってください。"
        ),
    }
