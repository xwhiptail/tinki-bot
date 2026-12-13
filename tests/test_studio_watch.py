import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from cogs import studio_watch


@pytest.mark.asyncio
@pytest.mark.parametrize("stream_tool_result", [False, True])
async def test_studiohealth_completes_mcp_handshake(monkeypatch, tmp_path, stream_tool_result):
    requests = []
    status = {"ollama_models_loaded": [], "blender_jobs": 2, "free_ram_gb": 12}
    tool_result = {"content": [{"type": "text", "text": json.dumps(status)}]}

    async def endpoint(request):
        body = await request.json()
        requests.append((body, request.headers.copy()))
        method = body["method"]
        if method == "notifications/initialized":
            return web.Response(status=202)
        if method == "initialize":
            return web.json_response(
                {"jsonrpc": "2.0", "id": body["id"],
                 "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                            "serverInfo": {"name": "test-studio", "version": "1"}}},
                headers={"MCP-Session-Id": "test-session"},
            )
        message = {"jsonrpc": "2.0", "id": body["id"], "result": tool_result}
        if stream_tool_result:
            return web.Response(
                text='id: 1\ndata:\n\ndata: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
                     f"data: {json.dumps(message)}\n\n",
                content_type="text/event-stream",
            )
        return web.json_response(message)

    app = web.Application()
    app.router.add_post("/c/{token}/mcp", endpoint)
    async with TestServer(app) as server:
        monkeypatch.setattr(studio_watch, "STUDIO_MCP_URL", str(server.make_url("/")) + "c/{token}/mcp")
        monkeypatch.setenv("STUDIO_MCP_TOKEN", "test-token")
        monkeypatch.setattr(studio_watch, "USER_WHIPTAIL_ID", 42)
        cog = studio_watch.StudioWatch(None, tmp_path / "status.json")
        ctx = SimpleNamespace(author=SimpleNamespace(id=42), send=AsyncMock())
        await cog.studiohealth.callback(cog, ctx)

    ctx.send.assert_awaited_once_with(
        "```\nOllama (local models): reachable\nBlender jobs running: 2\nFree RAM: 12 GB\n```"
    )
    assert [body["method"] for body, _ in requests] == [
        "initialize", "notifications/initialized", "tools/call",
    ]
    for _, headers in requests[1:]:
        assert headers["MCP-Protocol-Version"] == "2025-06-18"
        assert headers["MCP-Session-Id"] == "test-session"
    assert "id" not in requests[1][0]
    assert requests[-1][0]["params"] == {"name": "studio_status", "arguments": {}}


@pytest.mark.asyncio
async def test_ollama_recovery_requires_known_status(tmp_path):
    path = tmp_path / "status.json"
    path.write_text('{"ollama_down": true}', encoding="utf-8")
    cog = studio_watch.StudioWatch(None, path)
    cog._alert = AsyncMock()
    cog.check_once = AsyncMock(side_effect=[
        {"error": "timeout", "mcp_down": True},
        {"mcp_down": False, "ollama_down": None, "blender_jobs": 0,
         "free_ram_gb": 12, "director_stats": []},
        {"mcp_down": False, "ollama_down": False, "blender_jobs": 0,
         "free_ram_gb": 12, "director_stats": []},
    ])

    await cog.evaluate()
    assert cog._alert.await_args.args[0].startswith("Studio alert: Studio MCP unreachable.")
    assert "Recovered:" not in cog._alert.await_args.args[0]
    assert studio_watch.StudioWatch(None, path).state["ollama_down"] is True

    await cog.evaluate()
    assert "Recovered: Studio MCP unreachable." in cog._alert.await_args.args[0]
    assert "Ollama (local models): unknown" in cog._alert.await_args.args[0]
    assert cog.state["ollama_down"] is True

    await cog.evaluate()
    assert "Recovered: Ollama down." in cog._alert.await_args.args[0]
    assert studio_watch.StudioWatch(None, path).state["ollama_down"] is False


@pytest.mark.asyncio
async def test_tool_error_is_not_healthy_and_does_not_echo_server_text(monkeypatch, tmp_path, caplog):
    async def endpoint(request):
        body = await request.json()
        if body["method"] == "notifications/initialized":
            return web.Response(status=202)
        result = ({"protocolVersion": "2025-11-25"} if body["method"] == "initialize"
                  else {"isError": True, "content": [{"type": "text", "text": "test-secret"}]})
        return web.json_response({"jsonrpc": "2.0", "id": body["id"], "result": result})

    app = web.Application()
    app.router.add_post("/c/{token}/mcp", endpoint)
    async with TestServer(app) as server:
        monkeypatch.setattr(studio_watch, "STUDIO_MCP_URL", str(server.make_url("/")) + "c/{token}/mcp")
        monkeypatch.setenv("STUDIO_MCP_TOKEN", "test-secret")
        cog = studio_watch.StudioWatch(None, tmp_path / "status.json")
        assert await cog.check_once() == {"error": "tool returned isError", "mcp_down": True}
        assert "test-secret" not in caplog.text


def test_corrupt_watchdog_state_falls_back_to_defaults(tmp_path):
    path = tmp_path / "status.json"
    path.write_text("[]", encoding="utf-8")
    assert studio_watch.StudioWatch(None, path).state == {
        "mcp_down": False, "ollama_down": False, "last_ok": None,
    }
