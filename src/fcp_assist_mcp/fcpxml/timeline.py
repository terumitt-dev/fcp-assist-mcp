"""タイムライン (プロジェクトのシーケンス) の構造を扱う。"""

from __future__ import annotations

import xml.etree.ElementTree as ET  # noqa: S405
from dataclasses import dataclass
from fractions import Fraction

from ..errors import FcpAssistError
from .timecode import parse_time, raw_denominator

# spine の直下に置かれるクリップ類。マーカーを持てるもの。
MARKABLE_TAGS = frozenset(
    {"asset-clip", "clip", "video", "audio", "title", "ref-clip", "mc-clip", "sync-clip", "gap"}
)
# マーカーの置き場所の判定用 (FCPXML の DTD の並び順に基づく)
MARKER_TAGS = frozenset(
    {"marker", "chapter-marker", "rating", "keyword", "analysis-marker", "hidden-clip-marker"}
)
AFTER_MARKER_TAGS = frozenset(
    {
        "audio-channel-source",
        "audio-role-source",
        "sync-source",
        "filter-video",
        "filter-video-mask",
        "filter-audio",
        "metadata",
        "reserved",
    }
)


@dataclass(frozen=True)
class SequenceInfo:
    project_name: str
    element: ET.Element
    spine: ET.Element
    frame_duration: Fraction
    timebase: int  # 時刻を書くときの分母 (frameDuration の約分前の分母。例: 3000)
    tc_start: Fraction
    duration: Fraction


def _formats(root: ET.Element) -> dict[str, ET.Element]:
    resources = root.find("resources")
    if resources is None:
        return {}
    return {f.get("id", ""): f for f in resources.findall("format")}


def list_sequences(root: ET.Element) -> list[SequenceInfo]:
    """全プロジェクトのシーケンスを返す。"""
    formats = _formats(root)
    result: list[SequenceInfo] = []
    for project in root.iter("project"):
        sequence = project.find("sequence")
        if sequence is None:
            continue
        spine = sequence.find("spine")
        if spine is None:
            continue
        fmt = formats.get(sequence.get("format", ""))
        frame_text = fmt.get("frameDuration") if fmt is not None else None
        if not frame_text:
            raise FcpAssistError(
                f"プロジェクト「{project.get('name', '')}」のフレーム長が分かりません。",
                hint="フォーマット (format の frameDuration) が書かれた FCPXML が必要です。",
            )
        result.append(
            SequenceInfo(
                project_name=project.get("name", ""),
                element=sequence,
                spine=spine,
                frame_duration=parse_time(frame_text),
                timebase=raw_denominator(frame_text) or parse_time(frame_text).denominator,
                tc_start=parse_time(sequence.get("tcStart", "0s")),
                duration=parse_time(sequence.get("duration", "0s")),
            )
        )
    return result


def pick_sequence(root: ET.Element, project_name: str | None) -> SequenceInfo:
    """対象のシーケンスを 1 つ選ぶ。"""
    sequences = list_sequences(root)
    if not sequences:
        raise FcpAssistError(
            "プロジェクト (タイムライン) が見つかりません。",
            hint="イベントのクリップだけでなく、プロジェクトを書き出した FCPXML が必要です。",
        )
    if project_name is None:
        if len(sequences) == 1:
            return sequences[0]
        names = "、".join(f"「{s.project_name}」" for s in sequences)
        raise FcpAssistError(
            f"プロジェクトが複数あります: {names}",
            hint="project 引数でプロジェクト名を指定してください。",
        )
    matches = [s for s in sequences if s.project_name == project_name]
    if not matches:
        names = "、".join(f"「{s.project_name}」" for s in sequences)
        raise FcpAssistError(
            f"プロジェクト「{project_name}」が見つかりません。存在するのは: {names}",
            hint="名前を完全一致で指定してください。",
        )
    if len(matches) > 1:
        raise FcpAssistError(f"同じ名前のプロジェクトが複数あります: 「{project_name}」")
    return matches[0]


def has_time_remap(item: ET.Element) -> bool:
    """速度変更 (timeMap) や conform-rate を持つか。時間の対応が単純でなくなる。"""
    return item.find("timeMap") is not None or item.find("conform-rate") is not None


def insert_marker(parent: ET.Element, marker: ET.Element) -> None:
    """DTD の要素の並び順を守って、parent にマーカーを入れる。

    既存のマーカー類があればその直後、なければ「マーカーより後ろに来る要素」の手前、
    それもなければ末尾に入れる。
    """
    children = list(parent)
    index = len(children)
    last_marker = max((i for i, c in enumerate(children) if c.tag in MARKER_TAGS), default=None)
    if last_marker is not None:
        index = last_marker + 1
    else:
        for i, child in enumerate(children):
            if child.tag in AFTER_MARKER_TAGS:
                index = i
                break
    # 見た目の整形 (XML としての意味は変わらない): 兄弟と同じ字下げにそろえる。
    # 各要素の tail は「次の要素の前の空白」、最後の要素の tail は親の閉じタグ前の空白。
    if children:
        if index == 0:
            marker.tail = parent.text
        elif index == len(children):
            marker.tail = children[-1].tail
            children[-1].tail = parent.text
        else:
            marker.tail = children[index - 1].tail
    parent.insert(index, marker)
