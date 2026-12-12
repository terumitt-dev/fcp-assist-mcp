"""FCPXML の読み込みと書き出し (OS 非依存)。

- 読み込みは defusedxml を使い、外部実体参照などを無効にする。
- 書き出しは新しいバイト列を返すだけ。ファイルへの保存は security.write_new_file が行う。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET  # noqa: S405  (構築と書き出し専用。解析には使わない)
from dataclasses import dataclass
from pathlib import Path

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import parse as safe_parse

from ..errors import FcpAssistError

XML_HEADER = b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n'


@dataclass
class FcpxmlDocument:
    root: ET.Element
    version: str


def load(path: Path) -> FcpxmlDocument:
    """FCPXML を安全に読み込む。"""
    try:
        tree = safe_parse(path, forbid_dtd=False, forbid_entities=True, forbid_external=True)
    except DefusedXmlException:
        raise FcpAssistError(
            "危険な XML の記述 (外部実体参照など) が含まれているため読み込みません。",
            hint="FCP から書き出した FCPXML か確認してください。",
        ) from None
    except ET.ParseError as exc:
        raise FcpAssistError(
            f"XML として読み込めません ({exc})。",
            hint="ファイルが壊れていないか、FCP から書き出し直してみてください。",
        ) from None
    root = tree.getroot()
    if root is None or root.tag != "fcpxml":
        raise FcpAssistError(
            "FCPXML ではないようです (ルート要素が fcpxml ではありません)。",
            hint="FCP の「ファイル → XMLを書き出す」で作ったファイルを指定してください。",
        )
    version = root.get("version")
    if not version:
        raise FcpAssistError("FCPXML のバージョンが書かれていません。")
    return FcpxmlDocument(root=root, version=version)


def dump(doc: FcpxmlDocument) -> bytes:
    """FCPXML のバイト列にする (XML 宣言と DOCTYPE 付き)。"""
    return XML_HEADER + ET.tostring(doc.root, encoding="utf-8")
