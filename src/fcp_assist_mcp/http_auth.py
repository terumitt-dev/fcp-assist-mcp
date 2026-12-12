"""HTTP で起動したときの認証 (Bearer トークン)。

127.0.0.1 だけで待ち受け、Host / Origin も検査しても (ブラウザ経由の攻撃は防げる)、
この Mac で動く「ほかのプログラム」や「ほかのユーザー」からの接続は防げない。
そこで、起動のたびにランダムなトークンを作り、`Authorization: Bearer <トークン>` が付いた
リクエストだけを受け付ける。

- トークンは、環境変数 FCP_HTTP_TOKEN で指定できる。短すぎるもの・使えない文字を含むものは拒否する。
  指定が無ければ、起動のたびに新しく作り、起動時に 1 回だけ表示する。
- 比較は、時間差で推測されない方法 (hmac.compare_digest) で行う。
- 認証は、アプリ (MCP SDK の Host / Origin の検査) の外側に置く。
  認証に通らないリクエストは、アプリに渡さない。
- ASGI のミドルウェアとして書く (SSE のようなストリーミング応答を壊さないため)。
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any

from .errors import FcpAssistError

ENV_TOKEN = "FCP_HTTP_TOKEN"  # noqa: S105 (環境変数の名前であって、パスワードではない)
MIN_TOKEN_LENGTH = 24
MAX_TOKEN_LENGTH = 256
# HTTP ヘッダにそのまま書ける文字だけ (RFC 6750 の token68)
_TOKEN_CHARS = re.compile(r"[A-Za-z0-9._~+/=-]+")

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def new_token() -> str:
    """推測できないトークンを作る (256 ビットの乱数)。"""
    return secrets.token_urlsafe(32)


def token_from_env(environ: Mapping[str, str] | None = None) -> str | None:
    """環境変数のトークンを返す。指定が無ければ None。使えない値は、理由つきで拒否する。"""
    value = (os.environ if environ is None else environ).get(ENV_TOKEN)
    if value is None or value == "":
        return None
    if len(value) < MIN_TOKEN_LENGTH or len(value) > MAX_TOKEN_LENGTH:
        raise FcpAssistError(
            f"{ENV_TOKEN} の長さが範囲外です ({MIN_TOKEN_LENGTH}〜{MAX_TOKEN_LENGTH} 文字)。",
            hint=f"推測されにくい、{MIN_TOKEN_LENGTH} 文字以上のランダムな文字列にしてください。"
            f" 指定しなければ、起動のたびに自動で作ります。",
        )
    if not _TOKEN_CHARS.fullmatch(value):
        raise FcpAssistError(
            f"{ENV_TOKEN} に使えない文字が含まれています。",
            hint="英数字と . _ ~ + / = - だけで指定してください (空白や日本語は使えません)。",
        )
    return value


class BearerAuth:
    """Authorization: Bearer <トークン> が正しいリクエストだけを、内側のアプリに渡す。"""

    def __init__(self, app: ASGIApp, token: str) -> None:
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError("トークンが短すぎます")
        self._app = app
        self._token = token.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "lifespan":  # アプリの起動・終了の通知は、そのまま渡す
            await self._app(scope, receive, send)
            return
        if kind == "http" and self._authorized(scope):
            await self._app(scope, receive, send)
            return
        if kind == "websocket":  # このサーバは WebSocket を使わない
            await send({"type": "websocket.close", "code": 1008})
            return
        await self._unauthorized(send)

    def _authorized(self, scope: Scope) -> bool:
        provided: bytes | None = None
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                provided = value  # 複数あれば、最初のものだけを見る
                break
        if provided is None:
            return False
        scheme, _, credentials = provided.partition(b" ")
        if scheme.lower() != b"bearer":
            return False
        return hmac.compare_digest(credentials.strip(), self._token)

    @staticmethod
    async def _unauthorized(send: Send) -> None:
        body = b'{"error":"unauthorized"}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b"Bearer"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
