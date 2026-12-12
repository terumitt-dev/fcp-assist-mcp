"""タイムライン上の時刻にマーカーを追加する。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET  # noqa: S405
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from ..errors import FcpAssistError
from .timecode import format_time, format_time_on_grid, parse_time, snap_to_frame
from .timeline import (
    MARKABLE_TAGS,
    has_time_remap,
    insert_marker,
    item_duration,
    pick_sequence,
)

MAX_MARKERS_PER_CALL = 1000
MAX_LABEL_LENGTH = 200
# XML 1.0 で使えない文字 (タブ・改行は許可)。孤立サロゲートも UTF-8 にできないので弾く。
_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


@dataclass(frozen=True)
class MarkerSpec:
    """追加したいマーカー。time はタイムライン先頭からの経過時間。"""

    time: Fraction
    label: str
    duration: Fraction | None = None


def validate_label(label: str) -> str:
    if not isinstance(label, str) or not label.strip():
        raise FcpAssistError(
            "マーカーのラベルが空です。", hint="ラベルを 1 文字以上で指定してください。"
        )
    if len(label) > MAX_LABEL_LENGTH:
        raise FcpAssistError(
            f"マーカーのラベルが長すぎます ({len(label)} 文字)。",
            hint=f"{MAX_LABEL_LENGTH} 文字以内にしてください。",
        )
    if _INVALID_XML_CHARS.search(label):
        raise FcpAssistError("マーカーのラベルに使えない制御文字が含まれています。")
    return label


def add_markers(
    root: ET.Element, specs: list[MarkerSpec], project_name: str | None = None
) -> list[dict[str, Any]]:
    """root (FCPXML) にマーカーを追加し、どこに入ったかの一覧を返す。

    root は呼び出し側がメモリ上に読み込んだ複製であり、元のファイルは変更されない。
    1 つでも失敗したら例外にし、呼び出し側は何も保存しない (一部だけ入った状態を作らない)。
    """
    if not specs:
        raise FcpAssistError(
            "追加するマーカーがありません。", hint="markers を 1 件以上指定してください。"
        )
    if len(specs) > MAX_MARKERS_PER_CALL:
        raise FcpAssistError(
            f"マーカーが多すぎます ({len(specs)} 件)。",
            hint=f"1 回あたり {MAX_MARKERS_PER_CALL} 件までです。分けて実行してください。",
        )

    seq = pick_sequence(root, project_name)
    # clip_index は fcp_read_timeline の index と同じく、spine 直下での位置 (transition も数える)
    spine_children = list(seq.spine)
    items = [c for c in spine_children if c.tag != "transition"]
    grid = seq.timebase  # 出力する時刻の分母 (FCP の書き方に合わせる。例: 100/3000s の 3000)

    placed: list[dict[str, Any]] = []
    # 先に全件を検証して、入れる場所と値を確定する (途中で失敗しても元の木は触らない)
    plans: list[tuple[ET.Element, ET.Element, dict[str, Any]]] = []
    for number, spec in enumerate(specs, start=1):
        validate_label(spec.label)
        if spec.time < 0:
            raise FcpAssistError(
                f"{number} 件目: 時刻が負です。", hint="0 以上で指定してください。"
            )
        snapped = snap_to_frame(spec.time, seq.frame_duration)
        absolute = seq.tc_start + snapped
        item = _find_item(root, items, absolute)
        if item is None:
            raise FcpAssistError(
                f"{number} 件目: 時刻 {format_time(spec.time)} はタイムラインの範囲外です。",
                hint=(
                    f"範囲は 0 〜 {format_time(seq.duration)} です "
                    "(fcp_read_timeline で確認できます)。"
                ),
            )
        if item.tag not in MARKABLE_TAGS:
            raise FcpAssistError(
                f"{number} 件目: 「{item.tag}」の上にはマーカーを追加できません (未対応)。",
                hint="別の時刻を指定するか、クリップの上の時刻にしてください。",
            )
        if has_time_remap(item):
            raise FcpAssistError(
                f"{number} 件目: 速度変更されたクリップ「{item.get('name', '')}」の上です。"
                "時間の対応が単純でないため、追加しません。",
                hint="速度変更のないクリップの上の時刻を指定してください。",
            )
        offset = parse_time(item.get("offset", "0s"))
        source_start = parse_time(item.get("start", "0s"))
        marker_start = source_start + (absolute - offset)
        duration = spec.duration if spec.duration is not None else seq.frame_duration
        if duration <= 0:
            raise FcpAssistError(f"{number} 件目: マーカーの長さが 0 以下です。")
        item_end = offset + item_duration(root, item)
        if absolute + duration > item_end:
            raise FcpAssistError(
                f"{number} 件目: マーカーの長さがクリップ「{item.get('name', '')}」の終わりを"
                "超えます。",
                hint="長さを短くするか、クリップの終わりより前の時刻にしてください。",
            )
        marker = ET.Element(
            "marker",
            {
                "start": format_time_on_grid(marker_start, grid),
                "duration": format_time_on_grid(duration, grid),
                "value": spec.label,
            },
        )
        info = {
            "label": spec.label,
            "requested_time": format_time(spec.time),
            "placed_time": format_time_on_grid(snapped, grid),
            "clip_index": spine_children.index(item),
            "clip_name": item.get("name", ""),
            "clip_kind": item.tag,
            "marker_start_in_clip": format_time_on_grid(marker_start, grid),
        }
        plans.append((item, marker, info))

    for item, marker, info in plans:
        insert_marker(item, marker)
        placed.append(info)
    return placed


def _find_item(root: ET.Element, items: list[ET.Element], absolute: Fraction) -> ET.Element | None:
    for item in items:
        offset = parse_time(item.get("offset", "0s"))
        if offset > absolute:  # この要素は指定の時刻より後ろ (長さを読む必要がない)
            continue
        duration = item_duration(root, item)
        if offset <= absolute < offset + duration:
            return item
    return None
