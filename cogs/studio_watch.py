"""Studio watchdog: pings the Matter of Record Files studio and DMs Matthew
the moment something in the pipeline is down, instead of him finding out
days later by asking.

Checks every 15 minutes via the studio MCP (same `studio_status` tool Muse
uses):
  - Ollama reachable? This is the local model service, not a signal about
    Gemini or whether the director is currently reviewing.
  - Studio MCP reachable at all? A transport failure means the studio PC
    or its tunnel is down.

Alerts once per outage (state kept in DATA_DIR/studio_watch.json) and sends
a recovery note only after a successful check confirms it. Healthy polls
are silent. Use !studiohealth to confirm what the watchdog can see.

Setup (in the environment the Tinki service already reads):
  STUDIO_MCP_TOKEN=<the studio MCP token - same one the Muse connector uses>

Deploy: drop this file in cogs/, add 'cogs.studio_watch' to COGS in
tinki-bot.py, commit to main, run ./deploy-ec2.sh.

Commands (owner only): !studiohealth - run a check now and report.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone

import aiohttp
import discord
from discord.ext import commands, tasks

import config
from config import CHANNEL_MUSE, USER_WHIPTAIL_ID, user_matches
from utils.atomic_json import write_json_atomic

log = logging.getLogger("discord.cogs.studio_watch")

STUDIO_MCP_URL = "https://muse.tillnext.app/c/{token}/mcp"
CHECK_SECONDS = 15 * 60
HTTP_TIMEOUT_SECONDS = 45
PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = (PROTOCOL_VERSION, "2025-06-18", "2025-03-26")
STATE_FILE = str(config.DATA_DIR / "studio_watch.json")
OWNER_ONLY_MESSAGE = "You do not have permission to use this command."
NOT_CONFIGURED_MESSAGE = (
    "Studio watchdog is not configured (STUDIO_MCP_TOKEN missing from .env)."
)

# The token is part of the URL path: never log the URL, a request error's
# text, or the token itself. (Same rule as the Muse notes bridge.)


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_status(payload):
    """Pull the fields the watchdog cares about out of a studio_status result.

    The MCP tool returns its JSON as a text item, so `payload` is the parsed
    result object; the inner text is itself JSON. Returns a dict with
    ollama_down (bool) and raw values for the report, or raises ValueError.
    """
    try:
        text = payload["content"][0]["text"]
        status = json.loads(text)
        if not isinstance(status, dict):
            raise ValueError("expected a status object")
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise ValueError("studio_status returned an unreadable payload") from e
    ollama = status.get("ollama_models_loaded")
    return {
        "ollama_down": None if ollama is None else ollama == "ollama not reachable",
        "ollama": ollama,
        "blender_jobs": status.get("blender_jobs"),
        "free_ram_gb": status.get("free_ram_gb"),
        "director_stats": status.get("director_stats") or [],
    }


def _summarize(check):
    """One short human-readable line per condition, for alerts and !studiohealth."""
    lines = []
    if check.get("error"):
        lines.append(f"Studio MCP unreachable: {check['error']}")
    else:
        ollama = {True: "unreachable", False: "reachable", None: "unknown"}
        lines.append(f"Ollama (local models): {ollama[check['ollama_down']]}")
        lines.append(f"Blender jobs running: {check['blender_jobs']}")
        lines.append(f"Free RAM: {check['free_ram_gb']} GB")
        for stat in check["director_stats"]:
            lines.append(str(stat))
    return "\n".join(lines)


def _transitions(previous, current):
    """Which alerts to send when moving from `previous` to `current` state.

    `previous`/`current` are dicts like {"mcp_down": bool, "ollama_down": bool}.
    Returns (new_problems, recovered) as lists of short labels.
    """
    problems, recovered = [], []
    for key, label in (("mcp_down", "Studio MCP unreachable"),
                       ("ollama_down", "Ollama down")):
        if current.get(key) and not previous.get(key):
            problems.append(label)
        elif previous.get(key) and not current.get(key):
            recovered.append(label)
    return problems, recovered


class StudioMcpError(Exception):
    """Studio MCP request failed. Message never contains the URL or token."""


class StudioMcpClient:
    """Minimal Streamable-HTTP MCP client: initialize, then tools/call."""

    def __init__(self, token):
        self._token = token
        self._session_id = None
        self._seq = 0
        self._protocol_version = PROTOCOL_VERSION

    async def _post(self, session, body):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self._protocol_version,
            "User-Agent": "Tinki-Studio-Watch/1.0",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        url = STUDIO_MCP_URL.replace("{token}", self._token, 1)
        try:
            async with session.post(url, json=body, headers=headers,
                                    allow_redirects=False) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    raise StudioMcpError("endpoint redirected")
                if "id" not in body and resp.status in (200, 202, 204):
                    return None
                if resp.status != 200:
                    raise StudioMcpError(f"HTTP {resp.status}")
                if session_id := resp.headers.get("Mcp-Session-Id"):
                    self._session_id = session_id
                if resp.content_type == "application/json":
                    message = await resp.json(content_type=None)
                elif resp.content_type == "text/event-stream":
                    message = await self._read_sse(resp, body["id"])
                else:
                    raise StudioMcpError("unexpected MCP response type")
                return self._result(message, body["id"])
        except StudioMcpError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            raise StudioMcpError(type(e).__name__) from None
        except ValueError:
            raise StudioMcpError("invalid MCP response") from None

    @staticmethod
    def _result(message, request_id):
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or message.get("id") != request_id):
            raise StudioMcpError("invalid MCP response envelope")
        if "error" in message:
            raise StudioMcpError("server returned a JSON-RPC error")
        result = message.get("result")
        if not isinstance(result, dict):
            raise StudioMcpError("missing MCP result")
        return result

    @staticmethod
    async def _read_sse(resp, request_id):
        data = []
        async for raw in resp.content:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                event = "\n".join(data)
                data.clear()
                if not event.strip():
                    continue
                message = json.loads(event)
                if (isinstance(message, dict) and message.get("id") == request_id
                        and ("result" in message or "error" in message)):
                    return message
        raise StudioMcpError("event stream ended without a result")

    async def call_tool(self, name, arguments):
        self._session_id = None
        self._protocol_version = PROTOCOL_VERSION
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            self._seq += 1
            result = await self._post(session, {
                "jsonrpc": "2.0", "id": self._seq, "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                           "clientInfo": {"name": "tinki-studio-watch",
                                          "version": "1"}},
            })
            version = result.get("protocolVersion")
            if version not in SUPPORTED_VERSIONS:
                raise StudioMcpError("protocol not negotiated")
            self._protocol_version = version
            await self._post(session, {
                "jsonrpc": "2.0", "method": "notifications/initialized",
                "params": {},
            })
            self._seq += 1
            result = await self._post(session, {
                "jsonrpc": "2.0", "id": self._seq, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            })
            if result.get("isError"):
                raise StudioMcpError("tool returned isError")
            return result


class StudioWatch(commands.Cog):
    def __init__(self, bot, state_file=STATE_FILE):
        self.bot = bot
        self.state_file = state_file
        self.state = self._load_state()
        self._lock = asyncio.Lock()

    @property
    def configured(self):
        return bool(os.getenv("STUDIO_MCP_TOKEN"))

    def status_line(self):
        if not self.configured:
            return "Studio watchdog: idle (STUDIO_MCP_TOKEN not set)"
        return f"Studio watchdog: checking every {CHECK_SECONDS // 60} min"

    async def cog_load(self):
        if self.configured:
            self.watch_loop.start()
        else:
            log.warning("Studio watchdog idle: STUDIO_MCP_TOKEN not set")

    async def cog_unload(self):
        self.watch_loop.cancel()

    # ── state ────────────────────────────────────────────────────────────────

    def _load_state(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
            if not isinstance(state, dict):
                raise ValueError("expected a watchdog state object")
            return {"mcp_down": bool(state.get("mcp_down")),
                    "ollama_down": bool(state.get("ollama_down")),
                    "last_ok": state.get("last_ok")}
        except (FileNotFoundError, ValueError, TypeError, OSError):
            return {"mcp_down": False, "ollama_down": False, "last_ok": None}

    def _save_state(self):
        write_json_atomic(self.state_file, self.state)

    # ── checks ───────────────────────────────────────────────────────────────

    async def check_once(self):
        """Run one studio_status check. Returns a dict for _summarize()."""
        token = os.getenv("STUDIO_MCP_TOKEN", "")
        if not token:
            return {"error": "not configured"}
        try:
            result = await StudioMcpClient(token).call_tool("studio_status", {})
            check = _parse_status(result)
        except (StudioMcpError, ValueError) as e:
            log.warning("Studio watchdog check failed (%s)", e)
            return {"error": str(e), "mcp_down": True}
        check["error"] = None
        check["mcp_down"] = False
        return check

    async def _alert(self, text):
        """DM Matthew; fall back to #muse if his user ID is not configured."""
        if USER_WHIPTAIL_ID:
            try:
                user = await self.bot.fetch_user(USER_WHIPTAIL_ID)
                await user.send(text)
                return
            except discord.HTTPException:
                log.warning("Studio watchdog DM failed; falling back to #muse")
        channel = discord.utils.get(self.bot.get_all_channels(), name=CHANNEL_MUSE)
        if channel is not None:
            await channel.send(text)
        else:
            log.warning("Studio watchdog: no DM and no #%s channel; alert dropped",
                        CHANNEL_MUSE)

    @tasks.loop(seconds=CHECK_SECONDS)
    async def watch_loop(self):
        try:
            await self.evaluate()
        except Exception:
            log.exception("Studio watchdog loop failed unexpectedly")

    @watch_loop.before_loop
    async def before_watch_loop(self):
        await self.bot.wait_until_ready()

    async def evaluate(self):
        async with self._lock:
            check = await self.check_once()
            current = {"mcp_down": bool(check.get("mcp_down")),
                       "ollama_down": self.state["ollama_down"]}
            if not current["mcp_down"] and check.get("ollama_down") is not None:
                current["ollama_down"] = check["ollama_down"]
            problems, recovered = _transitions(self.state, current)
            if not check.get("error"):
                self.state["last_ok"] = _now_iso()
            if problems or recovered:
                lines = []
                if problems:
                    lines.append("Studio alert: " + "; ".join(problems) + ".")
                if recovered:
                    lines.append("Recovered: " + "; ".join(recovered) + ".")
                lines.append(_summarize(check))
                await self._alert("\n".join(lines))
            self.state.update(current)
            self._save_state()

    # ── command ──────────────────────────────────────────────────────────────

    @commands.command(name="studiohealth")
    async def studiohealth(self, ctx):
        if not user_matches(ctx.author, USER_WHIPTAIL_ID, "whiptail"):
            await ctx.send(OWNER_ONLY_MESSAGE)
            return
        if not self.configured:
            await ctx.send(NOT_CONFIGURED_MESSAGE)
            return
        async with self._lock:
            check = await self.check_once()
        await ctx.send(f"```\n{_summarize(check)}\n```")


async def setup(bot):
    await bot.add_cog(StudioWatch(bot))
