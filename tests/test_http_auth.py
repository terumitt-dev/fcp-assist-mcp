"""HTTP の認証 (Bearer トークン) と、push_to_fcp の既定無効化。"""

from __future__ import annotations

import asyncio
import hmac
import re

import pytest
from test_live_http import _INIT, TOKEN, _post, http_server  # noqa: F401

from fcp_assist_mcp import http_auth
from fcp_assist_mcp import server as srv
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.http_auth import BearerAuth

# --- ASGI の単体テスト --------------------


class _Inner:
    """内側のアプリの代わり。呼ばれたかどうかを記録する。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, scope, receive, send):
        self.calls.append(scope["type"])
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"inner"})


def _call(app, headers, scope_type="http"):
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": scope_type, "method": "POST", "path": "/mcp", "headers": headers}
    asyncio.run(app(scope, receive, send))
    return sent


def _status(sent):
    return next(m["status"] for m in sent if m["type"] == "http.response.start")


def _auth(value: str | bytes):
    raw = value if isinstance(value, bytes) else value.encode()
    return [(b"authorization", raw)]


def test_correct_token_reaches_the_inner_app():
    inner = _Inner()
    sent = _call(BearerAuth(inner, TOKEN), _auth(f"Bearer {TOKEN}"))
    assert _status(sent) == 200 and inner.calls == ["http"]


def test_scheme_is_case_insensitive_and_surrounding_spaces_are_ignored():
    inner = _Inner()
    assert _status(_call(BearerAuth(inner, TOKEN), _auth(f"bearer {TOKEN}"))) == 200
    assert _status(_call(BearerAuth(inner, TOKEN), _auth(f"BEARER {TOKEN}  "))) == 200


@pytest.mark.parametrize(
    "headers",
    [
        [],  # ヘッダなし
        _auth("Bearer "),
        _auth("Bearer"),
        _auth(""),
        _auth(f"Bearer {TOKEN}x"),  # 1 文字多い
        _auth(f"Bearer {TOKEN[:-1]}"),  # 1 文字少ない
        _auth(f"Bearer {TOKEN.upper()}"),
        _auth(f"Basic {TOKEN}"),
        _auth(f"Token {TOKEN}"),
        _auth(TOKEN),  # スキームなし
        _auth(f"Bearer  {TOKEN[:5]}"),
        _auth(b"Bearer \xff\xfe"),  # ASCII でない
        [(b"authorization", b"Bearer wrong"), (b"authorization", f"Bearer {TOKEN}".encode())],
        [(b"x-authorization", f"Bearer {TOKEN}".encode())],  # 別のヘッダ名
    ],
)
def test_everything_else_is_refused_and_the_inner_app_is_never_called(headers):
    inner = _Inner()
    sent = _call(BearerAuth(inner, TOKEN), headers)
    assert _status(sent) == 401
    assert inner.calls == []
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert (b"www-authenticate", b"Bearer") in start["headers"]
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert TOKEN.encode() not in body  # 応答にトークンを含めない


def test_lifespan_passes_through_and_websocket_is_closed():
    inner = _Inner()
    app = BearerAuth(inner, TOKEN)
    _call(app, [], scope_type="lifespan")
    assert inner.calls == ["lifespan"]  # アプリの起動・終了の通知は届く
    sent = _call(app, _auth(f"Bearer {TOKEN}"), scope_type="websocket")
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert inner.calls == ["lifespan"]


def test_comparison_uses_constant_time_compare(monkeypatch):
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a, b):
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(http_auth.hmac, "compare_digest", spy)
    _call(BearerAuth(_Inner(), TOKEN), _auth("Bearer wrong"))
    assert calls, "時間差で推測されない比較 (hmac.compare_digest) を使っていない"


def test_too_short_token_is_refused_at_construction():
    with pytest.raises(ValueError, match="短すぎ"):
        BearerAuth(_Inner(), "short")


# --- トークンの作り方・環境変数 --------------------


def test_generated_tokens_are_long_random_and_header_safe():
    tokens = {http_auth.new_token() for _ in range(200)}
    assert len(tokens) == 200  # 重ならない
    for token in tokens:
        assert len(token) >= 40
        assert re.fullmatch(r"[A-Za-z0-9_-]+", token)
        http_auth.BearerAuth(_Inner(), token)  # 受け付けられる長さ・文字


def test_env_token_unset_or_empty_means_generate():
    assert http_auth.token_from_env({}) is None
    assert http_auth.token_from_env({"FCP_HTTP_TOKEN": ""}) is None


def test_env_token_is_used_when_valid():
    value = "a1B2-c3D4.e5F6_g7H8~i9J0+k1L2/m3=="
    assert http_auth.token_from_env({"FCP_HTTP_TOKEN": value}) == value


@pytest.mark.parametrize(
    "value",
    [
        "short",
        "x" * 23,  # 1 文字足りない
        "x" * 257,  # 長すぎる
        "has space inside the token value 123",
        "改行を含む" * 10,
        "tab\tinside-the-token-value-123456",
        "newline\ninside-the-token-value-12",
        'quote"inside-the-token-value-1234',
        "日本語のトークンは使えませんでしょう1234",
    ],
)
def test_bad_env_tokens_are_refused_with_a_hint(value):
    with pytest.raises(FcpAssistError) as exc:
        http_auth.token_from_env({"FCP_HTTP_TOKEN": value})
    assert exc.value.hint


# --- 実際の HTTP サーバ --------------------


def test_requests_without_valid_credentials_get_401(http_server):
    for kwargs in (
        {"token": None},  # ヘッダなし
        {"token": "wrong-token-" + "x" * 30},
        {"token": None, "authorization": f"Basic {TOKEN}"},
        {"token": None, "authorization": TOKEN},
    ):
        status, headers, text = _post(http_server, _INIT, **kwargs)
        assert status == 401, kwargs
        assert TOKEN not in text
        assert "mcp-session-id" not in {k.lower() for k in headers}  # セッションを作らせない


def test_token_in_the_query_string_is_not_accepted(http_server):
    status, _, _ = _post(http_server, _INIT, token=None, path=f"/mcp?token={TOKEN}")
    assert status == 401


def test_other_paths_do_not_reveal_anything_without_a_token(http_server):
    for path in ("/", "/anything", "/mcp/", "/.well-known/oauth-authorization-server"):
        status, _, _ = _post(http_server, _INIT, token=None, path=path)
        assert status == 401, path  # 404 などで、パスの存在を教えない


def test_correct_token_works_end_to_end(http_server):
    status, headers, _ = _post(http_server, _INIT)
    assert status == 200
    assert {k.lower() for k in headers} >= {"mcp-session-id"}


def test_host_and_origin_checks_still_apply_with_a_valid_token(http_server):
    assert _post(http_server, _INIT, host="evil.example.com")[0] in (400, 403, 421)
    assert _post(http_server, _INIT, origin="http://evil.example.com")[0] == 403
    assert _post(http_server, _INIT, origin="http://localhost:3000")[0] == 200


def test_auth_is_checked_before_host_and_origin(http_server):
    # 認証が無ければ、Host や Origin が正しくても、アプリに届かない
    assert _post(http_server, _INIT, token=None, origin="http://localhost:3000")[0] == 401


# --- 起動 (main) --------------------


@pytest.fixture
def fake_uvicorn(monkeypatch):
    captured: dict = {}

    def fake_run(app, **kwargs):
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.delenv("FCP_HTTP_TOKEN", raising=False)
    return captured


def test_http_start_generates_a_token_announces_it_once_and_requires_it(fake_uvicorn, capsys):
    srv.main(["--http", "--port", "9100"])
    out, err = capsys.readouterr()
    match = re.search(r"Authorization: Bearer (\S+)」", err)
    assert match, err
    token = match.group(1)
    assert len(token) >= 40 and err.count(token) == 2  # 「トークン: …」と使い方の 2 か所だけ
    assert token not in out  # 標準出力 (MCP の通信路) には出さない
    assert fake_uvicorn["host"] == "127.0.0.1" and fake_uvicorn["port"] == 9100
    sent = _call(fake_uvicorn["app"], [])  # トークンなしは、内側に届く前に 401
    assert _status(sent) == 401


def test_each_start_generates_a_different_token(fake_uvicorn, capsys):
    tokens = []
    for _ in range(2):
        srv.main(["--http"])
        tokens.append(re.search(r"Bearer (\S+)」", capsys.readouterr().err).group(1))
    assert tokens[0] != tokens[1]


def test_env_token_is_used_and_never_printed(fake_uvicorn, capsys, monkeypatch):
    value = "env-token-" + "z" * 30
    monkeypatch.setenv("FCP_HTTP_TOKEN", value)
    srv.main(["--http"])
    out, err = capsys.readouterr()
    assert value not in out and value not in err
    assert "FCP_HTTP_TOKEN" in err
    assert _status(_call(fake_uvicorn["app"], _auth(f"Bearer wrong-{value}"))) == 401


def test_bad_env_token_stops_startup_with_a_clear_message(fake_uvicorn, capsys, monkeypatch):
    monkeypatch.setenv("FCP_HTTP_TOKEN", "short")
    with pytest.raises(SystemExit) as exc:
        srv.main(["--http"])
    assert exc.value.code == 2
    assert "app" not in fake_uvicorn  # サーバは起動しない
    assert "FCP_HTTP_TOKEN" in capsys.readouterr().err


def test_stdio_start_does_not_print_a_token(monkeypatch, capsys):
    ran: dict = {}
    monkeypatch.setattr(srv.server, "run", lambda transport: ran.setdefault("transport", transport))
    srv.main([])
    assert ran == {"transport": "stdio"}
    assert capsys.readouterr().err == ""


# --- push_to_fcp は既定では公開しない --------------------


def _tool_names() -> set[str]:
    return {t.name for t in asyncio.run(srv.server.list_tools())}


@pytest.fixture
def clean_push():
    srv.unregister_push_tool()
    yield
    srv.unregister_push_tool()


def test_push_tool_is_hidden_by_default(clean_push):
    assert "push_to_fcp" not in _tool_names()


def test_calling_the_hidden_tool_fails(clean_push, projects_dir):
    with pytest.raises(Exception, match="(?i)unknown|not found|push_to_fcp"):
        asyncio.run(srv.server.call_tool("push_to_fcp", {"path": "sample_basic.fcpxml"}))


def test_register_and_unregister_are_idempotent(clean_push):
    srv.register_push_tool()
    srv.register_push_tool()
    assert "push_to_fcp" in _tool_names()
    srv.unregister_push_tool()
    srv.unregister_push_tool()
    assert "push_to_fcp" not in _tool_names()


def test_enable_push_flag_and_environment_variable(clean_push, monkeypatch):
    monkeypatch.setattr(srv.server, "run", lambda transport: None)
    monkeypatch.delenv("FCP_ENABLE_PUSH", raising=False)
    srv.main([])
    assert "push_to_fcp" not in _tool_names()
    srv.main(["--enable-push"])
    assert "push_to_fcp" in _tool_names()
    srv.unregister_push_tool()
    monkeypatch.setenv("FCP_ENABLE_PUSH", "1")
    srv.main([])
    assert "push_to_fcp" in _tool_names()


@pytest.mark.parametrize("value", ["", "0", "true", "yes", "on", "2", " 1"])
def test_only_exactly_one_enables_push_through_the_environment(value):
    args = srv.parse_args([])
    assert srv.push_requested(args, {"FCP_ENABLE_PUSH": value}) is False
    assert srv.push_requested(args, {"FCP_ENABLE_PUSH": "1"}) is True
    assert srv.push_requested(srv.parse_args(["--enable-push"]), {}) is True


def test_enabled_push_tool_is_visible_through_the_authenticated_http_server(
    clean_push, http_server
):
    srv.register_push_tool()
    status, headers, _ = _post(http_server, _INIT)
    session = {k.lower(): v for k, v in headers.items()}["mcp-session-id"]
    _post(http_server, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session)
    _, _, text = _post(
        http_server, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session=session
    )
    assert "push_to_fcp" in text
