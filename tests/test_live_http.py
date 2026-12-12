"""P6: 起動中の FCP への取り込み (push_to_fcp) と、HTTP での起動。

FCP そのものは CI にないので、open コマンドの呼び出しを差し替えて、渡す引数と
エラーの扱いだけを確かめる。実際に FCP が取り込むことは、Mac で確かめる必要がある。
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import pytest

from fcp_assist_mcp import server as srv
from fcp_assist_mcp import service
from fcp_assist_mcp.errors import FcpAssistError
from fcp_assist_mcp.platform import mac


class FakeOpen:
    """subprocess.run の代わり。呼ばれた引数を記録し、決めた結果を返す。"""

    def __init__(self, returncode: int = 0, stderr: str = "", raises: Exception | None = None):
        self.calls: list[tuple[list[str], dict]] = []
        self.returncode = returncode
        self.stderr = stderr
        self.raises = raises

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(args, self.returncode, "", self.stderr)


@pytest.fixture
def fake_open(monkeypatch):
    fake = FakeOpen()
    monkeypatch.setattr(mac, "is_mac", lambda: True)
    monkeypatch.setattr(mac.subprocess, "run", fake)
    return fake


# --- push_to_fcp ---------------------------------------------------------------------------


def test_push_passes_the_file_to_fcp_without_a_shell(projects_dir, fake_open):
    result = service.push_to_fcp_file("sample_basic.fcpxml")
    [(args, kwargs)] = fake_open.calls
    assert args == [
        "/usr/bin/open",
        "-b",
        "com.apple.FinalCutApp",
        str(projects_dir / "sample_basic.fcpxml"),
    ]
    assert "shell" not in kwargs
    assert kwargs["timeout"] > 0
    assert result["status"] == "sent"
    assert result["file"] == "sample_basic.fcpxml"
    assert result["projects"]
    assert str(projects_dir) not in json.dumps(result, ensure_ascii=False)


def test_push_passes_the_package_itself_for_fcpxmld(projects_dir, fake_open):
    package = projects_dir / "game.fcpxmld"
    package.mkdir()
    shutil.copy(projects_dir / "sample_basic.fcpxml", package / "Info.fcpxml")
    result = service.push_to_fcp_file("game.fcpxmld")
    [(args, _)] = fake_open.calls
    assert args[-1] == str(package)
    assert result["file"] == "game.fcpxmld"


def test_push_is_refused_outside_a_mac(projects_dir, monkeypatch):
    fake = FakeOpen()
    monkeypatch.setattr(mac, "is_mac", lambda: False)
    monkeypatch.setattr(mac.subprocess, "run", fake)
    with pytest.raises(FcpAssistError, match="Mac 専用"):
        service.push_to_fcp_file("sample_basic.fcpxml")
    assert fake.calls == []


def test_push_outside_the_folder_is_refused(projects_dir, fake_open, tmp_path):
    outside = tmp_path / "outside.fcpxml"
    shutil.copy(projects_dir / "sample_basic.fcpxml", outside)
    for path in ("../outside.fcpxml", str(outside)):
        with pytest.raises(FcpAssistError, match="許可フォルダ"):
            service.push_to_fcp_file(path)
    assert fake_open.calls == []


def test_push_refuses_files_that_are_not_fcpxml(projects_dir, fake_open):
    # 中身が FCPXML でも、拡張子が違うものは FCP に渡さない
    shutil.copy(projects_dir / "sample_basic.fcpxml", projects_dir / "renamed.xml")
    with pytest.raises(FcpAssistError, match="FCPXML のファイルではありません"):
        service.push_to_fcp_file("renamed.xml")
    # 拡張子が .fcpxml でも、壊れたファイルは FCP に渡さない
    (projects_dir / "broken.fcpxml").write_text("<fcpxml version='1.13'><resources>")
    with pytest.raises(FcpAssistError, match="XML として読み込めません"):
        service.push_to_fcp_file("broken.fcpxml")
    (projects_dir / "other.fcpxml").write_text("<?xml version='1.0'?><plist/>")
    with pytest.raises(FcpAssistError, match="FCPXML ではない"):
        service.push_to_fcp_file("other.fcpxml")
    assert fake_open.calls == []


def test_push_refuses_an_fcpxml_without_projects(projects_dir, fake_open):
    (projects_dir / "empty.fcpxml").write_text(
        "<?xml version='1.0'?><!DOCTYPE fcpxml><fcpxml version='1.13'><resources/></fcpxml>"
    )
    with pytest.raises(FcpAssistError, match="プロジェクトがありません"):
        service.push_to_fcp_file("empty.fcpxml")
    assert fake_open.calls == []


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        (
            FakeOpen(1, "Unable to find application with bundle identifier com.apple.FinalCutApp"),
            "Final Cut Pro が見つかりません",
        ),
        (
            FakeOpen(
                1,
                "LSCopyApplicationURLsForBundleIdentifier() failed while trying to determine "
                "the application with bundle identifier com.apple.FinalCutApp.",
            ),
            "Final Cut Pro が見つかりません",
        ),
        (FakeOpen(1, "LSOpenURLsWithRole() failed"), "渡せませんでした"),
        (FakeOpen(raises=subprocess.TimeoutExpired("open", 60)), "応答しませんでした"),
        (FakeOpen(raises=FileNotFoundError()), "open コマンド"),
    ],
)
def test_push_failures_get_a_clear_message(projects_dir, monkeypatch, fake, message):
    monkeypatch.setattr(mac, "is_mac", lambda: True)
    monkeypatch.setattr(mac.subprocess, "run", fake)
    with pytest.raises(FcpAssistError, match=message):
        service.push_to_fcp_file("sample_basic.fcpxml")


def test_push_failure_does_not_leak_the_command_output(projects_dir, monkeypatch):
    monkeypatch.setattr(mac, "is_mac", lambda: True)
    monkeypatch.setattr(mac.subprocess, "run", FakeOpen(1, f"error at {projects_dir}/secret"))
    with pytest.raises(FcpAssistError) as exc:
        service.push_to_fcp_file("sample_basic.fcpxml")
    assert str(projects_dir) not in str(exc.value)


@pytest.fixture
def push_tool():
    """push_to_fcp を公開した状態にして、テストのあとで元 (非公開) に戻す。"""
    srv.register_push_tool()
    yield
    srv.unregister_push_tool()


def test_push_tool_is_registered_with_honest_annotations(push_tool):
    tools = {t.name: t for t in asyncio.run(srv.server.list_tools())}
    annotations = tools["push_to_fcp"].annotations
    assert annotations.read_only_hint is False
    assert annotations.destructive_hint is False
    assert annotations.idempotent_hint is False  # 2 回渡すと 2 回取り込まれうる
    assert annotations.open_world_hint is False


def test_push_tool_end_to_end(projects_dir, fake_open):
    result = srv.push_to_fcp("sample_basic.fcpxml")
    assert result["status"] == "sent"
    assert len(fake_open.calls) == 1


# --- 起動オプション ---------------------------------------------------------------------------


def test_default_start_is_stdio():
    args = srv.parse_args([])
    assert args.http is False


def test_http_start_with_a_port():
    args = srv.parse_args(["--http", "--port", "9000"])
    assert args.http is True and args.port == 9000


@pytest.mark.parametrize(
    "argv",
    [
        ["--port", "9000"],
        ["--http", "--port", "80"],
        ["--http", "--port", "x"],
        ["--http", "--host", "192.168.0.10"],  # 待ち受け先を変えるオプションはない
    ],
)
def test_bad_start_options_are_refused(argv):
    with pytest.raises(SystemExit):
        srv.parse_args(argv)


# --- HTTP ---------------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def http_server(projects_dir):
    """main と同じアプリを、空いているポートで別スレッドに起動する。"""
    import uvicorn

    port = _free_port()
    config = uvicorn.Config(srv.http_app(TOKEN), host=srv.HTTP_HOST, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            pytest.fail("HTTP サーバが起動しませんでした")
        time.sleep(0.05)
    yield port
    server.should_exit = True
    thread.join(timeout=10)


TOKEN = "test-token-" + "x" * 30


def _post(
    port: int,
    body: dict,
    *,
    host: str | None = None,
    session: str | None = None,
    token: str | None = TOKEN,
    authorization: str | None = None,
    origin: str | None = None,
    path: str | None = None,
):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Host": host or f"127.0.0.1:{port}",
    }
    if authorization is not None:
        headers["Authorization"] = authorization
    elif token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if origin is not None:
        headers["Origin"] = origin
    if session:
        headers["mcp-session-id"] = session
    request = urllib.request.Request(  # noqa: S310 (テストの localhost のみ)
        f"http://127.0.0.1:{port}{path or srv.HTTP_PATH}",
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return response.status, dict(response.headers), response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode()


def _json_from(text: str) -> dict:
    """JSON か、SSE (data: 行) のどちらで返っても、最初のメッセージを取り出す。"""
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[len("data:") :])
    raise AssertionError(f"JSON が見つかりません: {text[:200]}")


_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def test_http_server_answers_on_localhost_and_lists_the_tools(http_server):
    status, headers, text = _post(http_server, _INIT)
    assert status == 200
    assert _json_from(text)["result"]["serverInfo"]["name"] == "fcp-assist-mcp"
    session = {k.lower(): v for k, v in headers.items()}.get("mcp-session-id")
    assert session
    status, _, _ = _post(
        http_server, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session
    )
    assert status in (200, 202)
    status, _, text = _post(
        http_server, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session=session
    )
    assert status == 200
    names = {tool["name"] for tool in _json_from(text)["result"]["tools"]}
    assert "fcp_read_timeline" in names
    assert "push_to_fcp" not in names  # 既定では公開しない


def test_http_server_refuses_other_host_names(http_server):
    """DNS リバインディング対策: 127.0.0.1 / localhost 以外の Host ヘッダは受け付けない。"""
    status, _, _ = _post(http_server, _INIT, host="evil.example.com")
    assert status in (400, 403, 421)


def test_http_server_listens_only_on_localhost():
    assert srv.HTTP_HOST == "127.0.0.1"
    assert not hasattr(srv.parse_args([]), "host")


def test_push_package_pointing_outside_the_folder_is_refused(projects_dir, fake_open, tmp_path):
    """パッケージの中身が許可フォルダの外を指していても、FCP に渡さない。"""
    outside = tmp_path / "outside_info.fcpxml"
    shutil.copy(projects_dir / "sample_basic.fcpxml", outside)
    package = projects_dir / "link.fcpxmld"
    package.mkdir()
    (package / "Info.fcpxml").symlink_to(outside)
    with pytest.raises(FcpAssistError, match="許可フォルダ"):
        service.push_to_fcp_file("link.fcpxmld")
    assert fake_open.calls == []
