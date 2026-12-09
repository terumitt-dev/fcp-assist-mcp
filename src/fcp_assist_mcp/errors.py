"""利用者に見せてよいエラー。原因と次の手がかり (hint) を必ず持つ。"""

from __future__ import annotations


class FcpAssistError(Exception):
    """想定内のエラー。message は原因、hint は次の手がかり。"""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def __str__(self) -> str:
        if self.hint:
            return f"{self.message} (対処: {self.hint})"
        return self.message
