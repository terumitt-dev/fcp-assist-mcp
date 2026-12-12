"""見た目の設定。色・文字・余白をここに集め、画面のコードには直接書かない。

あとから見た目を作り込むときは、この表と stylesheet() だけを変えればよい。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    background: str
    surface: str  # カードなどの面
    surface_hover: str
    border: str
    text: str
    text_muted: str
    accent: str  # 主な操作
    accent_text: str
    accent_hover: str
    danger: str
    ok: str


DARK = Palette(
    background="#14161a",
    surface="#1c1f25",
    surface_hover="#242830",
    border="#2d323b",
    text="#e8eaed",
    text_muted="#9aa3b2",
    accent="#6c8cff",
    accent_text="#0b1020",
    accent_hover="#869fff",
    danger="#ff6b6b",
    ok="#4cc38a",
)

LIGHT = Palette(
    background="#f5f6f8",
    surface="#ffffff",
    surface_hover="#eef0f4",
    border="#d9dde4",
    text="#1b1e24",
    text_muted="#5f6877",
    accent="#3d5afe",
    accent_text="#ffffff",
    accent_hover="#2f49d6",
    danger="#d33f3f",
    ok="#1f9d63",
)

RADIUS = 12
SPACING = 16
FONT_SIZE = 14


def palette_for(dark: bool) -> Palette:
    return DARK if dark else LIGHT


def stylesheet(p: Palette) -> str:
    """Qt の見た目 (QSS)。objectName で対象を決める。"""
    return f"""
QWidget {{ background: {p.background}; color: {p.text}; font-size: {FONT_SIZE}px; }}
QLabel#title {{ font-size: 26px; font-weight: 700; }}
QLabel#subtitle, QLabel#hint, QLabel#muted {{ color: {p.text_muted}; }}
QLabel#heading {{ font-size: 16px; font-weight: 600; }}
QFrame#card {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: {RADIUS}px; }}
QFrame#card QLabel {{ background: transparent; }}
QFrame#dropzone {{ background: {p.surface}; border: 2px dashed {p.border};
                   border-radius: {RADIUS}px; }}
QFrame#dropzone[hover="true"] {{ border-color: {p.accent}; background: {p.surface_hover}; }}
QFrame#dropzone QLabel {{ background: transparent; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{ padding: 6px 4px; border-radius: 6px; }}
QPushButton {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 8px;
               padding: 9px 18px; }}
QPushButton:hover {{ background: {p.surface_hover}; }}
QPushButton#primary {{ background: {p.accent}; color: {p.accent_text}; border: none;
                        font-weight: 600; }}
QPushButton#primary:hover {{ background: {p.accent_hover}; }}
QPushButton:disabled {{ color: {p.text_muted}; background: {p.surface}; border-color: {p.border}; }}
QPushButton#primary:disabled {{ background: {p.border}; color: {p.text_muted}; }}
QTextEdit {{ background: {p.surface}; border: 1px solid {p.border}; border-radius: 8px;
             padding: 8px; }}
"""
