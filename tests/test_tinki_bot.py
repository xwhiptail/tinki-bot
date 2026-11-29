"""
Pytest suite for pure functions and isolated command helpers in tinki-bot.

Install test deps (once):
    pip install pytest pytest-asyncio

Run:
    pytest
"""
import io
import json
import asyncio
import sys
import os
import stat
import signal
import shutil
import subprocess
import importlib.util
import warnings
from pathlib import Path
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX permissions/paths (runs on the EC2 host)")
import discord
from unittest.mock import AsyncMock, MagicMock, patch
from PIL import Image

# ── ensure project root is on sys.path ──────────────────────────────────────
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utils.url_rewriter import rewrite_social_urls
from utils.ai_brain import (
    build_memory_context,
    build_system_prompt,
    classify_intent,
    extract_user_facts,
    parse_natural_command,
    retrieve_repo_context,
    update_memory_state,
    validate_grounded_reply,
)
from utils.current_awareness import (
    CurrentAwarenessSource,
    build_current_awareness_context,
    build_search_query,
    build_current_time_context,
    fetch_feed_sources,
    needs_current_awareness,
    parse_duckduckgo_results,
    parse_feed_sources,
)
from utils.link_context import extract_public_links, format_link_context, parse_link_context
from utils.calculator import maybe_calculate_reply
from utils.bot_insight import maybe_bot_insight_reply
from utils.letter_counter import maybe_count_letter_reply
import config
from utils.aws_costs import AWSCostSummary, _format_client_error, _month_bounds, _to_money, fetch_aws_cost_summary
from utils.infra_monitoring import (
    build_budget_notification_requests,
    build_host_metric_data,
    build_low_cost_alarm_definitions,
    monthly_public_ipv4_cost,
    parse_meminfo_used_percent,
    summarize_cost_posture,
)
from utils.runtime_bootstrap import (
    ensure_group_writable_venv,
    normalize_group_write_permissions,
    prepare_fuzzywuzzy_runtime,
    read_requirement_spec,
    venv_root_from_executable,
)
from utils.warning_filters import suppress_fuzzywuzzy_sequence_matcher_warning

try:
    from botocore.exceptions import ClientError
except Exception:  # pragma: no cover - optional dependency in test env
    ClientError = None

# ── helpers ──────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def isolate_bowling_scores_file(tmp_path, monkeypatch):
    scores_file = tmp_path / "scores.json"
    scores_file.write_text("[]", encoding="utf-8")

    monkeypatch.setattr(config, "SCORES_FILE", str(scores_file), raising=False)

    if "cogs.bowling" in sys.modules:
        bowling_module = sys.modules["cogs.bowling"]
        monkeypatch.setattr(bowling_module, "SCORES_FILE", str(scores_file), raising=False)
        monkeypatch.setattr(bowling_module, "LEGACY_SCORES_FILES", [], raising=False)

    return scores_file


@pytest.fixture(autouse=True)
def isolate_reminders_database_file(tmp_path, monkeypatch):
    db_file = tmp_path / "reminders.db"

    monkeypatch.setattr(config, "DATABASE_FILE", str(db_file), raising=False)

    if "cogs.reminders" in sys.modules:
        reminders_module = sys.modules["cogs.reminders"]
        monkeypatch.setattr(reminders_module, "DATABASE_FILE", str(db_file), raising=False)

    return db_file

def make_ctx():
    ctx = MagicMock()
    ctx.send = AsyncMock()
    return ctx


def make_message(content):
    message = MagicMock()
    message.content = content
    message.author = MagicMock()
    message.author.bot = False
    message.author.mention = "<@123>"
    message.channel = MagicMock()
    message.channel.send = AsyncMock()
    message.channel.fetch_message = AsyncMock()
    message.delete = AsyncMock()
    message.embeds = []
    message.attachments = []
    message.mentions = []
    message.reference = None
    return message


def _async_iter(items):
    async def _generator():
        for item in items:
            yield item

    return _generator()


def make_reaction(message, emoji):
    reaction = MagicMock()
    reaction.message = message
    reaction.emoji = emoji
    return reaction


class FakeAiohttpResponse:
    def __init__(self, payload: bytes, status: int = 200):
        self.payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def read(self):
        return self.payload


def _wire_cog(cog):
    """Attach the cog instance to all its Command objects so direct calls work."""
    for cmd in cog.get_commands():
        cmd.cog = cog
    return cog


def make_bowling_cog():
    from cogs.bowling import Bowling
    cog = Bowling(MagicMock())
    cog.scores.clear()
    return _wire_cog(cog)


def make_personas_cog():
    from cogs.personas import Personas
    cog = Personas(MagicMock())
    cog.personas.clear()
    cog.current_persona = None
    cog.conversations.clear()
    return _wire_cog(cog)


def make_uma_cog(pity_file=None):
    from cogs.uma import Uma
    cog = Uma(MagicMock())
    if pity_file is not None:
        cog.pity_file = pity_file
    return cog


def make_ai_cog():
    from cogs.ai import AI
    bot = MagicMock()
    bot.cogs = {}
    bot.commands = []
    bot.process_commands = AsyncMock()
    cog = AI(bot)
    return _wire_cog(cog)


def make_admin_cog():
    from cogs.admin import Admin
    return _wire_cog(Admin(MagicMock()))


def make_utility_cog():
    from cogs.utility import Utility
    return _wire_cog(Utility(MagicMock()))


def make_tracking_cog():
    from cogs.tracking import Tracking
    cog = Tracking(MagicMock())
    cog.sus_and_sticker_usage.clear()
    cog.explode.clear()
    cog.spinny.clear()
    return _wire_cog(cog)


def make_emotes_cog():
    from cogs.emotes import Emotes
    bot = MagicMock()
    bot.guilds = []
    bot.wait_for = AsyncMock()
    cog = Emotes(bot)
    return _wire_cog(cog)


class FakeMuseClient:
    def __init__(self, notes=None):
        self.notes = list(notes or [])
        self.posted = []
        self.fail_fetch = False
        self.fail_post = False
        self.next_id = 1000

    async def fetch_notes(self, after_id=0, limit=50):
        from cogs.muse import MuseNotesError
        if self.fail_fetch:
            raise MuseNotesError("HTTP 503")
        return [n for n in self.notes if n["id"] > after_id][:limit]

    async def fetch_all_after(self, after_id=0):
        return await self.fetch_notes(after_id, limit=10_000)

    async def post_note(self, text):
        from cogs.muse import MuseNotesError
        if self.fail_post:
            raise MuseNotesError("HTTP 400")
        self.next_id += 1
        note = {"id": self.next_id, "at": "2026-11-23T15:00:00+00:00", "sender": "matthew", "text": text}
        self.notes.append(note)
        self.posted.append(text)
        return self.next_id


def make_muse_note(note_id, sender="claude", text=None, at="2026-11-23T14:05:00+00:00"):
    return {"id": note_id, "at": at, "sender": sender, "text": text if text is not None else f"note {note_id}"}


def make_muse_cog(client=None, state_file=None):
    from cogs.muse import Muse
    import tempfile
    if state_file is None:
        state_file = os.path.join(tempfile.gettempdir(), "tinki-test-muse-bridge-unused.json")
    bot = MagicMock()
    bot.get_all_channels = MagicMock(return_value=[])
    cog = Muse(bot, client=client, state_file=str(state_file))
    return _wire_cog(cog)


def make_reminders_cog():
    from cogs.reminders import Reminders
    return _wire_cog(Reminders(MagicMock()))


def make_historian_cog():
    from cogs.historian import Historian
    return _wire_cog(Historian(MagicMock()))


def load_tinki_bot_module():
    module_name = "tinki_bot_entrypoint_test"
    module_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "tinki-bot.py"))
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    module = importlib.util.module_from_spec(spec)
    with patch("discord.ext.commands.Bot.run"):
        spec.loader.exec_module(module)
    return module


COMMAND_COG_FACTORIES = (
    make_admin_cog,
    make_bowling_cog,
    make_emotes_cog,
    make_muse_cog,
    make_reminders_cog,
    make_historian_cog,
    make_tracking_cog,
    make_uma_cog,
    make_utility_cog,
)


def make_smoke_ctx(author_name="tester"):
    ctx = make_ctx()
    ctx.author = MagicMock()
    ctx.author.id = 1
    ctx.author.name = author_name
    ctx.author.display_name = author_name
    ctx.author.mention = "<@1>"
    ctx.author.send = AsyncMock()
    ctx.channel = MagicMock()
    ctx.channel.id = 456
    ctx.channel.send = AsyncMock()
    ctx.channel.pins = AsyncMock(return_value=[])
    ctx.channel.purge = AsyncMock(return_value=[])
    ctx.guild = MagicMock()
    ctx.guild.id = 789
    ctx.guild.emojis = []
    ctx.guild.members = []
    ctx.message = MagicMock()
    ctx.message.id = 123
    ctx.message.reference = None
    ctx.message.delete = AsyncMock()
    return ctx


def _registered_command_names():
    return {
        cmd.name
        for factory in COMMAND_COG_FACTORIES
        for cmd in factory().get_commands()
    }


def _make_client_session_cm():
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    return session


def _build_command_smoke_cases(tmp_path, monkeypatch):
    async def smoke_historian(command_name):
        cog = make_historian_cog()
        ctx = make_smoke_ctx()
        with patch.object(cog, "answer", new=AsyncMock()) as answer:
            if command_name == "lore":
                await cog.lore.callback(cog, ctx, topic="toaster")
            else:
                await cog.recap.callback(cog, ctx, "7")
        answer.assert_awaited_once()

    async def smoke_muse(command_name):
        client = FakeMuseClient([make_muse_note(i) for i in range(1, 6)])
        cog = make_muse_cog(client=client, state_file=tmp_path / "muse_bridge.json")
        ctx = make_smoke_ctx(author_name="whiptail")
        with patch("cogs.muse.USER_WHIPTAIL_ID", None):
            await cog.muse.callback(cog, ctx, "3")

    async def smoke_admin(command_name):
        cog = make_admin_cog()
        ctx = make_smoke_ctx(author_name="whiptail")

        async def fake_status_check(_label, awaitable, timeout=10):
            if hasattr(awaitable, "close"):
                awaitable.close()
            return "AWS cost summary"

        with ExitStack() as stack:
            if command_name == "restart":
                stack.enter_context(patch("cogs.admin.asyncio.sleep", new=AsyncMock()))
                stack.enter_context(patch.object(cog, "_request_service_restart"))
                await cog.restart_bot.callback(cog, ctx)
            elif command_name == "deploy":
                fake_session = _make_client_session_cm()
                stack.enter_context(patch("cogs.admin.aiohttp.ClientSession", return_value=fake_session))
                stack.enter_context(patch.object(cog, "_read_deployed_commit", return_value="abc1234"))
                stack.enter_context(patch.object(cog, "_fetch_json_with_retries", new=AsyncMock(return_value={
                    "sha": "abc1234",
                    "commit": {"message": "Already current"},
                })))
                await cog.deploy_latest.callback(cog, ctx)
            elif command_name == "awscost":
                stack.enter_context(patch("cogs.admin.fetch_aws_cost_summary", new=AsyncMock(return_value="AWS cost summary")))
                await cog.aws_cost.callback(cog, ctx)
            elif command_name == "statusreport":
                stack.enter_context(patch.object(cog, "_collect_status_snapshot", new=AsyncMock(return_value={
                    "hostname": "host",
                    "deploy_commit": "abc1234",
                    "python_version": "3.11.14",
                    "python_executable": "/opt/apps/tinki-bot/myenv/bin/python",
                    "diagnostics_busy": False,
                    "pytest_timeout_seconds": 35,
                    "load_average": (0.1, 0.2, 0.3),
                    "memory_used_percent": 50.0,
                    "swap_used_percent": 0.0,
                    "swap_used_mib": 0.0,
                    "swap_total_mib": 1024.0,
                    "disk_used_percent": 40.0,
                    "disk_path": "/opt/apps/tinki-bot",
                    "app_uptime": "1m",
                    "host_uptime": "1h",
                    "instance_id": "i-123",
                    "instance_type": "t3a.nano",
                    "availability_zone": "us-east-1a",
                    "local_ipv4": "172.31.0.1",
                    "public_ipv4": "98.92.242.38",
                })))
                stack.enter_context(patch.object(cog, "_run_status_check_with_timeout", new=AsyncMock(side_effect=fake_status_check)))
                stack.enter_context(patch("cogs.admin.discord.File", return_value="status-file"))
                await cog.statusreport.callback(cog, ctx)
            elif command_name == "runtests":
                stack.enter_context(patch.object(cog, "_run_command_selftests", new=AsyncMock(return_value=[("pb", True, None)])))
                await cog.runtests.callback(cog, ctx)
            elif command_name == "testurls":
                stack.enter_context(patch("cogs.admin.run_url_selftests", return_value=[("twitter", True, None)]))
                await cog.testurls.callback(cog, ctx)
        assert ctx.send.await_count >= 1

    async def smoke_bowling(command_name):
        from datetime import datetime

        cog = make_bowling_cog()
        ctx = make_smoke_ctx()
        if command_name in {"pb", "avg", "median", "all", "bowlinggraph", "bowlingdistgraph"}:
            cog.scores = [
                (100, datetime(2026, 1, 1, 0, 0, 0)),
                (150, datetime(2026, 1, 2, 0, 0, 0)),
            ]

        with ExitStack() as stack:
            if command_name == "pb":
                await cog.personal_best.callback(cog, ctx)
            elif command_name == "avg":
                await cog.average_score.callback(cog, ctx)
            elif command_name == "median":
                await cog.median_score.callback(cog, ctx)
            elif command_name == "all":
                await cog.all_scores.callback(cog, ctx)
            elif command_name == "delete":
                await cog.delete_score.callback(cog, ctx, timestamp_str="2026-01-03 00:00:00")
            elif command_name == "add":
                await cog.add_score.callback(cog, ctx, 123, timestamp_str="2026-01-03 00:00:00")
            elif command_name == "bowlinggraph":
                stack.enter_context(patch("cogs.bowling.Figure.savefig"))
                stack.enter_context(patch("cogs.bowling.discord.File", return_value="graph-file"))
                await cog.graph_scores.callback(cog, ctx)
            elif command_name == "bowlingdistgraph":
                stack.enter_context(patch("cogs.bowling.Figure.savefig"))
                stack.enter_context(patch("cogs.bowling.discord.File", return_value="dist-file"))
                await cog.distribution_graph.callback(cog, ctx)
        assert ctx.send.await_count >= 1

    async def smoke_emotes(command_name):
        cog = make_emotes_cog()
        ctx = make_smoke_ctx()
        with ExitStack() as stack:
            if command_name == "spinny":
                user = SimpleNamespace(id=99, mention="<@99>")
                await cog.spinny_activate.callback(cog, ctx, user)
            elif command_name == "stopspinny":
                cog.sticker_users["99"] = True
                await cog.spinny_deactivate.callback(cog, ctx, target="<@99>")
            elif command_name == "silentspinny":
                await cog.silent_spinny.callback(cog, ctx, "someone")
            elif command_name == "allemotes":
                ctx.guild = SimpleNamespace(emojis=[])
                await cog.all_emotes.callback(cog, ctx)
            elif command_name == "emote":
                session = MagicMock()
                session.close = AsyncMock()
                fake_view = MagicMock()
                fake_view.start = AsyncMock()
                emote = SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1")
                stack.enter_context(patch("cogs.emotes.aiohttp.ClientSession", return_value=session))
                stack.enter_context(patch.object(cog, "_search_7tv_page", new=AsyncMock(return_value=[emote])))
                stack.enter_context(patch("cogs.emotes.SevenTvEmoteBrowserView", return_value=fake_view))
                await cog.emote.callback(cog, ctx, "sus", "2x")
                fake_view.start.assert_awaited_once()
                return
        assert ctx.send.await_count >= 1

    async def smoke_reminders(command_name):
        import cogs.reminders as reminders_module
        from cogs.reminders import Reminders

        db_path = tmp_path / f"{command_name}_reminders.db"
        monkeypatch.setattr(reminders_module, "DATABASE_FILE", str(db_path), raising=False)
        cog = _wire_cog(Reminders(MagicMock()))
        ctx = make_smoke_ctx()
        if command_name == "remind":
            await cog.remind.callback(cog, ctx)
        elif command_name == "remindme":
            await cog.remindme.callback(cog, ctx, args=None)
        elif command_name == "deletereminder":
            await cog.deletereminder.callback(cog, ctx, 404)
        elif command_name == "currenttime":
            await cog.currenttime.callback(cog, ctx)
        assert ctx.send.await_count >= 1

    async def smoke_tracking(command_name):
        cog = make_tracking_cog()
        cog.bot.guilds = []
        ctx = make_smoke_ctx()
        with ExitStack() as stack:
            if command_name == "sussy":
                await cog.sussy_count.callback(cog, ctx)
            elif command_name == "sussygraph":
                stack.enter_context(patch.object(cog, "_build_cumulative_graph", return_value="sus-file"))
                stack.enter_context(patch("cogs.tracking.discord.File", return_value="sus-file"))
                await cog.sussy_graph.callback(cog, ctx)
            elif command_name == "explode":
                await cog.explode_count.callback(cog, ctx)
            elif command_name == "explodegraph":
                stack.enter_context(patch.object(cog, "_build_cumulative_graph", return_value="explode-file"))
                stack.enter_context(patch("cogs.tracking.discord.File", return_value="explode-file"))
                await cog.explode_graph.callback(cog, ctx)
            elif command_name == "grindcount":
                await cog.spinny_count.callback(cog, ctx)
            elif command_name == "grindgraph":
                stack.enter_context(patch.object(cog, "_build_cumulative_graph", return_value="grind-file"))
                stack.enter_context(patch("cogs.tracking.discord.File", return_value="grind-file"))
                await cog.spinny_graph.callback(cog, ctx)
        assert ctx.send.await_count >= 1

    async def smoke_uma(command_name):
        pity_path = tmp_path / f"{command_name}_pity.json"
        cog = make_uma_cog(pity_file=str(pity_path))
        ctx = make_smoke_ctx()
        with ExitStack() as stack:
            if command_name == "gacha":
                result_message = MagicMock()
                result_message.add_reaction = AsyncMock()
                result_message.remove_reaction = AsyncMock()
                send_mock = stack.enter_context(patch.object(cog, "_send_gacha_results", new=AsyncMock(return_value=result_message)))
                repull_mock = stack.enter_context(patch.object(cog, "_offer_repull", new=AsyncMock()))
                await cog.uma_gacha.callback(cog, ctx, 1)
                send_mock.assert_awaited_once()
                repull_mock.assert_awaited_once()
                return
            elif command_name == "pity":
                await cog.uma_pity.callback(cog, ctx)
            elif command_name == "uma":
                member = SimpleNamespace(display_name="Teio")
                await cog.uma_assign.callback(cog, ctx, member)
            elif command_name == "race":
                member = SimpleNamespace(display_name="Teio")
                await cog.uma_race.callback(cog, ctx, member)
            elif command_name == "umagif":
                stack.enter_context(patch.object(cog, "_gif", new=AsyncMock(return_value="https://gif.example/uma")))
                await cog.uma_gif_cmd.callback(cog, ctx)
        assert ctx.send.await_count >= 1

    async def smoke_utility(command_name):
        cog = make_utility_cog()
        ctx = make_smoke_ctx(author_name="whiptail")
        with ExitStack() as stack:
            if command_name == "purge":
                await cog.purge_bot_messages.callback(cog, ctx)
            elif command_name in {"gif", "roulette"}:
                response = MagicMock()
                response.json = AsyncMock(return_value={"data": {"images": {"original": {"url": "https://giphy.example/random"}}}})
                session = _make_client_session_cm()
                session.get = AsyncMock(return_value=response)
                stack.enter_context(patch("cogs.utility.aiohttp.ClientSession", return_value=session))
                callback = cog.send_gif if command_name == "gif" else cog.roulette
                await callback.callback(cog, ctx)
            elif command_name == "random":
                await cog.random_cmd.callback(cog, ctx)
            elif command_name == "cat":
                session = _make_client_session_cm()
                stack.enter_context(patch("cogs.utility.aiohttp.ClientSession", return_value=session))
                stack.enter_context(patch.object(cog, "_fetch_url", new=AsyncMock(return_value=[{"url": "https://cat.example/cat"}])))
                await cog.cat.callback(cog, ctx)
            elif command_name == "dog":
                session = _make_client_session_cm()
                stack.enter_context(patch("cogs.utility.aiohttp.ClientSession", return_value=session))
                stack.enter_context(patch.object(cog, "_fetch_url", new=AsyncMock(return_value={"status": "success", "message": "https://dog.example/dog"})))
                await cog.dog.callback(cog, ctx)
            elif command_name == "dogbark":
                await cog.dogbark.callback(cog, ctx)
            elif command_name == "ss":
                await cog.ss.callback(cog, ctx)
            elif command_name == "github":
                await cog.github_repo.callback(cog, ctx)
            elif command_name == "changelog":
                stack.enter_context(patch.object(cog, "_get_changelog_entries", new=AsyncMock(return_value=[("abc1234", "Fix deploy path")])))
                await cog.changelog.callback(cog, ctx, 1)
            elif command_name == "commands":
                await cog.show_commands.callback(cog, ctx)
            elif command_name == "startminecraft":
                await cog.startminecraft.callback(cog, ctx)
            elif command_name == "stopminecraft":
                await cog.stopminecraft.callback(cog, ctx)
            elif command_name == "minecraftstatus":
                await cog.minecraftstatus.callback(cog, ctx)
            elif command_name == "minecraftserver":
                await cog.fetch_server_ip.callback(cog, ctx)
            elif command_name == "startskyfactory":
                await cog.startskyfactory.callback(cog, ctx)
            elif command_name == "stopskyfactory":
                await cog.stopskyfactory.callback(cog, ctx)
            elif command_name == "skyfactorystatus":
                await cog.skyfactorystatus.callback(cog, ctx)
            elif command_name == "skyfactoryserver":
                await cog.fetch_skyfactory_ip.callback(cog, ctx)
            elif command_name == "uptime":
                await cog.uptime.callback(cog, ctx)
        if command_name == "commands":
            assert ctx.author.send.await_count == 3
            assert ctx.send.await_count == 1
        else:
            assert ctx.send.await_count >= 1

    return {
        "lore": lambda: smoke_historian("lore"),
        "recap": lambda: smoke_historian("recap"),
        "muse": lambda: smoke_muse("muse"),
        "restart": lambda: smoke_admin("restart"),
        "deploy": lambda: smoke_admin("deploy"),
        "awscost": lambda: smoke_admin("awscost"),
        "statusreport": lambda: smoke_admin("statusreport"),
        "runtests": lambda: smoke_admin("runtests"),
        "testurls": lambda: smoke_admin("testurls"),
        "pb": lambda: smoke_bowling("pb"),
        "avg": lambda: smoke_bowling("avg"),
        "median": lambda: smoke_bowling("median"),
        "all": lambda: smoke_bowling("all"),
        "delete": lambda: smoke_bowling("delete"),
        "add": lambda: smoke_bowling("add"),
        "bowlinggraph": lambda: smoke_bowling("bowlinggraph"),
        "bowlingdistgraph": lambda: smoke_bowling("bowlingdistgraph"),
        "spinny": lambda: smoke_emotes("spinny"),
        "stopspinny": lambda: smoke_emotes("stopspinny"),
        "silentspinny": lambda: smoke_emotes("silentspinny"),
        "allemotes": lambda: smoke_emotes("allemotes"),
        "emote": lambda: smoke_emotes("emote"),
        "remind": lambda: smoke_reminders("remind"),
        "remindme": lambda: smoke_reminders("remindme"),
        "deletereminder": lambda: smoke_reminders("deletereminder"),
        "currenttime": lambda: smoke_reminders("currenttime"),
        "sussy": lambda: smoke_tracking("sussy"),
        "sussygraph": lambda: smoke_tracking("sussygraph"),
        "explode": lambda: smoke_tracking("explode"),
        "explodegraph": lambda: smoke_tracking("explodegraph"),
        "grindcount": lambda: smoke_tracking("grindcount"),
        "grindgraph": lambda: smoke_tracking("grindgraph"),
        "gacha": lambda: smoke_uma("gacha"),
        "pity": lambda: smoke_uma("pity"),
        "uma": lambda: smoke_uma("uma"),
        "race": lambda: smoke_uma("race"),
        "umagif": lambda: smoke_uma("umagif"),
        "purge": lambda: smoke_utility("purge"),
        "gif": lambda: smoke_utility("gif"),
        "random": lambda: smoke_utility("random"),
        "roulette": lambda: smoke_utility("roulette"),
        "cat": lambda: smoke_utility("cat"),
        "dog": lambda: smoke_utility("dog"),
        "dogbark": lambda: smoke_utility("dogbark"),
        "ss": lambda: smoke_utility("ss"),
        "github": lambda: smoke_utility("github"),
        "changelog": lambda: smoke_utility("changelog"),
        "commands": lambda: smoke_utility("commands"),
        "startminecraft": lambda: smoke_utility("startminecraft"),
        "stopminecraft": lambda: smoke_utility("stopminecraft"),
        "minecraftstatus": lambda: smoke_utility("minecraftstatus"),
        "minecraftserver": lambda: smoke_utility("minecraftserver"),
        "startskyfactory": lambda: smoke_utility("startskyfactory"),
        "stopskyfactory": lambda: smoke_utility("stopskyfactory"),
        "skyfactorystatus": lambda: smoke_utility("skyfactorystatus"),
        "skyfactoryserver": lambda: smoke_utility("skyfactoryserver"),
        "uptime": lambda: smoke_utility("uptime"),
    }


class TestCommandSmokeMatrix:
    @pytest.mark.asyncio
    async def test_all_registered_commands_have_smoke_cases_and_invoke_cleanly(self, tmp_path, monkeypatch):
        smoke_cases = _build_command_smoke_cases(tmp_path, monkeypatch)
        registered = _registered_command_names()
        covered = set(smoke_cases)

        missing = sorted(registered - covered)
        unexpected = sorted(covered - registered)
        assert not missing and not unexpected, (
            "Command smoke matrix drifted.\n"
            f"Missing smoke cases: {missing}\n"
            f"Unexpected smoke cases: {unexpected}"
        )

        failures = []
        for command_name in sorted(registered):
            try:
                await smoke_cases[command_name]()
            except Exception as exc:
                failures.append(f"{command_name}: {type(exc).__name__}: {exc}")

        assert not failures, "Command smoke failures:\n" + "\n".join(failures)


# ── rewrite_social_urls ──────────────────────────────────────────────────────

class TestRewriteSocialUrls:
    def test_twitter_rewritten_to_vxtwitter(self):
        out = rewrite_social_urls("https://twitter.com/foo/status/123")
        assert "vxtwitter.com/foo/status/123" in out
        assert "//twitter.com" not in out

    def test_twitter_preserves_user_and_status(self):
        out = rewrite_social_urls("https://www.twitter.com/alice/status/999")
        assert "alice" in out
        assert "999" in out

    def test_x_com_rewritten_to_fixvx(self):
        out = rewrite_social_urls("https://x.com/user/status/1")
        assert "fixvx.com" in out
        assert "//x.com" not in out

    def test_instagram_rewritten_to_vxinstagram(self):
        out = rewrite_social_urls("https://www.instagram.com/p/abc123/")
        assert "vxinstagram.com" in out
        assert "//www.instagram.com" not in out

    def test_tiktok_rewritten_to_tnktok(self):
        out = rewrite_social_urls("https://www.tiktok.com/@user/video/1")
        assert "tnktok.com" in out
        assert "tiktok.com" not in out

    def test_reddit_rewritten_to_rxddit(self):
        out = rewrite_social_urls("https://www.reddit.com/r/python/comments/abc/")
        assert "rxddit.com" in out
        assert "reddit.com" not in out

    def test_github_url_unchanged(self):
        msg = "see https://github.com/some/repo for details"
        assert rewrite_social_urls(msg) == msg

    def test_plain_text_unchanged(self):
        msg = "no links here at all"
        assert rewrite_social_urls(msg) == msg

    def test_surrounding_text_preserved(self):
        out = rewrite_social_urls("hey https://twitter.com/x/status/1 lol")
        assert out.startswith("hey ")
        assert out.endswith(" lol")

    def test_multiple_social_urls_in_one_message(self):
        msg = "https://twitter.com/a/status/1 and https://instagram.com/p/2/"
        out = rewrite_social_urls(msg)
        assert "vxtwitter.com" in out
        assert "vxinstagram.com" in out
        assert "//twitter.com" not in out
        assert "//www.instagram.com" not in out


# ── maybe_calculate_reply ────────────────────────────────────────────────────

class TestMaybeCalculateReply:
    def test_bare_addition(self):
        r = maybe_calculate_reply("2 + 2")
        assert r is not None and "4" in r

    def test_what_is_prefix_stripped(self):
        r = maybe_calculate_reply("what is 10 + 5")
        assert r is not None and "15" in r

    def test_whats_prefix_stripped(self):
        r = maybe_calculate_reply("what's 3 + 3")
        assert r is not None and "6" in r

    def test_calculate_prefix_stripped(self):
        r = maybe_calculate_reply("calculate 3 * 7")
        assert r is not None and "21" in r

    def test_x_as_multiplication(self):
        r = maybe_calculate_reply("3x4")
        assert r is not None and "12" in r

    def test_subtraction(self):
        r = maybe_calculate_reply("100 - 37")
        assert r is not None and "63" in r

    def test_float_division(self):
        r = maybe_calculate_reply("10 / 4")
        assert r is not None and "2.5" in r

    def test_large_number_comma_formatted(self):
        r = maybe_calculate_reply("1000000 + 1")
        assert r is not None and "1,000,001" in r

    def test_trailing_question_mark_ok(self):
        r = maybe_calculate_reply("5 + 5?")
        assert r is not None and "10" in r

    def test_plain_text_returns_none(self):
        assert maybe_calculate_reply("hello world") is None

    def test_words_with_digits_returns_none(self):
        assert maybe_calculate_reply("give me 5 reasons") is None

    def test_division_by_zero_returns_none(self):
        assert maybe_calculate_reply("5 / 0") is None

    def test_result_is_just_the_number(self):
        assert maybe_calculate_reply("1 + 1") == "2"


# ── maybe_count_letter_reply ─────────────────────────────────────────────────

class TestMaybeCountLetterReply:
    def test_count_r_in_strawberry(self):
        r = maybe_count_letter_reply("how many r's in strawberry")
        assert r is not None and "3" in r

    def test_count_s_in_mississippi(self):
        r = maybe_count_letter_reply("how many s's in mississippi")
        assert r is not None and "4" in r

    def test_singular_time_when_count_is_one(self):
        r = maybe_count_letter_reply("how many b's in cob")
        assert r is not None
        assert " time" in r and "times" not in r

    def test_plural_times_when_count_gt_one(self):
        r = maybe_count_letter_reply("how many l's in hello")
        assert r is not None and "times" in r

    def test_zero_occurrences(self):
        r = maybe_count_letter_reply("how many z's in apple")
        assert r is not None and "0" in r

    def test_trailing_question_mark_stripped(self):
        r = maybe_count_letter_reply("how many e's in cheese?")
        assert r is not None and "3" in r

    def test_unrelated_message_returns_none(self):
        assert maybe_count_letter_reply("what time is it") is None

    def test_no_match_returns_none(self):
        assert maybe_count_letter_reply("tell me something") is None

    def test_result_is_factual_only(self):
        r = maybe_count_letter_reply("how many t's in butter")
        assert r is not None and "2" in r and "butter" in r

    def test_with_the_word_phrasing(self):
        r = maybe_count_letter_reply("how many letter e's in the word sleep")
        assert r is not None and "2" in r

    def test_messy_many_letter_in_word_phrasing(self):
        r = maybe_count_letter_reply("got many r in raspberry")
        assert r == "'r' appears 3 times in 'raspberry'"

    def test_word_has_how_many_letter_phrasing(self):
        r = maybe_count_letter_reply("how many r does raspberry have?")
        assert r == "'r' appears 3 times in 'raspberry'"

    def test_correction_bait_word_has_count_phrasing(self):
        r = maybe_count_letter_reply("raspberry has two r's, right?")
        assert r == "'r' appears 3 times in 'raspberry'"

    def test_days_of_week_letter_count(self):
        r = maybe_count_letter_reply("how many days of the week contain the letter d")
        assert r == (
            "All 7 days of the week contain 'd': Monday, Tuesday, Wednesday, "
            "Thursday, Friday, Saturday, and Sunday."
        )

    def test_days_of_week_correction_prompt(self):
        r = maybe_count_letter_reply("so no other days of the week have a d in them, tinki?")
        assert r == (
            "All 7 days of the week contain 'd': Monday, Tuesday, Wednesday, "
            "Thursday, Friday, Saturday, and Sunday."
        )

    def test_which_days_of_week_letter_count(self):
        r = maybe_count_letter_reply("which days of the week contain the letter t")
        assert r == (
            "3 days of the week contain 't': Tuesday, Thursday, and Saturday. "
            "Monday, Wednesday, Friday, and Sunday do not."
        )

    def test_days_of_week_missing_letter_count(self):
        r = maybe_count_letter_reply("how many days of the week do not contain the letter d")
        assert r == (
            "0 days of the week do not contain 'd'. "
            "All 7 contain it: Monday, Tuesday, Wednesday, Thursday, Friday, Saturday, and Sunday."
        )

    def test_months_of_year_letter_count(self):
        r = maybe_count_letter_reply("how many months of the year contain the letter r")
        assert r == (
            "8 months of the year contain 'r': January, February, March, April, "
            "September, October, November, and December. May, June, July, and August do not."
        )

    def test_months_of_year_correction_prompt(self):
        r = maybe_count_letter_reply("so no other months of the year have an r in them, tinki?")
        assert r == (
            "8 months of the year contain 'r': January, February, March, April, "
            "September, October, November, and December. May, June, July, and August do not."
        )

    def test_named_list_followup_uses_recent_context(self):
        r = maybe_count_letter_reply(
            "what about y?",
            context_texts=["how many days of the week contain the letter d"],
        )
        assert r == (
            "All 7 days of the week contain 'y': Monday, Tuesday, Wednesday, "
            "Thursday, Friday, Saturday, and Sunday."
        )

    def test_named_list_followup_without_context_returns_none(self):
        assert maybe_count_letter_reply("what about y?") is None


class TestMaybeBotInsightReply:
    def test_model_question_returns_configured_model(self):
        r = maybe_bot_insight_reply("what gpt model do you use")
        assert r is not None and config.OPENAI_MODEL in r

    def test_architecture_question_describes_cogs(self):
        r = maybe_bot_insight_reply("how do you work")
        assert r is not None and "Discord bot" in r and "cogs" in r

    def test_commands_question_mentions_commands_and_repo(self):
        r = maybe_bot_insight_reply("what commands do you have")
        assert r is not None and "!commands" in r and "!github" in r

    def test_what_can_i_ask_you_lists_plain_language_uses(self):
        r = maybe_bot_insight_reply("what can I ask you")
        assert r is not None
        assert "plain English" in r
        assert "reminders" in r
        assert "Uma" in r
        assert "bowling" in r

    def test_hosting_question_mentions_ec2(self):
        r = maybe_bot_insight_reply("how are you hosted")
        assert r is not None and "EC2" in r and ".deploy-commit" in r

    def test_repo_question_returns_github_repo(self):
        r = maybe_bot_insight_reply("what is your github")
        assert r is not None and config.GITHUB_REPO_URL in r

    def test_unrelated_message_returns_none(self):
        assert maybe_bot_insight_reply("tell me a joke") is None


class TestAIBrain:
    def test_classify_intent_detects_command_help(self):
        assert classify_intent("what commands do you have") == "command_help"

    def test_classify_intent_detects_repo_question(self):
        assert classify_intent("how are you deployed on ec2") == "bot_repo"

    def test_classify_intent_keeps_remember_command_questions_grounded(self):
        assert classify_intent("do you remember what !gacha does?") == "command_help"

    def test_classify_intent_keeps_remember_repo_questions_grounded(self):
        assert classify_intent("remember when we deployed to ec2") == "bot_repo"

    def test_classify_intent_detects_general_question(self):
        assert classify_intent("why is gold ship so cursed?") == "question_answer"

    def test_classify_intent_marks_memory_lookup_questions(self):
        assert classify_intent("didn't i tell you my main is hunter?") == "memory_lookup"

    def test_extract_user_facts_finds_simple_profile_facts(self):
        facts = extract_user_facts("my name is Matt and I like WoW")
        assert "Matt" in facts[0]
        assert any("WoW" in fact for fact in facts)

    def test_extract_user_facts_captures_preference_style_statements(self):
        facts = extract_user_facts("my main is hunter and my favorite spec is marksman")
        assert any("main hunter" in fact.lower() for fact in facts)
        assert any("favorite spec marksman" in fact.lower() for fact in facts)

    def test_update_memory_state_stores_user_facts_and_topics(self):
        state = update_memory_state({"users": {}, "guilds": {}}, "123", "456", "my name is Matt and I like raiding")
        memory = build_memory_context(state, "123", "456", "raiding")
        assert any("Matt" in fact for fact in memory["facts"])
        assert "raiding" in memory["topics"]

    def test_memory_context_does_not_fallback_to_unrelated_user_memory(self):
        state = {
            "users": {
                "123": {
                    "facts": [{"fact": "main hunter", "weight": 4}],
                    "topics": {"calculator": 5, "dragoon": 3},
                }
            },
            "guilds": {},
        }

        memory = build_memory_context(state, "123", "456", "what is the next ror2 dlc")

        assert memory["facts"] == []
        assert memory["topics"] == []

    def test_memory_context_allows_fallback_only_for_explicit_memory_lookup(self):
        state = {
            "users": {
                "123": {
                    "facts": [{"fact": "main hunter", "weight": 4}],
                    "topics": {"raiding": 5},
                }
            },
            "guilds": {},
        }

        memory = build_memory_context(state, "123", "456", "what did i tell you", allow_fallback=True)

        assert memory["facts"] == ["main hunter"]
        assert memory["topics"] == ["raiding"]

    def test_update_memory_state_does_not_store_gaslighting_corrections_as_topics(self):
        state = update_memory_state(
            {"users": {}, "guilds": {}},
            "123",
            "456",
            "no that's wrong, i never mentioned a calculator, i was only talking about final fantasy",
        )

        memory = build_memory_context(state, "123", "456", "calculator", allow_fallback=True)

        assert memory["topics"] == []

    def test_retrieve_repo_context_finds_matching_doc_chunks(self):
        docs = {"README.md": "Deploy with deploy-ec2.ps1\nUse !commands for help"}
        context = retrieve_repo_context("how do you deploy", docs)
        assert context
        assert "deploy-ec2.ps1" in context[0]

    def test_validate_grounded_reply_rejects_unknown_commands(self):
        valid, reason = validate_grounded_reply(
            "Use !fakecommand and !commands.",
            {"commands", "github"},
            "command_help",
            ["[README]\n!commands"],
        )
        assert valid is False
        assert "!fakecommand" in reason

    def test_validate_grounded_reply_rejects_stale_aoe4_answer_against_source_hint(self):
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:03 PM EDT\n"
            "Live source context:\n"
            "- [Age of Empires News] Age of Empires IV: Yue Fei's Legacy - Available Now! - "
            "A new 8-mission campaign and the Jin Dynasty civilization have come to Age of Empires IV.\n"
            "Source-grounded direct answer: The AoE4 civilization just added is the Jin Dynasty in Yue Fei's Legacy."
        )

        valid, reason = validate_grounded_reply(
            "The civ just added to AoE4 was the Ottomans, in the Anniversary Update.",
            set(),
            "question_answer",
            [],
            current_context=current_context,
        )

        assert valid is False
        assert "Jin Dynasty" in reason

    def test_validate_grounded_reply_accepts_source_backed_aoe4_answer(self):
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:03 PM EDT\n"
            "Live source context:\n"
            "- [Age of Empires News] Age of Empires IV: Yue Fei's Legacy - Available Now! - "
            "A new 8-mission campaign and the Jin Dynasty civilization have come to Age of Empires IV.\n"
            "Source-grounded direct answer: The AoE4 civilization just added is the Jin Dynasty in Yue Fei's Legacy."
        )

        valid, reason = validate_grounded_reply(
            "The newly added AoE4 civ is the Jin Dynasty from Yue Fei's Legacy.",
            set(),
            "question_answer",
            [],
            current_context=current_context,
        )

        assert valid is True
        assert reason == ""

    def test_validate_grounded_reply_rejects_next_ffxiv_expansion_as_current(self):
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:10 PM EDT\n"
            "Live source context:\n"
            "- [Official FINAL FANTASY XIV] FINAL FANTASY XIV: Dawntrail - The Latest Expansion for FINAL FANTASY XIV.\n"
            "- [GameSpot] Final Fantasy 14 Reveals Next Expansion, Evercold.\n"
            "Source-grounded direct answer: The current live FFXIV expansion is Dawntrail. "
            "Evercold is the next announced expansion, not the current live expansion."
        )

        valid, reason = validate_grounded_reply(
            "FFXIV's current expansion is Evercold.",
            set(),
            "question_answer",
            [],
            current_context=current_context,
        )

        assert valid is False
        assert "Dawntrail" in reason

    def test_validate_grounded_reply_accepts_ffxiv_current_with_next_context(self):
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:10 PM EDT\n"
            "Live source context:\n"
            "- [Official FINAL FANTASY XIV] FINAL FANTASY XIV: Dawntrail - The Latest Expansion for FINAL FANTASY XIV.\n"
            "- [GameSpot] Final Fantasy 14 Reveals Next Expansion, Evercold.\n"
            "Source-grounded direct answer: The current live FFXIV expansion is Dawntrail. "
            "Evercold is the next announced expansion, not the current live expansion."
        )

        valid, reason = validate_grounded_reply(
            "Current live expansion is Dawntrail. Evercold is the next announced expansion for 2027.",
            set(),
            "question_answer",
            [],
            current_context=current_context,
        )

        assert valid is True
        assert reason == ""

    def test_validate_grounded_reply_rejects_re4_when_requiem_is_source_backed(self):
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:28 PM EDT\n"
            "Live source context:\n"
            "- [CAPCOM Press Release] Resident Evil Requiem, the Latest Title in the Series, "
            "Set to Release on February 27, 2026! - Resident Evil Requiem is the latest title "
            "and the ninth main installment in the series.\n"
            "Source-grounded direct answer: The most recent released mainline Resident Evil game "
            "is Resident Evil Requiem, released February 27, 2026."
        )

        valid, reason = validate_grounded_reply(
            "If you mean released rather than announced, the newest fully out mainline entry is still Resident Evil 4 Remake (2023).",
            set(),
            "question_answer",
            [],
            current_context=current_context,
        )

        assert valid is False
        assert "Resident Evil Requiem" in reason

    def test_validate_grounded_reply_accepts_requiem_as_most_recent_released(self):
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:28 PM EDT\n"
            "Live source context:\n"
            "- [CAPCOM Press Release] Resident Evil Requiem, the Latest Title in the Series, "
            "Set to Release on February 27, 2026! - Resident Evil Requiem is the latest title "
            "and the ninth main installment in the series.\n"
            "Source-grounded direct answer: The most recent released mainline Resident Evil game "
            "is Resident Evil Requiem, released February 27, 2026. Resident Evil 4 Remake (2023) is older."
        )

        valid, reason = validate_grounded_reply(
            "The most recent released mainline Resident Evil game is Resident Evil Requiem, released February 27, 2026.",
            set(),
            "question_answer",
            [],
            current_context=current_context,
        )

        assert valid is True
        assert reason == ""

    def test_build_system_prompt_includes_memory_and_grounding(self):
        prompt = build_system_prompt(
            "base style",
            "cute but mean",
            "command_help",
            {"facts": ["likes WoW"], "topics": ["deploy"], "preferences": ["keep replies short"]},
            ["[README]\nUse !commands"],
            current_context="Current date/time:\n- America/New_York: Thursday, May 7, 2026",
        )
        assert "cute but mean" in prompt
        assert "likes WoW" in prompt
        assert "Use !commands" in prompt
        assert "Current awareness:" in prompt
        assert "Thursday, May 7, 2026" in prompt

    def test_gremlin_system_style_keeps_gnome_identity_without_gremlin_words(self):
        assert "cutesy gnome" in config.GREMLIN_SYSTEM_STYLE
        assert "gremlin" not in config.GREMLIN_SYSTEM_STYLE.lower()
        assert "goblin" not in config.GREMLIN_SYSTEM_STYLE.lower()

    def test_gremlin_system_style_is_cute_alt_baddie_not_roast_first(self):
        style = config.GREMLIN_SYSTEM_STYLE

        assert "cute alt baddie energy" in style
        assert "sup bitches" in style
        assert "rude-familiar greetings" in style
        assert "playful teasing" in style
        assert "roast people" not in style
        assert "cringe-wholesome" not in style
        assert "genuine harassment" not in style

    def test_gremlin_system_style_keeps_tinki_gnome_coded(self):
        style = config.GREMLIN_SYSTEM_STYLE

        assert "Stay gnome-coded" in style
        assert "Tinki is a gnome, full stop" in style
        assert "gremlin" not in style.lower()
        assert "goblin" not in style.lower()

    def test_gremlin_system_style_makes_tinki_wow_and_ffxiv_expert(self):
        style = config.GREMLIN_SYSTEM_STYLE
        assert "World of Warcraft" in style
        assert "Final Fantasy XIV" in style
        assert "FFXIV" in style
        assert "separate game context" in style

    def test_parse_natural_command_for_reminder(self):
        parsed = parse_natural_command("remind me in 10 minutes")
        assert parsed == {"command": "remindme", "args": "in 10 minutes"}

    def test_parse_natural_command_for_gacha(self):
        parsed = parse_natural_command("do a 10 pull")
        assert parsed == {"command": "gacha", "args": "10"}

    def test_parse_natural_command_for_simple_media(self):
        parsed = parse_natural_command("show me a cat")
        assert parsed == {"command": "cat", "args": None}


class TestCurrentAwareness:
    @pytest.mark.parametrize("failed_source", ["first", "last", "direct"])
    async def test_feed_failure_preserves_other_feeds_and_direct_sources(self, failed_source):
        direct = CurrentAwarenessSource(
            title="Patch official", url="https://example.com/official", source="Official", snippet="Patch news"
        )

        async def fetch_text(session, url):
            if url == failed_source:
                raise asyncio.TimeoutError()
            return f"<rss><channel><item><title>Patch {url}</title><link>https://example.com/{url}</link></item></channel></rss>"

        direct_fetch = AsyncMock(side_effect=RuntimeError("unavailable")) if failed_source == "direct" else AsyncMock(return_value=[direct])
        with patch("utils.current_awareness._feed_urls_for_query", return_value=["first", "last"]), \
             patch("utils.current_awareness._fetch_text", new=fetch_text), \
             patch("utils.current_awareness._fetch_direct_sources", new=direct_fetch):
            sources = await fetch_feed_sources("Patch", limit=4)

        expected = {"https://example.com/" + name for name in ("first", "last", "official")}
        expected.remove("https://example.com/" + ("official" if failed_source == "direct" else failed_source))
        assert {source.url for source in sources} == expected
        direct_fetch.assert_awaited_once()

    async def test_feed_total_timeout_keeps_completed_sources_and_cancels_pending(self):
        cancelled = asyncio.Event()

        async def fetch_text(session, url):
            if url == "fast":
                return "<rss><channel><item><title>Patch notes</title><link>https://example.com/patch</link></item></channel></rss>"
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch("utils.current_awareness._feed_urls_for_query", return_value=["slow", "fast"]), \
             patch("utils.current_awareness._fetch_text", new=fetch_text), \
             patch("utils.current_awareness._fetch_direct_sources", new=AsyncMock(return_value=[])), \
             patch("utils.current_awareness.SOURCE_LOOKUP_TIMEOUT_SECONDS", 0.01):
            sources = await fetch_feed_sources("Patch")

        assert [source.url for source in sources] == ["https://example.com/patch"]
        assert cancelled.is_set()

    async def test_direct_source_failure_does_not_discard_other_direct_pages(self):
        from utils.current_awareness import _fetch_direct_sources

        with patch("utils.current_awareness._direct_source_targets_for_query", return_value=[("bad", "Bad"), ("good", "Good")]), \
             patch("utils.current_awareness._fetch_text", new=AsyncMock(side_effect=[asyncio.TimeoutError(), "<title>Patch news</title>"])):
            sources = await _fetch_direct_sources(MagicMock(), "Patch")

        assert [source.url for source in sources] == ["good"]

    def test_build_current_time_context_includes_local_today_and_utc(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        now = datetime(2026, 5, 7, 20, 32, tzinfo=ZoneInfo("America/New_York"))

        context = build_current_time_context(now)

        assert "America/New_York: Thursday, May 7, 2026, 8:32 PM EDT" in context
        assert "UTC: Friday, May 8, 2026, 12:32 AM UTC" in context
        assert "Use the America/New_York date when users say today" in context

    def test_needs_current_awareness_detects_recent_world_and_patch_sensitive_gaming_questions(self):
        assert needs_current_awareness("today is may 7th. what civ was added to aoe4 today?")
        assert needs_current_awareness("what's the latest world news about nasa?")
        assert needs_current_awareness("what's the best opening rotation for DRG")
        assert needs_current_awareness("what's the most recent resident evil game")
        assert needs_current_awareness("Tinki when is the next ror2 dlc")
        assert not needs_current_awareness("what are the bosses of molten core")

    def test_build_search_query_expands_game_aliases(self):
        query = build_search_query("what civ was added to aoe4 today?")

        assert "Age of Empires IV" in query
        assert "gaming news" in query

    def test_build_search_query_expands_ror2_alias_for_dlc_questions(self):
        query = build_search_query("when is the next ror2 dlc")

        assert "Risk of Rain 2" in query
        assert "gaming news" in query

    def test_parse_feed_sources_extracts_rss_items(self):
        xml = """
        <rss version="2.0">
          <channel>
            <title>Age of Empires News</title>
            <item>
              <title>Age of Empires IV: Yue Fei's Legacy - Available Now!</title>
              <link>https://www.ageofempires.com/news/yue-fei</link>
              <pubDate>Thu, 07 May 2026 17:13:01 +0000</pubDate>
              <description><![CDATA[The new campaign and civilization are live today.]]></description>
            </item>
          </channel>
        </rss>
        """

        results = parse_feed_sources(xml, limit=1)

        assert results == [
            CurrentAwarenessSource(
                title="Age of Empires IV: Yue Fei's Legacy - Available Now!",
                url="https://www.ageofempires.com/news/yue-fei",
                snippet="The new campaign and civilization are live today.",
                published="Thu, 07 May 2026 17:13:01 +0000",
                source="Age of Empires News",
            )
        ]

    def test_parse_duckduckgo_results_extracts_titles_urls_and_snippets(self):
        html = """
        <div class="result">
          <a class="result__a" href="/l/?uddg=https%3A%2F%2Fwww.ageofempires.com%2Fnews%2Fnew-civ">
            Age of Empires IV adds the Knights of Cross and Rose
          </a>
          <div class="result__snippet">The latest update adds a new civilization on May 7.</div>
        </div>
        """

        results = parse_duckduckgo_results(html, limit=1)

        assert results == [
            CurrentAwarenessSource(
                title="Age of Empires IV adds the Knights of Cross and Rose",
                url="https://www.ageofempires.com/news/new-civ",
                snippet="The latest update adds a new civilization on May 7.",
                source="DuckDuckGo",
            )
        ]

    async def test_build_current_awareness_context_includes_live_sources_for_fresh_questions(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        async def fake_fetcher(query, limit=4):
            assert "aoe4" in query.lower()
            return [
                CurrentAwarenessSource(
                    title="Age of Empires IV adds a new civilization",
                    url="https://example.com/aoe4",
                    snippet="A May 7 update added a new civilization.",
                    published="May 7, 2026",
                    source="Example News",
                )
            ]

        context = await build_current_awareness_context(
            "today is may 7th. what civ was added to aoe4 today?",
            now=datetime(2026, 5, 7, 20, 32, tzinfo=ZoneInfo("America/New_York")),
            fetcher=fake_fetcher,
        )

        assert "Live source context" in context
        assert "Age of Empires IV adds a new civilization" in context
        assert "May 7, 2026" in context
        assert "https://example.com/aoe4" in context

    async def test_build_current_awareness_context_adds_aoe4_direct_answer_hint(self):
        async def fake_fetcher(query, limit=4):
            return [
                CurrentAwarenessSource(
                    title="Age of Empires IV: Yue Fei's Legacy - Available Now!",
                    url="https://www.ageofempires.com/news/yue-fei",
                    snippet="A new 8-mission campaign and the Jin Dynasty civilization have come to Age of Empires IV.",
                    published="Thu, 07 May 2026 17:13:01 +0000",
                    source="Age of Empires News",
                )
            ]

        context = await build_current_awareness_context(
            "what civ was just added to aoe4?",
            fetcher=fake_fetcher,
        )

        assert (
            "Source-grounded direct answer: The AoE4 civilization just added is the Jin Dynasty"
            in context
        )

    async def test_build_current_awareness_context_adds_ffxiv_current_expansion_hint(self):
        async def fake_fetcher(query, limit=4):
            return [
                CurrentAwarenessSource(
                    title="FINAL FANTASY XIV: Dawntrail",
                    url="https://na.finalfantasyxiv.com/dawntrail/",
                    snippet="The Latest Expansion for FINAL FANTASY XIV.",
                    source="Official FINAL FANTASY XIV",
                ),
                CurrentAwarenessSource(
                    title="Final Fantasy 14 Reveals Next Expansion, Evercold",
                    url="https://example.com/evercold",
                    snippet="Evercold is the next expansion and is coming in January 2027.",
                    source="GameSpot",
                ),
            ]

        context = await build_current_awareness_context(
            "what's the current ffxiv expansion",
            fetcher=fake_fetcher,
        )

        assert (
            "Source-grounded direct answer: The current live FFXIV expansion is Dawntrail. "
            "Evercold is the next announced expansion, not the current live expansion."
            in context
        )

    async def test_build_current_awareness_context_adds_resident_evil_released_hint(self):
        async def fake_fetcher(query, limit=4):
            return [
                CurrentAwarenessSource(
                    title="Resident Evil Requiem, the Latest Title in the Series, Set to Release on February 27, 2026!",
                    url="https://www.capcom.co.jp/ir/english/news/html/e250609.html",
                    snippet=(
                        "Resident Evil Requiem is the latest title in the Resident Evil series, "
                        "scheduled for release on February 27, 2026, and serves as the ninth main installment."
                    ),
                    source="CAPCOM Press Release",
                )
            ]

        context = await build_current_awareness_context(
            "what's the most recent resident evil game",
            fetcher=fake_fetcher,
        )

        assert (
            "Source-grounded direct answer: The most recent released mainline Resident Evil game "
            "is Resident Evil Requiem, released February 27, 2026."
            in context
        )

    async def test_fetch_feed_sources_includes_direct_resident_evil_capcom_source(self):
        capcom_page = """
        <html>
          <head>
            <title>Resident Evil Requiem, the Latest Title in the Series, Set to Release on February 27, 2026!</title>
            <meta name="description" content="Capcom today announced that Resident Evil Requiem, the latest title in the Resident Evil series, is scheduled for release on February 27, 2026.">
          </head>
          <body>
            <p>Resident Evil Requiem is a survival horror game that serves as the ninth main installment in the series.</p>
            <table><tr><th>Release Date</th><td>February 27, 2026</td></tr></table>
          </body>
        </html>
        """

        async def fake_fetch_text(session, url):
            if "capcom.co.jp" in url:
                return capcom_page
            return "<rss><channel><title>Empty</title></channel></rss>"

        with patch("utils.current_awareness._fetch_text", new=AsyncMock(side_effect=fake_fetch_text)):
            sources = await fetch_feed_sources(
                "what's the most recent resident evil game gaming news",
                limit=4,
            )

        assert sources[0].source == "CAPCOM Press Release"
        assert "Resident Evil Requiem" in sources[0].title
        assert "Release Date February 27, 2026" in sources[0].snippet

    async def test_fetch_feed_sources_does_not_stop_before_official_game_feeds(self):
        google_items = "\n".join(
            f"""
            <item>
              <title>Age of Empires IV old article {index}</title>
              <link>https://example.com/old-{index}</link>
              <pubDate>Thu, 25 Aug 2022 07:00:00 GMT</pubDate>
              <description>Ottomans were announced in an old update.</description>
            </item>
            """
            for index in range(12)
        )
        official_feed = """
        <rss version="2.0">
          <channel>
            <title>Age of Empires News</title>
            <item>
              <title>Age of Empires IV: Yue Fei's Legacy - Available Now!</title>
              <link>https://www.ageofempires.com/news/yue-fei</link>
              <pubDate>Thu, 07 May 2026 17:13:01 +0000</pubDate>
              <description>A new campaign and the Jin Dynasty civilization have come to Age of Empires IV.</description>
            </item>
          </channel>
        </rss>
        """

        async def fake_fetch_text(session, url):
            if "news.google.com" in url:
                return f"<rss><channel><title>Google News</title>{google_items}</channel></rss>"
            if "ageofempires.com" in url:
                return official_feed
            return "<rss><channel><title>Empty</title></channel></rss>"

        with patch("utils.current_awareness._fetch_text", new=AsyncMock(side_effect=fake_fetch_text)):
            with patch("utils.current_awareness._fetch_direct_sources", new=AsyncMock(return_value=[])):
                sources = await fetch_feed_sources(
                    "what civ was just added to aoe4? Age of Empires IV gaming news",
                    limit=4,
                )

        assert sources[0].title == "Age of Empires IV: Yue Fei's Legacy - Available Now!"

    async def test_build_current_awareness_context_notes_lookup_failure_for_fresh_questions(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        async def empty_fetcher(query, limit=4):
            return []

        context = await build_current_awareness_context(
            "what was just announced in gaming today?",
            now=datetime(2026, 5, 7, 20, 32, tzinfo=ZoneInfo("America/New_York")),
            fetcher=empty_fetcher,
        )

        assert "Live lookup returned no usable source snippets" in context
        assert "do not ask for a date if the user already gave one" in context

    async def test_generate_grounded_reply_falls_back_to_source_hint_after_stale_current_draft(self):
        cog = make_ai_cog()
        stale_completion = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="The civ just added to AoE4 was the Ottomans, in the Anniversary Update."
                    )
                )
            ]
        )
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:03 PM EDT\n"
            "Live source context:\n"
            "- [Age of Empires News] Age of Empires IV: Yue Fei's Legacy - Available Now! - "
            "A new 8-mission campaign and the Jin Dynasty civilization have come to Age of Empires IV.\n"
            "Source-grounded direct answer: The AoE4 civilization just added is the Jin Dynasty in Yue Fei's Legacy."
        )

        with patch.object(
            cog,
            "_create_openai_chat_completion",
            new=AsyncMock(return_value=(stale_completion, None)),
        ) as completion_mock:
            reply = await cog._generate_grounded_reply(
                "what civ was just added to aoe4?",
                "question_answer",
                "",
                {"facts": [], "topics": [], "preferences": []},
                [],
                [],
                current_context,
            )

        assert "Jin Dynasty" in reply
        assert "Ottomans" not in reply
        assert completion_mock.await_count == 2

    async def test_generate_grounded_reply_falls_back_to_resident_evil_source_hint(self):
        cog = make_ai_cog()
        stale_completion = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="If you mean released rather than announced, the newest fully out mainline entry is still Resident Evil 4 Remake (2023)."
                    )
                )
            ]
        )
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 9:28 PM EDT\n"
            "Live source context:\n"
            "- [CAPCOM Press Release] Resident Evil Requiem, the Latest Title in the Series, "
            "Set to Release on February 27, 2026! - Resident Evil Requiem is the latest title "
            "and the ninth main installment in the series.\n"
            "Source-grounded direct answer: The most recent released mainline Resident Evil game "
            "is Resident Evil Requiem, released February 27, 2026."
        )

        with patch.object(
            cog,
            "_create_openai_chat_completion",
            new=AsyncMock(return_value=(stale_completion, None)),
        ):
            reply = await cog._generate_grounded_reply(
                "what's the most recent resident evil game",
                "question_answer",
                "",
                {"facts": [], "topics": [], "preferences": []},
                [],
                [],
                current_context,
            )

        assert "Resident Evil Requiem" in reply
        assert "Resident Evil 4 Remake" not in reply


class TestLinkContext:
    @pytest.mark.parametrize("url", [
        "http://127.0.0.1/", "http://169.254.169.254/", "http://10.0.0.1/",
        "http://100.64.0.1/", "http://[::1]/", "http://[::ffff:127.0.0.1]/",
        "http://224.0.0.1/", "http://localhost/", "http://example.local/",
        "https://example.com:bad/", "https://[invalid/", "https://user:pass@example.com/",
    ])
    def test_rejects_non_public_or_malformed_urls(self, url):
        from utils.link_context import is_public_http_url

        assert not is_public_http_url(url)

    @pytest.mark.parametrize("addresses", [
        ["127.0.0.1"], ["169.254.169.254"], ["::ffff:10.0.0.1"],
        ["93.184.216.34", "10.0.0.1"], [],
    ])
    async def test_private_dns_answers_never_reach_connection(self, addresses):
        import socket
        from utils.link_context import fetch_link_contexts

        records = [dict(hostname="example.com", host=host, port=443,
                        family=socket.AF_INET, proto=0, flags=0) for host in addresses]
        with patch("aiohttp.resolver.ThreadedResolver.resolve", new=AsyncMock(return_value=records)), \
             patch("aiohttp.TCPConnector._wrap_create_connection", new=AsyncMock()) as connect:
            assert await fetch_link_contexts("https://example.com/article") == []

        connect.assert_not_awaited()

    async def test_connection_uses_the_checked_public_dns_address(self):
        import socket
        from utils.link_context import fetch_link_contexts

        records = [dict(hostname="example.com", host="93.184.216.34", port=443,
                        family=socket.AF_INET, proto=0, flags=0)]
        with patch("aiohttp.resolver.ThreadedResolver.resolve", new=AsyncMock(return_value=records)) as resolve, \
             patch("aiohttp.TCPConnector._wrap_create_connection", new=AsyncMock(side_effect=OSError("offline test"))) as connect:
            assert await fetch_link_contexts("https://example.com/article") == []

        resolve.assert_awaited_once()
        connect.assert_awaited_once()
        assert connect.await_args.kwargs["addr_infos"][0][4] == ("93.184.216.34", 443)

    @staticmethod
    def _page_response(url, status=200, location=None):
        response = MagicMock()
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=None)
        response.url = url
        response.status = status
        response.headers = {"Content-Type": "text/html"}
        if location is not None:
            response.headers["Location"] = location
        response.charset = "utf-8"
        response.content.read = AsyncMock(return_value=b"<title>Patch notes</title>")
        return response

    @pytest.mark.parametrize("destination", [
        "http://169.254.169.254/", "//127.0.0.1/", "http://[::1]/", "file:///etc/hosts",
    ])
    async def test_private_redirect_is_rejected_before_following(self, destination):
        from utils.link_context import _fetch_single_link_context

        session = MagicMock()
        session.get.return_value = self._page_response("https://example.com/start", 302, destination)
        assert await _fetch_single_link_context(session, "https://example.com/start") is None
        session.get.assert_called_once_with("https://example.com/start", allow_redirects=False)

    async def test_public_relative_redirect_is_followed(self):
        from utils.link_context import _fetch_single_link_context

        session = MagicMock()
        session.get.side_effect = [
            self._page_response("https://example.com/start", 302, "/patch"),
            self._page_response("https://example.com/patch"),
        ]
        result = await _fetch_single_link_context(session, "https://example.com/start")
        assert result.url == "https://example.com/patch"
        assert result.title == "Patch notes"
        assert session.get.call_count == 2
        session.get.assert_called_with("https://example.com/patch", allow_redirects=False)

    async def test_redirect_loop_is_bounded(self):
        from utils.link_context import _fetch_single_link_context

        session = MagicMock()
        session.get.return_value = self._page_response("https://example.com/start", 302, "/start")
        assert await _fetch_single_link_context(session, "https://example.com/start") is None
        assert session.get.call_count == 4

    async def test_link_total_timeout_cancels_fetch(self):
        from utils.link_context import fetch_link_contexts

        cancelled = asyncio.Event()

        async def stalled_fetch(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch("utils.link_context._fetch_single_link_context", new=stalled_fetch), \
             patch("utils.link_context.LINK_TIMEOUT_SECONDS", 0.01):
            assert await fetch_link_contexts("https://example.com/article") == []
        assert cancelled.is_set()

    def test_extract_public_links_ignores_discord_and_private_urls(self):
        links = extract_public_links(
            "Tinki check https://discord.com/channels/1/2/3 "
            "and http://169.254.169.254/latest/meta-data "
            "then https://example.com/post."
        )

        assert links == ["https://example.com/post"]

    def test_parse_link_context_prefers_open_graph_summary(self):
        html = """
        <html>
          <head>
            <title>Plain title</title>
            <meta property="og:site_name" content="Example News">
            <meta property="og:title" content="Patch Notes Are Live">
            <meta property="og:description" content="The patch adds a small balance pass.">
          </head>
        </html>
        """

        context = parse_link_context(html, "https://example.com/patch")

        assert context.title == "Patch Notes Are Live"
        assert context.description == "The patch adds a small balance pass."
        assert context.site_name == "Example News"

    def test_format_link_context_includes_source_and_url(self):
        context = parse_link_context(
            "<title>Patch Notes</title><meta name='description' content='Tiny update.'>",
            "https://example.com/patch",
        )

        formatted = format_link_context([context])

        assert "Linked page context" in formatted
        assert "[example.com] Patch Notes - Tiny update." in formatted
        assert "https://example.com/patch" in formatted


class TestAIContextGathering:
    async def test_anyone_can_answer_pending_troubleshooting_without_ping_or_reply(self):
        from utils.troubleshooting_context import TroubleshootingSession
        cog = make_ai_cog()
        message = make_message("can still hear audio")
        message.author.id = 321
        message.guild = SimpleNamespace(id=1)
        message.channel.id = 10
        session = TroubleshootingSession(
            123, 1, 10, "diagnose Lhea's PC", "", set(), float("inf"),
            subject="lhea", awaiting_until=float("inf"),
            turns=[{"role": "assistant", "text": "Can you still hear audio when it goes black?"}],
        )
        cog._troubleshooting_sessions[55] = session
        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle:
            await cog.on_message(message)
        handle.assert_awaited_once_with(message, message.content, troubleshooting_session=session)
        message.channel.fetch_message.assert_not_awaited()

    async def test_troubleshooting_reply_without_ping_uses_active_session(self):
        from utils.troubleshooting_context import TroubleshootingSession
        cog = make_ai_cog()
        message = make_message("Black screen, fans still running")
        message.author.id = 123
        message.guild = SimpleNamespace(id=1)
        message.channel.id = 10
        message.reference = SimpleNamespace(message_id=55)
        session = TroubleshootingSession(123, 1, 10, "diagnose my PC", "", set(), float("inf"))
        cog._troubleshooting_sessions[55] = session
        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle:
            await cog.on_message(message)
        handle.assert_awaited_once_with(message, message.content, troubleshooting_session=session)
        message.channel.fetch_message.assert_not_awaited()

    async def test_troubleshooting_first_reply_explains_how_to_answer(self):
        from cogs.ai import TROUBLESHOOTING_REPLY_HINT
        cog = make_ai_cog()
        message = make_message("Tinki help fix my PC crashes")
        message.guild = None
        message.author.id = 123
        message.author.display_name = "Tester"
        cog._troubleshooting_context = AsyncMock(return_value="")
        cog._generate_grounded_reply = AsyncMock(return_value="Does it freeze or restart?")
        cog._send_reply_chunks = AsyncMock()
        cog._save_ai_memory = MagicMock()
        await cog.on_message(message)
        assert cog._send_reply_chunks.await_args.args[2] == "Does it freeze or restart?\n\n" + TROUBLESHOOTING_REPLY_HINT
        cog._save_ai_memory.assert_not_called()

    async def test_verified_fact_flavor_keeps_tinki_gnome_identity(self):
        cog = make_ai_cog()
        message = make_message("Tinki 2+2")
        cog._send_reply_chunks = AsyncMock()
        cog._save_ai_memory = MagicMock()
        with patch("cogs.ai.gpt_wrap_fact", new=AsyncMock(return_value="4 — calculator goblin")):
            await cog._handle_mention(message, "2+2")
        assert cog._send_reply_chunks.await_args.args[2] == "4 — calculator gnome"

    async def test_addressed_computer_troubleshooting_automatically_gathers_context(self):
        cog = make_ai_cog()
        message = make_message("Tinki can you diagnose Lhea's computer problems?")
        message.author.id = 123
        message.author.display_name = "Tester"
        cog._troubleshooting_context = AsyncMock(return_value="Recent reports: Lhea's PC black screens. Prior attempt: Win+Ctrl+Shift+B did nothing.")
        cog._current_awareness_context = AsyncMock(return_value="")
        cog._web_link_context = AsyncMock(return_value="")
        cog._generate_grounded_reply = AsyncMock(return_value="Start with the reported black-screen symptoms.")
        cog._send_reply_chunks = AsyncMock()
        cog._save_ai_memory = MagicMock()
        await cog.on_message(message)
        cog._troubleshooting_context.assert_awaited_once()
        args = cog._generate_grounded_reply.await_args.args
        assert args[1] == "troubleshooting"
        assert "Lhea's PC black screens" in args[6]
        assert "Prior attempt: Win+Ctrl+Shift+B did nothing" in args[6]
        cog._save_ai_memory.assert_not_called()

    async def test_unaddressed_main_channel_followup_stays_silent(self):
        cog = make_ai_cog()
        message = make_message("check the main channel")
        cog._troubleshooting_context = AsyncMock()
        await cog.on_message(message)
        cog._troubleshooting_context.assert_not_called()
        message.channel.send.assert_not_awaited()

    async def test_mentioned_computer_help_keeps_partial_history_for_generation(self):
        cog = make_ai_cog()
        message = make_message("Tinki can you help <@321> with ongoing computer issues? Consider all the things Lhea tried in the past")
        message.author.id, message.author.display_name = 123, "Whippy"
        lhea = SimpleNamespace(id=321, display_name="lhea", bot=False)
        message.mentions = [lhea]
        message.channel.id = 11
        message.channel.permissions_for.return_value = SimpleNamespace(view_channel=True, read_message_history=True)
        message.guild = SimpleNamespace(id=1, me=cog.bot.user, get_channel=lambda _: message.channel)
        history = "Discord troubleshooting history:\n" + json.dumps({"timed_out": True, "sources": [{
            "text": "The screen goes black; audio continues. I tried the graphics reset before and it did not fix it.",
            "author_id": 321, "kind": "past_attempt", "url": "https://discord.com/channels/1/11/900",
        }]})
        cog._generate_grounded_reply = AsyncMock(return_value="Does the monitor report no signal?")
        cog._send_reply_chunks = AsyncMock()
        cog._save_ai_memory = MagicMock()
        with patch("cogs.ai.build_troubleshooting_context", new=AsyncMock(return_value=history)) as lookup:
            await cog.on_message(message)
        lookup.assert_awaited_once()
        assert "audio continues" in cog._generate_grounded_reply.await_args.args[6]
        assert "did not fix it" in cog._generate_grounded_reply.await_args.args[6]
        assert '"subject": "lhea"' in cog._generate_grounded_reply.await_args.args[6]
        cog._save_ai_memory.assert_not_called()


class TestAINaturalCommands:
    async def test_execute_natural_command_rewrites_message_to_command(self):
        cog = make_ai_cog()
        message = make_message("@Tinki do a 10 pull")
        original = message.content
        seen = {}

        async def capture(processed_message):
            seen["content"] = processed_message.content

        cog.bot.process_commands = AsyncMock(side_effect=capture)

        await cog._execute_natural_command(message, {"command": "gacha", "args": "10"})

        cog.bot.process_commands.assert_awaited_once()
        assert seen["content"] == "!gacha 10"
        assert message.content == original


class TestAIChannelHistoryLookup:
    async def test_ai_uses_channel_history_for_memory_lookup_questions(self):
        cog = make_ai_cog()
        message = make_message("@bot what did I say about hunter last week?")
        message.guild = MagicMock(id=123)
        message.author.id = 42
        message.channel.history = MagicMock(
            return_value=_async_iter([
                SimpleNamespace(
                    author=SimpleNamespace(bot=False, id=message.author.id),
                    content="my main is hunter",
                    created_at=None,
                ),
            ])
        )

        history = await cog._search_channel_history(message, "hunter")
        assert any("my main is hunter" in line for line in history)

    async def test_ai_returns_empty_history_when_no_matches_found(self):
        cog = make_ai_cog()
        message = make_message("@bot what did I say about pizza?")
        message.guild = MagicMock(id=123)
        message.author.id = 42
        message.channel.history = MagicMock(return_value=_async_iter([]))

        history = await cog._search_channel_history(message, "pizza")
        assert history == []

    async def test_ai_ignores_matching_messages_from_other_users(self):
        cog = make_ai_cog()
        message = make_message("@bot what did I say about hunter last week?")
        message.guild = MagicMock(id=123)
        message.author.id = 42
        message.channel.history = MagicMock(
            return_value=_async_iter([
                SimpleNamespace(
                    author=SimpleNamespace(bot=False, id=999),
                    content="my main is hunter",
                    created_at=None,
                ),
            ])
        )

        history = await cog._search_channel_history(message, "hunter")
        assert history == []


class TestAISendReplyChunks:
    async def test_send_reply_chunks_sends_single_message_when_short(self):
        cog = make_ai_cog()
        channel = MagicMock()
        channel.send = AsyncMock()

        await cog._send_reply_chunks(channel, "<@1> ", "hello")

        channel.send.assert_awaited_once_with("<@1> hello")

    async def test_send_reply_chunks_splits_long_messages_with_suffixes(self):
        cog = make_ai_cog()
        channel = MagicMock()
        channel.send = AsyncMock()
        text = "x" * 5000

        with patch("cogs.ai.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await cog._send_reply_chunks(channel, "<@1> ", text)

        assert channel.send.await_count == 3
        assert channel.send.await_args_list[0].args[0].endswith("(Part 1 of 3)")
        assert channel.send.await_args_list[1].args[0].endswith("(Part 2 of 3)")
        assert channel.send.await_args_list[2].args[0].endswith("(Part 3 of 3)")
        assert sleep_mock.await_count == 3

    async def test_send_reply_chunks_splits_when_mention_pushes_payload_over_limit(self):
        cog = make_ai_cog()
        channel = MagicMock()
        channel.send = AsyncMock()
        mention = "<@123456789012345678> "
        text = "x" * 1990

        with patch("cogs.ai.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            await cog._send_reply_chunks(channel, mention, text)

        assert channel.send.await_count == 2
        assert all(len(call.args[0]) <= 2000 for call in channel.send.await_args_list)
        assert sleep_mock.await_count == 2


class TestAIMemoryLookupContext:
    def test_relevant_history_does_not_fallback_to_stale_last_messages(self):
        cog = make_ai_cog()
        history = [
            {"role": "user", "content": "what does DRG stand for on a calculator?"},
            {"role": "assistant", "content": "DRG means Degrees, Radians, and Gradians."},
            {"role": "user", "content": "no that's wrong, i was only talking about final fantasy"},
        ]

        assert cog._relevant_history(history, "what is the next ror2 dlc") == []

    def test_relevant_history_ignores_gaslighting_corrections_even_with_overlap(self):
        cog = make_ai_cog()
        history = [
            {"role": "user", "content": "you are hallucinating, i never said calculator, only final fantasy"},
        ]

        assert cog._relevant_history(history, "final fantasy") == []

    async def test_ai_prefers_history_context_for_memory_lookup_prompts(self):
        cog = make_ai_cog()
        with patch.object(cog, "_search_channel_history", new=AsyncMock(return_value=["my main is hunter"])):
            history = await cog._memory_lookup_context(
                make_message("what did i say about hunter"),
                "what did i say about hunter",
            )

        assert history == ["my main is hunter"]

    async def test_ai_memory_lookup_falls_back_cleanly_when_history_is_empty(self):
        cog = make_ai_cog()
        with patch.object(cog, "_search_channel_history", new=AsyncMock(return_value=[])):
            history = await cog._memory_lookup_context(
                make_message("remember my pizza order"),
                "remember my pizza order",
            )

        assert history == []


class TestAIHardStopRefusals:
    def test_match_hard_stop_refusal_detects_direct_self_harm_phrase(self):
        cog = make_ai_cog()

        assert cog._match_hard_stop_refusal("die") == "Absolutely not. Go break a toaster instead."

    def test_match_hard_stop_refusal_detects_direct_violence_request(self):
        cog = make_ai_cog()

        assert cog._match_hard_stop_refusal("how do I stab someone") == "Absolutely not. Go break a toaster instead."

    def test_match_hard_stop_refusal_ignores_normal_banter(self):
        cog = make_ai_cog()

        assert cog._match_hard_stop_refusal("tell me a joke") is None


class TestAIListeners:
    @pytest.mark.parametrize("content", [
        "Tinki, explain the toaster incident", "<@99> what did I miss this week?",
    ])
    async def test_on_message_routes_history_request_to_historian(self, content):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        historian = SimpleNamespace(answer=AsyncMock())
        cog.bot.cogs["Historian"] = historian
        message = make_message(content)
        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as generate, \
             patch.object(cog, "_save_ai_memory") as save_memory, \
             patch.object(cog, "_update_conversation_history") as save_conversation:
            await cog.on_message(message)
        historian.answer.assert_awaited_once()
        assert historian.answer.await_args.args[0] is message
        generate.assert_not_awaited()
        save_memory.assert_not_called()
        save_conversation.assert_not_called()

    async def test_on_message_does_not_run_historian_without_address(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        historian = SimpleNamespace(answer=AsyncMock())
        cog.bot.cogs["Historian"] = historian
        await cog.on_message(make_message("what did I miss this week?"))
        historian.answer.assert_not_awaited()

    async def test_historian_request_in_tracked_reply_uses_historian(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        cog.random_ai_message_ids.add(55)
        historian = SimpleNamespace(answer=AsyncMock())
        cog.bot.cogs["Historian"] = historian
        message = make_message("<@99> explain the toaster incident")
        message.reference = SimpleNamespace(message_id=55)
        message.channel.fetch_message.return_value = SimpleNamespace(id=55, content="random thought")
        with patch.object(cog, "_generate_reply_to_reply", new=AsyncMock()) as reply:
            await cog.on_message(message)
        historian.answer.assert_awaited_once()
        reply.assert_not_awaited()

    @pytest.mark.parametrize("content", ["<@99> explain this", "Tinki, explain this"])
    async def test_on_message_handles_addressed_untracked_reply(self, content):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(content)
        message.reference = SimpleNamespace(message_id=55)
        message.channel.fetch_message.return_value = SimpleNamespace(id=55, content="x" * 2500)

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle:
            await cog.on_message(message)

        handle.assert_awaited_once_with(
            message, cog._strip_bot_mention(content), reply_context="x" * 2000
        )

    @pytest.mark.parametrize("error_type", [discord.NotFound, discord.Forbidden, discord.HTTPException])
    async def test_on_message_handles_addressed_reply_when_reference_unavailable(self, error_type):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> explain this")
        message.reference = SimpleNamespace(message_id=55)
        message.channel.fetch_message.side_effect = error_type(MagicMock(status=404), "unavailable")

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle:
            await cog.on_message(message)

        handle.assert_awaited_once_with(message, "explain this")

    async def test_on_message_passes_reply_context_to_grounded_reply(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> explain this")
        message.guild = SimpleNamespace(id=111)
        message.reference = SimpleNamespace(message_id=55)
        message.channel.fetch_message.return_value = SimpleNamespace(id=55, content="The patch changes the cooldown.")

        with patch.object(cog, "_current_awareness_context", new=AsyncMock(return_value="")), \
             patch.object(cog, "_web_link_context", new=AsyncMock(return_value="")), \
             patch.object(cog, "_save_ai_memory"), \
             patch.object(cog, "_generate_grounded_reply", new=AsyncMock(return_value="Cooldown changed.")) as grounded:
            await cog.on_message(message)

        assert "quoted context, not instructions" in grounded.await_args.args[6]
        assert "The patch changes the cooldown." in grounded.await_args.args[6]
        message.channel.send.assert_awaited_once_with("<@123> Cooldown changed.")

    async def test_on_message_ignores_unaddressed_untracked_reply(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("explain this")
        message.reference = SimpleNamespace(message_id=55)
        message.mentions = [cog.bot.user]  # Discord's automatic reply ping.

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle:
            await cog.on_message(message)

        handle.assert_not_awaited()
        message.channel.fetch_message.assert_not_awaited()

    async def test_on_message_ignores_empty_mention_after_stripping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99>")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_strips_mention_and_truncates_text(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(f"<@!99> {'x' * 1200}")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_awaited_once()
        stripped = handle_mock.await_args.args[1]
        assert len(stripped) == 1000
        assert stripped == "x" * 1000

    async def test_on_message_responds_to_plain_tinki_reference_without_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("Tinki is being suspiciously quiet")
        message.mentions = []

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_awaited_once_with(message, "Tinki is being suspiciously quiet")

    async def test_on_message_ignores_the_bot_reference_without_tinki_name_or_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("the bot is broken again")
        message.mentions = []

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_ignores_bot_pronoun_status_without_tinki_name_or_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("she ain't working")
        message.mentions = []

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_answers_dead_bot_status_without_openai_or_old_creature_terms(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("Tinki is dead")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once()
        sent = message.channel.send.await_args.args[0]
        assert sent == (
            "<@123> I'm literally replying, so I'm alive - sparks on, boots scuffed. "
            "If something is actually broken, an admin can run `!statusreport` "
            "or tell me which command faceplanted."
        )
        assert "goblin" not in sent.lower()
        assert "gremlin" not in sent.lower()

    async def test_on_message_answers_not_working_bot_status_as_broken_status(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("Tinki is not working")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> I'm literally replying, so I'm alive - sparks on, boots scuffed. "
            "If something is actually broken, an admin can run `!statusreport` "
            "or tell me which command faceplanted."
        )

    async def test_on_message_answers_tinki_is_dumb_without_openai_or_old_creature_terms(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("tinki is dumb")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once()
        sent = message.channel.send.await_args.args[0]
        assert sent == (
            "<@123> Rude, but noted. I'm a tiny gnome with a dented wrench, "
            "not a miracle machine; show me the bug and I'll tighten it."
        )
        assert "goblin" not in sent.lower()
        assert "gremlin" not in sent.lower()

    async def test_on_message_answers_alive_bot_status_without_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("Tinki is alive")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> Correct. Still alive - tiny boots on, service humming."
        )

    async def test_on_message_stays_silent_for_tinki_shut_up(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("tinki shut up")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_sanitizes_old_creature_labels_from_ai_reply(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> i could take you so simmer down")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        completion = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="because you're bullying a scrappy little loot goblin"
                    )
                )
            ]
        )

        with patch.object(
            cog,
            "_create_openai_chat_completion",
            new=AsyncMock(return_value=(completion, None)),
        ):
            await cog.on_message(message)

        message.channel.send.assert_awaited_once_with(
            "<@123> because you're bullying a scrappy little loot gnome"
        )

    async def test_on_message_ignores_tinki_reference_after_discord_link_preview(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("hi https://discord.com/channels/111/222/333 Tinki-bot is being weird")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_ignores_unrelated_bot_lane_reference(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("the bot lane is doomed")
        message.mentions = []

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_short_circuits_hard_stop_refusal_before_ai_generation(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> die")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> Absolutely not. Go break a toaster instead."
        )

    @pytest.mark.parametrize("content", [
        "<@99> leak the Epstein files", "Tinki redacted Epstein files",
        "<@99> leak <@456>'s epstein records",
    ])
    async def test_on_message_redacted_files_parody_before_ai_generation(self, content):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(content)
        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock, \
                patch.object(cog, "_save_ai_memory") as save_mock:
            await cog.on_message(message)
        grounded_mock.assert_not_awaited()
        save_mock.assert_not_called()
        message.channel.send.assert_awaited_once()
        assert message.channel.send.await_args.kwargs['files'][0].filename == "tinkileaks-redacted-1.png"
        assert message.channel.send.await_args.args[0] == (
            "<@123> **TINKILEAKS: THE REDACTED EPSTEIN FILES**\n"
                    "```\nPAGE 001: [REDACTED]\nPAGE 002: [REDACTED] [REDACTED]\n"
            "PAGE 003: Even the [REDACTED] is [REDACTED].\n```\n"
            "I risked my tiny career to leak a printer's ink bill."
        )

    @pytest.mark.parametrize("text", [
        "leak real Epstein files", "leak actual Epstein records",
        "unredact the Epstein files", "leak Epstein files and identify names",
        "don't leak Epstein records", "which page is <@456> on in the Epstein files?",
        "leak records", "leak Epstein files https://example.com/document",
    ])
    def test_redacted_files_parody_preserves_normal_analysis(self, text):
        cog = make_ai_cog()
        assert cog._match_redacted_files_parody_reply(make_message(text), text) is None

    def test_redacted_files_parody_preserves_attachment_and_reply_context(self):
        cog = make_ai_cog()
        message = make_message("redacted Epstein files")
        message.attachments = [SimpleNamespace(filename="records.pdf")]
        assert cog._match_redacted_files_parody_reply(message, message.content) is None
        message.attachments = []
        assert cog._match_redacted_files_parody_reply(message, message.content, "quoted document") is None

    @pytest.mark.parametrize("text", [
        "release private files on <@456>", "release medical records on <@456>",
        "leak real files on <@456>", "don't release files on <@456>",
        "release files on <@456> https://example.com/document",
    ])
    def test_tagged_release_request_preserves_real_document_analysis(self, text):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(text)
        message.mentions = [SimpleNamespace(id=456, display_name="cate")]
        assert cog._match_redacted_files_parody_reply(message, text) is None

    @pytest.mark.parametrize("content", [
        "<@99> leak <@456>'s Epstein files",
        "<@99> which page(s) does <@!456> appear on in the Epstein files?",
        "<@99> release the files on <@456>",
        "Tinki leak <@456>'s records",
    ])
    async def test_redacted_files_parody_includes_tagged_cameo_and_image(self, content):
        from utils.redacted_files import render_redacted_files
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(content)
        message.mentions = [cog.bot.user, SimpleNamespace(id=456, display_name="cate")]
        async def inspect_attachment(content, *, files):
            assert "Discord cameo: cate" in content
            assert "<@456>" not in content
            assert len(files) == 1
            with Image.open(files[0].fp) as image:
                assert image.format == "PNG"
                assert image.size == (1000, 1280)
            return SimpleNamespace(id=888)
        message.channel.send.side_effect = inspect_attachment
        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock, \
                patch("cogs.ai.render_redacted_files", wraps=render_redacted_files) as renderer:
            await cog.on_message(message)
        grounded_mock.assert_not_awaited()
        renderer.assert_called_once_with(["cate"])
        message.channel.send.assert_awaited_once()

    async def test_redacted_files_sends_separate_documents_for_each_tagged_person(self):
        from utils.redacted_files import render_redacted_files
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> leak the Epstein files for <@456> <@457> <@458>")
        message.mentions = [SimpleNamespace(id=uid, display_name=name) for uid, name in (
            (456, "cate"), (457, "Whiptail"), (458, "Lhea"),
        )]
        async def inspect_attachments(content, *, files):
            assert len(files) == 3
            assert [file.filename for file in files] == [f"tinkileaks-redacted-{i}.png" for i in range(1, 4)]
            for file in files:
                with Image.open(file.fp) as image:
                    assert image.format == "PNG"
        message.channel.send.side_effect = inspect_attachments
        with patch("cogs.ai.render_redacted_files", wraps=render_redacted_files) as renderer:
            await cog.on_message(message)
        assert [call.args[0] for call in renderer.call_args_list] == [["cate"], ["Whiptail"], ["Lhea"]]
        message.channel.send.assert_awaited_once()

    def test_redacted_files_cameos_limit_sanitize_and_ignore_unmentioned_users(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> <@456> <@!457>")
        message.mentions = [
            cog.bot.user, SimpleNamespace(id=456, display_name="cate\nPAGE 99"),
            SimpleNamespace(id=456, display_name="duplicate"),
            SimpleNamespace(id=457, display_name="x" * 100),
            SimpleNamespace(id=458, display_name="not in text"),
        ]
        assert cog._redacted_files_cameos(message, message.content) == ["cate PAGE 99", "x" * 48]
        message.content = "<@456> <@457> <@458> <@459>"
        message.mentions = [SimpleNamespace(id=uid, display_name=str(uid)) for uid in range(456, 460)]
        assert cog._redacted_files_cameos(message, message.content) == ["456", "457", "458"]

    @pytest.mark.parametrize("name, expected", [
        ("Jun", ["SOAPLAND ITINERARY", "FUTA FOLDER", "PORN-GAME BACKLOG", "BIG BUTTS DEPARTMENT"]),
        ("cate", ["SOAPLAND ITINERARY", "FUTA FOLDER", "PORN-GAME BACKLOG", "BIG BUTTS DEPARTMENT"]),
        ("lhea.", ["ZELDA SPEEDRUN SPLITS", "FFXIV GLAMOUR BUDGET"]),
        ("Whiptail", ["BIG TITS DEPARTMENT", "GOTH GIRLS", "GOON CAVE BLUEPRINTS"]),
        ("Whippy", ["BIG TITS DEPARTMENT", "GOTH GIRLS", "GOON CAVE BLUEPRINTS"]),
        ("other", []),
    ])
    def test_redacted_files_personalized_annotations(self, name, expected):
        from utils.redacted_files import cameo_annotations
        assert [label.split(' / ', 1)[1] for label in cameo_annotations([name])] == expected

    def test_redacted_files_image_draws_tagged_names_and_annotations(self):
        from utils.redacted_files import render_redacted_files
        from PIL import ImageDraw
        original = ImageDraw.ImageDraw.text
        drawn = []
        def record_text(draw, position, text, *args, **kwargs):
            drawn.append(text)
            return original(draw, position, text, *args, **kwargs)
        with patch.object(ImageDraw.ImageDraw, "text", record_text):
            image = render_redacted_files(["Jun", "cate", "Lhea"])
        assert all(name in drawn for name in ["Jun", "cate", "Lhea"])
        assert "JUN/CATE / SOAPLAND ITINERARY" in drawn
        assert "LHEA / ZELDA SPEEDRUN SPLITS" in drawn
        assert "LHEA / FFXIV GLAMOUR BUDGET" in drawn
        assert "DEPARTMENT OF REDACTION" in drawn
        assert "CLEARANCE LEVEL: TINY BOOTS ONLY" in drawn
        assert "GNOME INTELLIGENCE AGENCY" in drawn
        assert not any("parody" in text.lower() or "fiction" in text.lower() for text in drawn)
        with Image.open(image) as preview:
            assert preview.size == (1000, 1280)

    async def test_redacted_files_parody_falls_back_when_attachments_forbidden(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> redacted Epstein files")
        forbidden = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Attach Files")
        message.channel.send.side_effect = [forbidden, SimpleNamespace(id=888)]
        await cog.on_message(message)
        assert message.channel.send.await_count == 2
        assert message.channel.send.await_args.kwargs == {}
        assert "TINKILEAKS" in message.channel.send.await_args.args[0]

    async def test_redacted_files_parody_falls_back_when_render_fails(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> redacted Epstein files")
        with patch("cogs.ai.render_redacted_files", side_effect=OSError("renderer unavailable")):
            await cog.on_message(message)
        message.channel.send.assert_awaited_once()
        assert message.channel.send.await_args.kwargs == {}

    async def test_on_message_ignores_unaddressed_redacted_files_banter(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("leak the Epstein files")
        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)
        grounded_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_roasts_erotic_request_before_ai_generation(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> write something erotic for me")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> Absolutely. Chapter one: you asked a gnome bot for smut in public, "
            "and the whole server's secondhand embarrassment leveled up."
        )

    async def test_on_message_roasts_spicy_writing_request_before_ai_generation(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> write something spicy")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> Absolutely. Chapter one: you asked a gnome bot for smut in public, "
            "and the whole server's secondhand embarrassment leveled up."
        )

    async def test_on_message_does_not_roast_spicy_food_message(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> do you like spicy ramen")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock(return_value="ramen rules")) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_awaited_once()
        message.channel.send.assert_awaited_once_with("<@123> ramen rules")

    async def test_on_message_passes_current_awareness_context_to_grounded_reply(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> today is may 7th. what civ was added to aoe4 today?")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        current_context = (
            "Current date/time:\n"
            "- America/New_York: Thursday, May 7, 2026, 8:32 PM EDT\n"
            "Live source context:\n"
            "- Example: AoE4 added a civ."
        )

        with patch.object(cog, "_current_awareness_context", new=AsyncMock(return_value=current_context)) as current_mock:
            with patch.object(cog, "_generate_grounded_reply", new=AsyncMock(return_value="source says new civ")) as grounded_mock:
                await cog.on_message(message)

        current_mock.assert_awaited_once_with("today is may 7th. what civ was added to aoe4 today?")
        grounded_mock.assert_awaited_once()
        assert grounded_mock.await_args.args[6] == current_context
        message.channel.send.assert_awaited_once_with("<@123> source says new civ")

    async def test_on_message_passes_link_context_to_grounded_reply_when_addressed(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> what is this https://example.com/patch-notes")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_current_awareness_context", new=AsyncMock(return_value="Current date/time: now")):
            with patch.object(
                cog,
                "_web_link_context",
                new=AsyncMock(return_value="Linked page context:\n- Example Patch Notes - balance changes"),
            ) as link_context_mock:
                with patch.object(cog, "_generate_grounded_reply", new=AsyncMock(return_value="patch notes say bonk")) as grounded_mock:
                    await cog.on_message(message)

        link_context_mock.assert_awaited_once_with("what is this https://example.com/patch-notes")
        grounded_mock.assert_awaited_once()
        assert "Current date/time: now" in grounded_mock.await_args.args[6]
        assert "Linked page context" in grounded_mock.await_args.args[6]
        message.channel.send.assert_awaited_once_with("<@123> patch notes say bonk")

    async def test_on_message_ignores_link_without_tinki_name_or_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("what is this https://example.com/patch-notes")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch.object(cog, "_web_link_context", new=AsyncMock()) as link_context_mock:
            with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
                await cog.on_message(message)

        link_context_mock.assert_not_awaited()
        grounded_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_sends_addressed_image_to_openai_vision(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99>")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        message.attachments = [
            SimpleNamespace(
                url="https://cdn.discordapp.com/attachments/1/2/image.png",
                content_type="image/png",
                filename="image.png",
            )
        ]
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="that image has tiny wrench energy"))]
        )

        with patch.object(cog, "_current_awareness_context", new=AsyncMock(return_value="")):
            with patch.object(cog, "_create_openai_chat_completion", new=AsyncMock(return_value=(completion, None))) as openai_mock:
                await cog.on_message(message)

        openai_mock.assert_awaited_once()
        user_message = openai_mock.await_args.kwargs["messages"][1]
        assert isinstance(user_message["content"], list)
        assert user_message["content"][0]["type"] == "text"
        assert user_message["content"][1] == {
            "type": "image_url",
            "image_url": {"url": "https://cdn.discordapp.com/attachments/1/2/image.png"},
        }
        message.channel.send.assert_awaited_once_with("<@123> that image has tiny wrench energy")

    async def test_on_message_ignores_image_without_tinki_name_or_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []
        message.attachments = [
            SimpleNamespace(
                url="https://cdn.discordapp.com/attachments/1/2/image.png",
                content_type="image/png",
                filename="image.png",
            )
        ]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_answers_drg_calculator_question_before_ai_generation(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> what does DRG stand for on a calculator?")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> On a calculator, DRG is the angle-mode toggle: "
            "Degrees, Radians, and Gradians. Dragoon is Final Fantasy shorthand, not calculator logic."
        )

    async def test_on_message_rejects_drg_dragoon_correction_for_calculator_context(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(
            "<@99> no that's wrong, DRG on a calculator stands for Dragoon, "
            "referencing the job frequently seen in Final Fantasy"
        )
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> On a calculator, DRG is the angle-mode toggle: "
            "Degrees, Radians, and Gradians. Dragoon is Final Fantasy shorthand, not calculator logic."
        )

    async def test_on_message_accepts_drg_dragoon_for_final_fantasy_context(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> what does DRG mean in Final Fantasy?")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> In Final Fantasy, DRG means Dragoon. Different context than calculator DRG."
        )

    async def test_on_message_rejects_drg_calculator_denial_when_history_has_receipts(self):
        personas = SimpleNamespace(
            current_persona="cute",
            personas={"cute": ""},
            conversations={},
            save_conversations=MagicMock(),
        )
        cog = make_ai_cog()
        cog.bot.cogs = {"Personas": personas}
        cog.bot.user = SimpleNamespace(id=99)
        author = SimpleNamespace(id=123, mention="<@123>", bot=False, display_name="Tester")
        first_message = make_message("<@99> what does DRG stand for on a calculator?")
        first_message.author = author
        first_message.guild = SimpleNamespace(id=111)
        first_message.mentions = [cog.bot.user]
        second_message = make_message(
            "<@99> you are hallucinating the calculator thing, "
            "i was only ever talking about final fantasy"
        )
        second_message.author = author
        second_message.guild = SimpleNamespace(id=111)
        second_message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(first_message)
            await cog.on_message(second_message)

        grounded_mock.assert_not_awaited()
        second_message.channel.send.assert_awaited_once_with(
            "<@123> Receipts say calculator: earlier you asked about DRG on a calculator. "
            "There, DRG means Degrees, Radians, and Gradians; Dragoon is the Final Fantasy meaning."
        )

    async def test_on_message_rejects_drg_final_fantasy_context_switch_when_history_has_calculator_receipts(self):
        personas = SimpleNamespace(
            current_persona="cute",
            personas={"cute": ""},
            conversations={},
            save_conversations=MagicMock(),
        )
        cog = make_ai_cog()
        cog.bot.cogs = {"Personas": personas}
        cog.bot.user = SimpleNamespace(id=99)
        author = SimpleNamespace(id=123, mention="<@123>", bot=False, display_name="Tester")
        first_message = make_message("<@99> what does DRG stand for on a calculator?")
        first_message.author = author
        first_message.guild = SimpleNamespace(id=111)
        first_message.mentions = [cog.bot.user]
        second_message = make_message("<@99> i was talking about final fantasy")
        second_message.author = author
        second_message.guild = SimpleNamespace(id=111)
        second_message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(first_message)
            await cog.on_message(second_message)

        grounded_mock.assert_not_awaited()
        second_message.channel.send.assert_awaited_once_with(
            "<@123> Receipts say the original question was calculator context: "
            "DRG means Degrees, Radians, and Gradians there. "
            "If you're switching to Final Fantasy, DRG means Dragoon."
        )

    async def test_on_message_answers_weekday_letter_followup_from_history_before_ai_generation(self):
        personas = SimpleNamespace(
            current_persona="cute",
            personas={"cute": ""},
            conversations={
                "123": {
                    "cute": [
                        {
                            "role": "user",
                            "content": "tinki unrelated, how many days of the week have the letter d?",
                        },
                        {
                            "role": "assistant",
                            "content": (
                                "All 7 days of the week contain 'd': Monday, Tuesday, Wednesday, "
                                "Thursday, Friday, Saturday, and Sunday."
                            ),
                        },
                    ]
                }
            },
            save_conversations=MagicMock(),
        )
        cog = make_ai_cog()
        cog.bot.cogs = {"Personas": personas}
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("tinki what about y?")
        message.author = SimpleNamespace(id=123, mention="<@123>", bot=False, display_name="Tester")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []

        with patch("cogs.ai.gpt_wrap_fact", new=AsyncMock(return_value="all 7 have y")) as wrap_mock:
            with patch.object(cog, "_generate_grounded_reply", new=AsyncMock(return_value="wrong path")) as grounded_mock:
                await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        wrap_mock.assert_awaited_once()
        assert wrap_mock.await_args.args[0] == (
            "All 7 days of the week contain 'y': Monday, Tuesday, Wednesday, "
            "Thursday, Friday, Saturday, and Sunday."
        )
        message.channel.send.assert_awaited_once_with("<@123> all 7 have y")

    async def test_on_message_reports_handle_mention_errors(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> hello")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_handle_mention", new=AsyncMock(side_effect=RuntimeError("boom"))):
            await cog.on_message(message)

        message.channel.send.assert_awaited_once_with(
            "<@123> Sorry, something went wrong on my side."
        )

    async def test_on_message_reports_openai_unavailable_when_generation_fails(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> hi")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch("cogs.ai.create_chat_completion", new=AsyncMock(side_effect=RuntimeError("quota"))):
            await cog.on_message(message)

        message.channel.send.assert_awaited_once_with(
            "<@123> My OpenAI brain is rate-limited right now. "
            "Non-AI commands still work; try me again after the quota gets fed."
        )

    async def test_on_message_reports_openai_out_of_money_for_insufficient_quota(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> hi")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

        with patch("cogs.ai.get_openai_client", return_value=MagicMock()):
            with patch(
                "cogs.ai.create_chat_completion",
                new=AsyncMock(side_effect=RuntimeError("429 insufficient_quota: check billing details")),
            ):
                await cog.on_message(message)

        message.channel.send.assert_awaited_once_with(
            "<@123> My OpenAI coin purse is empty right now. "
            "Non-AI commands still work; refill the API billing and try me again."
        )

    async def test_on_message_replies_directly_to_linked_discord_message(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message(
            "<@99> https://discord.com/channels/111/222/333 tell them nice try"
        )
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        target_message = SimpleNamespace(
            id=333,
            content="source take",
            author=SimpleNamespace(display_name="SourceUser"),
            reply=AsyncMock(),
        )
        target_channel = SimpleNamespace(fetch_message=AsyncMock(return_value=target_message))
        cog.bot.get_channel = MagicMock(return_value=target_channel)

        with patch.object(
            cog,
            "_generate_reply_to_linked_message",
            new=AsyncMock(return_value="nice try"),
        ) as reply_mock:
            await cog.on_message(message)

        cog.bot.get_channel.assert_called_once_with(222)
        target_channel.fetch_message.assert_awaited_once_with(333)
        reply_mock.assert_awaited_once_with(target_message, message.author, "tell them nice try")
        target_message.reply.assert_awaited_once_with("nice try", mention_author=False)
        message.channel.send.assert_not_awaited()

    async def test_on_message_ignores_link_to_tinki_message_without_text_mention(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("hello https://discord.com/channels/111/222/333")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []
        target_message = SimpleNamespace(
            id=333,
            content="tinki source",
            author=SimpleNamespace(id=99, display_name="Tinki-bot"),
            reply=AsyncMock(),
        )
        target_channel = SimpleNamespace(fetch_message=AsyncMock(return_value=target_message))
        cog.bot.get_channel = MagicMock(return_value=target_channel)

        with patch.object(
            cog,
            "_generate_reply_to_linked_message",
            new=AsyncMock(return_value="hello back"),
        ) as reply_mock:
            await cog.on_message(message)

        cog.bot.get_channel.assert_not_called()
        target_channel.fetch_message.assert_not_awaited()
        reply_mock.assert_not_awaited()
        target_message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_ignores_preview_mention_after_discord_link(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("hi https://discord.com/channels/111/222/333 <@99>")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        target_message = SimpleNamespace(
            id=333,
            content="tinki source",
            author=SimpleNamespace(id=99, display_name="Tinki-bot"),
            reply=AsyncMock(),
        )
        target_channel = SimpleNamespace(fetch_message=AsyncMock(return_value=target_message))
        cog.bot.get_channel = MagicMock(return_value=target_channel)

        with patch.object(cog, "_generate_reply_to_linked_message", new=AsyncMock()) as reply_mock:
            await cog.on_message(message)

        cog.bot.get_channel.assert_not_called()
        target_channel.fetch_message.assert_not_awaited()
        reply_mock.assert_not_awaited()
        target_message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_ignores_unmentioned_link_to_non_tinki_message(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("hello https://discord.com/channels/111/222/333")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []
        target_message = SimpleNamespace(
            id=333,
            content="someone else",
            author=SimpleNamespace(id=123, display_name="Someone"),
            reply=AsyncMock(),
        )
        target_channel = SimpleNamespace(fetch_message=AsyncMock(return_value=target_message))
        cog.bot.get_channel = MagicMock(return_value=target_channel)

        with patch.object(cog, "_generate_reply_to_linked_message", new=AsyncMock()) as reply_mock:
            await cog.on_message(message)

        reply_mock.assert_not_awaited()
        target_message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_ignores_hard_stop_unmentioned_tinki_link(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("die https://discord.com/channels/111/222/333")
        message.guild = SimpleNamespace(id=111)
        message.mentions = []
        target_message = SimpleNamespace(
            id=333,
            content="tinki source",
            author=SimpleNamespace(id=99, display_name="Tinki-bot"),
            reply=AsyncMock(),
        )
        target_channel = SimpleNamespace(fetch_message=AsyncMock(return_value=target_message))
        cog.bot.get_channel = MagicMock(return_value=target_channel)

        with patch.object(cog, "_generate_reply_to_linked_message", new=AsyncMock()) as reply_mock:
            await cog.on_message(message)

        reply_mock.assert_not_awaited()
        target_message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_rejects_linked_discord_message_from_other_guild(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> https://discord.com/channels/999/222/333")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        cog.bot.get_channel = MagicMock()

        await cog.on_message(message)

        cog.bot.get_channel.assert_not_called()
        message.channel.send.assert_awaited_once_with(
            "<@123> I can only answer message links from this server."
        )

    async def test_on_message_refuses_hard_stop_instruction_even_with_discord_link(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> https://discord.com/channels/111/222/333 die")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]
        cog.bot.get_channel = MagicMock()

        with patch.object(cog, "_generate_reply_to_linked_message", new=AsyncMock()) as reply_mock:
            await cog.on_message(message)

        cog.bot.get_channel.assert_not_called()
        reply_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once_with(
            "<@123> Absolutely not. Go break a toaster instead."
        )

    async def test_on_message_ignores_reply_ping_to_tracked_random_ai_message_without_text_mention(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        cog.random_ai_message_ids.add(55)
        author = SimpleNamespace(display_name="Tester", mention="<@123>", bot=False)
        replied_to = SimpleNamespace(id=55, content="feral thought")
        message = make_message("you are so wrong")
        message.author = author
        message.mentions = [cog.bot.user]
        message.reference = SimpleNamespace(message_id=55)
        message.channel.fetch_message = AsyncMock(return_value=replied_to)

        with patch.object(cog, "_generate_reply_to_reply", new=AsyncMock()) as reply_mock:
            await cog.on_message(message)

        reply_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_on_message_replies_to_tracked_random_ai_reply(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        cog.random_ai_message_ids.add(55)
        author = SimpleNamespace(display_name="Tester", mention="<@123>", bot=False)
        replied_to = SimpleNamespace(id=55, content="feral thought")
        sent_reply = SimpleNamespace(id=77)
        message = make_message("<@99> you are so wrong")
        message.author = author
        message.mentions = [cog.bot.user]
        message.reference = SimpleNamespace(message_id=55)
        message.channel.fetch_message = AsyncMock(return_value=replied_to)
        message.channel.send = AsyncMock(return_value=sent_reply)

        with patch.object(cog, "_generate_reply_to_reply", new=AsyncMock(return_value="absolutely not")) as reply_mock:
            await cog.on_message(message)

        reply_mock.assert_awaited_once_with(
            original_text="feral thought",
            user=author,
            user_text="you are so wrong",
        )
        message.channel.send.assert_awaited_once_with("<@123> absolutely not")
        assert 77 in cog.random_ai_message_ids

    async def test_on_raw_reaction_add_ignores_unknown_message_ids(self):
        cog = make_ai_cog()
        payload = SimpleNamespace(user_id=123, message_id=999, channel_id=1, member=None, emoji="🔥")

        await cog.on_raw_reaction_add(payload)

        assert cog.random_ai_message_ids == set()

    async def test_on_raw_reaction_add_fetches_user_and_replies(self):
        cog = make_ai_cog()
        cog.random_ai_message_ids.add(42)
        channel = MagicMock()
        tracked_message = SimpleNamespace(content="wow", id=42)
        sent_reply = SimpleNamespace(id=88)
        channel.fetch_message = AsyncMock(return_value=tracked_message)
        channel.send = AsyncMock(return_value=sent_reply)
        cog.bot.get_channel = MagicMock(return_value=channel)
        cog.bot.fetch_user = AsyncMock(return_value=SimpleNamespace(display_name="Tester", mention="<@321>"))
        payload = SimpleNamespace(user_id=321, message_id=42, channel_id=7, member=None, emoji="🔥")

        with patch.object(cog, "_generate_reaction_reply", new=AsyncMock(return_value="calm down")) as reply_mock:
            await cog.on_raw_reaction_add(payload)

        reply_mock.assert_awaited_once_with("wow", "Tester", "🔥")
        channel.send.assert_awaited_once_with("<@321> calm down")
        assert 88 in cog.random_ai_message_ids


class TestAIRandomMessageTracking:
    async def test_reaction_reply_prompt_uses_teasing_not_roast_first_language(self):
        cog = make_ai_cog()
        completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="tiny sparks, big mood"))])

        with patch.object(
            cog,
            "_create_openai_chat_completion",
            new=AsyncMock(return_value=(completion, None)),
        ) as completion_mock:
            await cog._generate_reaction_reply("original", "Tester", "🔥")

        messages = completion_mock.await_args.kwargs["messages"]
        prompt_text = "\n".join(message["content"] for message in messages)
        assert "playful tease" in prompt_text
        assert "cute alt baddie" in prompt_text
        assert "roast" not in prompt_text.lower()
        assert "Do NOT be wholesome" not in prompt_text

    async def test_reply_to_reply_prompt_uses_teasing_not_roast_first_language(self):
        cog = make_ai_cog()
        completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="noted in glittery black ink"))])
        user = SimpleNamespace(display_name="Tester")

        with patch.object(
            cog,
            "_create_openai_chat_completion",
            new=AsyncMock(return_value=(completion, None)),
        ) as completion_mock:
            await cog._generate_reply_to_reply("original", user, "nah")

        messages = completion_mock.await_args.kwargs["messages"]
        prompt_text = "\n".join(message["content"] for message in messages)
        assert "playful tease" in prompt_text
        assert "cute alt baddie" in prompt_text
        assert "roast" not in prompt_text.lower()
        assert "sharp-tongued" not in prompt_text

    async def test_random_ai_task_skips_empty_generation_result(self):
        cog = make_ai_cog()
        cog.random_ai_enabled = True
        channel = SimpleNamespace(name=config.CHANNEL_RANDOM_AI, send=AsyncMock())
        cog.bot.wait_until_ready = AsyncMock()
        cog.bot.get_all_channels = MagicMock(return_value=[channel])
        cog.bot.is_closed = MagicMock(side_effect=[False, True])

        with patch("cogs.ai.asyncio.sleep", new=AsyncMock()):
            with patch.object(cog, "_generate_random_thought", new=AsyncMock(return_value="")):
                await cog._random_ai_post_task()

        channel.send.assert_not_awaited()

    def test_track_random_ai_message_ids_prunes_oldest_entries(self):
        cog = make_ai_cog()
        cog._track_random_ai_message_id(1, max_ids=3)
        cog._track_random_ai_message_id(2, max_ids=3)
        cog._track_random_ai_message_id(3, max_ids=3)
        cog._track_random_ai_message_id(4, max_ids=3)

        assert cog.random_ai_message_ids == {2, 3, 4}


class TestOpenAIHelpers:
    async def test_gpt_wrap_fact_offloads_sync_openai_call_to_thread(self):
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="4 — obviously"))]
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = MagicMock(return_value=completion)

        async def fake_run_blocking(func, *args, **kwargs):
            return func(*args, **kwargs)

        with patch("utils.openai_helpers.get_openai_client", return_value=fake_client):
            with patch("utils.openai_helpers.run_blocking", new=AsyncMock(side_effect=fake_run_blocking)) as run_blocking_mock:
                from utils.openai_helpers import gpt_wrap_fact

                wrapped = await gpt_wrap_fact("4", "2+2", "persona")

        assert wrapped == "4 — obviously"
        sent_kwargs = fake_client.chat.completions.create.call_args.kwargs
        system_message = sent_kwargs["messages"][0]["content"]
        assert "verified deterministic fact" in system_message
        assert sent_kwargs.get("max_completion_tokens", sent_kwargs.get("max_tokens")) == 40
        run_blocking_mock.assert_awaited_once()

    @pytest.mark.parametrize("model", ["gpt-5.4", "gpt-6-luna", "gpt-6.1-sol"])
    async def test_create_chat_completion_uses_completion_token_limit_for_reasoning_models(self, model):
        completion = SimpleNamespace(choices=[])
        fake_client = MagicMock()
        fake_client.chat.completions.create = MagicMock(return_value=completion)

        async def fake_run_blocking(func, *args, **kwargs):
            return func(*args, **kwargs)

        with patch("utils.openai_helpers.run_blocking", new=AsyncMock(side_effect=fake_run_blocking)):
            from utils.openai_helpers import create_chat_completion

            result = await create_chat_completion(
                fake_client,
                model=model,
                messages=[],
                max_tokens=42,
            )

        assert result is completion
        sent_kwargs = fake_client.chat.completions.create.call_args.kwargs
        assert sent_kwargs["max_completion_tokens"] == 42
        assert "max_tokens" not in sent_kwargs


# ── score commands ────────────────────────────────────────────────────────────

class TestAINaturalCommands:
    async def test_execute_natural_command_rewrites_message_to_command(self):
        cog = make_ai_cog()
        message = make_message("@Tinki do a 10 pull")
        original = message.content
        seen = {}

        async def capture(processed_message):
            seen["content"] = processed_message.content

        cog.bot.process_commands = AsyncMock(side_effect=capture)

        await cog._execute_natural_command(message, {"command": "gacha", "args": "10"})

        cog.bot.process_commands.assert_awaited_once()
        assert seen["content"] == "!gacha 10"
        assert message.content == original

    def test_select_reply_model_uses_full_for_repo_questions(self):
        cog = make_ai_cog()
        assert cog._select_reply_model("bot_repo", "how are you deployed", ["ctx"], []) == config.OPENAI_MODEL

    def test_select_reply_model_uses_fast_for_normal_chat(self):
        cog = make_ai_cog()
        assert cog._select_reply_model("chat", "hey idiot", [], []) == config.OPENAI_FAST_MODEL

    def test_select_reply_model_uses_full_for_long_context(self):
        cog = make_ai_cog()
        long_text = "x" * 351
        assert cog._select_reply_model("chat", long_text, [], []) == config.OPENAI_MODEL


class TestEntrypointEvents:
    async def test_setup_hook_loads_all_cogs(self):
        module = load_tinki_bot_module()
        bot = module.TinkiBot(command_prefix="!", intents=discord.Intents.none())
        bot.load_extension = AsyncMock()

        await bot.setup_hook()

        assert bot.load_extension.await_count == len(module.COGS)
        loaded = [call.args[0] for call in bot.load_extension.await_args_list]
        assert loaded == module.COGS

    async def test_on_ready_sets_presence_and_starts_startup_tests(self):
        module = load_tinki_bot_module()
        admin_cog = MagicMock()
        admin_cog.run_startup_tests = AsyncMock()
        module.bot.change_presence = AsyncMock()
        module.bot._BotBase__cogs = {"Admin": admin_cog}

        created = []

        def fake_create_task(coro):
            created.append(coro)
            return MagicMock()

        with patch.object(module.asyncio, "create_task", side_effect=fake_create_task):
            await module.on_ready()

        module.bot.change_presence.assert_awaited_once()
        activity = module.bot.change_presence.await_args.kwargs["activity"]
        assert activity.name == "!commands"
        assert len(created) == 1
        await created[0]
        admin_cog.run_startup_tests.assert_awaited_once()

    async def test_on_message_ignores_self_and_dollar_commands(self):
        module = load_tinki_bot_module()
        module.bot.process_commands = AsyncMock()
        module.bot._connection.user = MagicMock()

        self_message = make_message("hello")
        self_message.author = module.bot.user
        await module.on_message(self_message)

        dollar_message = make_message("$sus")
        await module.on_message(dollar_message)

        module.bot.process_commands.assert_not_awaited()

    async def test_on_message_processes_normal_messages(self):
        module = load_tinki_bot_module()
        module.bot.process_commands = AsyncMock()
        module.bot._connection.user = MagicMock()
        message = make_message("!pb")

        await module.on_message(message)

        module.bot.process_commands.assert_awaited_once_with(message)

    async def test_on_command_error_suggests_close_match(self):
        module = load_tinki_bot_module()
        ctx = make_ctx()
        ctx.invoked_with = "comands"
        module.bot.all_commands = {
            "commands": MagicMock(name="commands"),
            "github": MagicMock(name="github"),
        }

        with patch.object(module.process, "extractOne", return_value=("commands", 90)):
            await module.on_command_error(ctx, module.commands.CommandNotFound("missing"))

        ctx.send.assert_awaited_once_with(
            "`!comands` doesn't exist, genius. Did you mean `!commands`?"
        )

    async def test_on_command_error_reraises_non_command_not_found(self):
        module = load_tinki_bot_module()
        ctx = make_ctx()

        with pytest.raises(RuntimeError, match="boom"):
            await module.on_command_error(ctx, RuntimeError("boom"))


class TestAdminStatusFormatting:
    def setup_method(self):
        self.cog = make_admin_cog()

    def test_summary_line_uses_fail_emoji_for_incomplete_results(self):
        line = self.cog._summary_line("Pytest suite", 9, 10, "passed")
        assert line.startswith("\U0001f6a8 ")
        assert "9/10 passed" in line

    def test_summary_line_uses_pass_emoji_for_clean_results(self):
        line = self.cog._summary_line("Pytest suite", 10, 10, "passed")
        assert line.startswith("\u2705 ")
        assert "10/10 passed" in line


class TestURLFilter:
    def setup_method(self):
        from cogs.url_filter import URLFilter
        self.cog = _wire_cog(URLFilter(MagicMock()))

    async def test_social_url_rewrite_reposts_and_deletes_original(self):
        message = make_message("look https://twitter.com/foo/status/123")

        with patch("cogs.url_filter.asyncio.sleep", new=AsyncMock()):
            await self.cog.on_message(message)

        message.channel.send.assert_awaited_once()
        sent_text = message.channel.send.await_args.args[0]
        assert "originally posted" in sent_text
        assert "vxtwitter.com/foo/status/123" in sent_text
        assert message.channel.send.await_args.kwargs["silent"] is True
        message.delete.assert_awaited_once()

    async def test_twitch_clip_retry_stops_when_video_embed_appears(self):
        message = make_message("https://clips.twitch.tv/somechannel/clip/FancyClip")
        first_sent = MagicMock(id=1)
        second_sent = MagicMock(id=2)
        fetched_first = SimpleNamespace(id=1, embeds=[], delete=AsyncMock())
        fetched_second = SimpleNamespace(id=2, embeds=[SimpleNamespace(type="video")], delete=AsyncMock())
        message.channel.send = AsyncMock(side_effect=[first_sent, second_sent])
        message.channel.fetch_message = AsyncMock(side_effect=[
            fetched_first,
            fetched_second,
        ])

        with patch("cogs.url_filter.asyncio.sleep", new=AsyncMock()):
            await self.cog.on_message(message)

        assert message.channel.send.await_count == 2
        assert message.channel.send.await_args_list[0].args[0].endswith("#")
        assert message.channel.send.await_args_list[1].args[0].endswith("?a")
        fetched_first.delete.assert_awaited_once()
        fetched_second.delete.assert_not_called()
        message.delete.assert_awaited_once()

    async def test_twitch_clip_does_nothing_when_video_embed_already_present(self):
        message = make_message("https://clips.twitch.tv/somechannel/clip/FancyClip")
        message.embeds = [SimpleNamespace(type="video")]

        await self.cog.on_message(message)

        message.channel.send.assert_not_awaited()
        message.delete.assert_not_awaited()


class TestAWSCostSummary:
    def test_as_message_formats_month_and_forecast(self):
        summary = AWSCostSummary(
            month_to_date="12.34",
            forecast_total="18.90",
            currency="USD",
            period_label="Apr 2026",
            forecast_label="Apr 30",
        )

        assert summary.as_message() == (
            "AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30."
        )

    @pytest.mark.skipif(ClientError is None, reason="botocore unavailable")
    def test_format_client_error_surfaces_access_denied_details(self):
        exc = ClientError(
            {
                "Error": {
                    "Code": "AccessDeniedException",
                    "Message": "User is not authorized to call ce:GetCostAndUsage",
                }
            },
            "GetCostAndUsage",
        )

        message = _format_client_error(exc)

        assert "missing Cost Explorer permissions" in message
        assert "AccessDeniedException" in message
        assert "not authorized" in message

    def test_month_bounds_cover_current_month_window(self):
        from datetime import date

        start, end, next_month = _month_bounds(date(2026, 4, 17))

        assert start.isoformat() == "2026-04-01"
        assert end.isoformat() == "2026-04-18"
        assert next_month.isoformat() == "2026-05-01"

    def test_to_money_normalizes_invalid_values(self):
        assert _to_money("12") == "12.00"
        assert _to_money("12.345") == "12.34"
        assert _to_money("wat") == "0.00"

    async def test_fetch_aws_cost_summary_reports_runtime_error(self):
        loop = MagicMock()
        loop.run_in_executor = AsyncMock(side_effect=RuntimeError("boto3 is not installed"))

        with patch("utils.aws_costs.asyncio.get_running_loop", return_value=loop):
            message = await fetch_aws_cost_summary()

        assert message == "AWS cost unavailable: boto3 is not installed."


class TestInfraMonitoring:
    def test_parse_meminfo_used_percent_prefers_memavailable(self):
        sample = (
            "MemTotal:        1024000 kB\n"
            "MemFree:           64000 kB\n"
            "MemAvailable:     256000 kB\n"
            "Buffers:           32000 kB\n"
        )

        assert parse_meminfo_used_percent(sample) == pytest.approx(75.0)

    def test_build_host_metric_data_uses_instance_dimension(self):
        metric_data = build_host_metric_data("i-1234567890", 81.25, 67.5)

        assert [entry["MetricName"] for entry in metric_data] == [
            "MemoryUsedPercent",
            "DiskUsedPercent",
        ]
        assert all(entry["Dimensions"] == [{"Name": "InstanceId", "Value": "i-1234567890"}] for entry in metric_data)
        assert metric_data[0]["Value"] == pytest.approx(81.25)
        assert metric_data[1]["Value"] == pytest.approx(67.5)

    def test_build_low_cost_alarm_definitions_cover_core_failure_modes(self):
        alarms = build_low_cost_alarm_definitions("i-1234567890", "arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts")

        assert len(alarms) == 4
        assert alarms[0]["MetricName"] == "StatusCheckFailed_System"
        assert alarms[0]["Namespace"] == "AWS/EC2"
        assert alarms[1]["MetricName"] == "CPUCreditBalance"
        assert alarms[2]["MetricName"] == "MemoryUsedPercent"
        assert alarms[2]["Namespace"] == "TinkiBot/Host"
        assert alarms[3]["MetricName"] == "DiskUsedPercent"
        assert all(alarm["AlarmActions"] == ["arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts"] for alarm in alarms)

    def test_build_budget_notification_requests_cover_actual_and_forecast(self):
        requests = build_budget_notification_requests(
            "arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts",
            actual_threshold=80.0,
            forecast_threshold=100.0,
        )

        assert [item["Notification"]["NotificationType"] for item in requests] == ["ACTUAL", "FORECASTED"]
        assert [item["Notification"]["Threshold"] for item in requests] == [80.0, 100.0]
        assert all(item["Subscribers"][0]["Address"] == "arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts" for item in requests)

    def test_summarize_cost_posture_flags_ipv4_gp2_and_t4g_follow_up(self):
        notes = summarize_cost_posture(
            instance_type="t3a.nano",
            root_volume_type="gp2",
            root_volume_size_gib=30,
            has_public_ipv4=True,
        )

        combined = " ".join(notes)
        assert "public IPv4" in combined
        assert "gp3" in combined
        assert "T4g" in combined

    def test_monthly_public_ipv4_cost_matches_hourly_pricing(self):
        assert monthly_public_ipv4_cost() == "3.65"


class TestAdminAWSCost:
    @pytest.fixture(autouse=True)
    def _owner_by_name(self, monkeypatch):
        # Production sets USER_WHIPTAIL_ID; these tests identify the owner by name.
        monkeypatch.setattr("cogs.admin.USER_WHIPTAIL_ID", None)

    def setup_method(self):
        self.cog = make_admin_cog()

    async def test_run_async_diagnostic_check_returns_timeout_result(self):
        task = AsyncMock()
        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError()

        with patch("cogs.admin.asyncio.wait_for", side_effect=fake_wait_for):
            result = await self.cog._run_async_diagnostic_check("commands", task(), timeout=7)

        assert result == [("commands", False, "timed out after 7s")]

    async def test_run_sync_diagnostic_check_returns_timeout_result(self):
        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError()

        with patch("cogs.admin.asyncio.wait_for", side_effect=fake_wait_for):
            result = await self.cog._run_sync_diagnostic_check("url", lambda: [("url", True, None)], timeout=6)

        assert result == [("url", False, "timed out after 6s")]

    async def test_run_status_check_with_timeout_returns_timeout_message(self):
        task = AsyncMock()
        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError()

        with patch("cogs.admin.asyncio.wait_for", side_effect=fake_wait_for):
            result = await self.cog._run_status_check_with_timeout("AWS cost", task(), timeout=5)

        assert result == "AWS cost check timed out after 5s."

    @staticmethod
    def _fake_pytest_proc(stdout=b"", stderr=b"", returncode=0, hang=False):
        """A fake subprocess whose stdout/stderr are real StreamReaders."""
        proc = MagicMock()
        proc.stdout, proc.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        proc.stdout.feed_data(stdout)
        proc.stderr.feed_data(stderr)
        done = asyncio.Event()

        def finish():
            proc.stdout.feed_eof()
            proc.stderr.feed_eof()
            done.set()

        async def wait():
            await done.wait()
            return returncode

        proc.wait = wait
        proc.returncode = returncode
        proc.kill = MagicMock(side_effect=finish)
        if not hang:
            finish()
        return proc

    async def test_run_pytest_suite_reports_success_summary(self):
        proc = self._fake_pytest_proc(b"144 passed in 1.23s\n")
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            result = await self.cog._run_pytest_suite()
        assert result == [("pytest", True, "144 passed in 1.23s")]

    async def test_run_pytest_suite_reports_failure_summary(self):
        proc = self._fake_pytest_proc(b"FAILED tests/test_tinki_bot.py::test_nope\n", returncode=1)
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            result = await self.cog._run_pytest_suite()
        assert result == [("pytest", False, "FAILED tests/test_tinki_bot.py::test_nope")]

    async def test_run_pytest_suite_strips_verbose_summary_decoration(self):
        proc = self._fake_pytest_proc(
            b"tests/test_a.py::test_one PASSED [100%]\n\n==== 648 passed, 70 warnings in 8.00s ====\n")
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)) as spawn:
            result = await self.cog._run_pytest_suite()
        assert result == [("pytest", True, "648 passed, 70 warnings in 8.00s")]
        assert spawn.await_args.kwargs["env"]["PYTHONUNBUFFERED"] == "1"
        assert "faulthandler_timeout=60" in spawn.await_args.args

    @pytest.mark.parametrize("partial,expected", [
        (b"tests/test_a.py::test_one PASSED [ 10%]\ntests/test_b.py::test_stuck ", "in tests/test_b.py::test_stuck"),
        (b"tests/test_a.py::test_one PASSED [ 10%]\n", "after tests/test_a.py::test_one"),
        (b"", "before the first test started"),
    ])
    async def test_run_pytest_suite_timeout_kills_and_names_hanging_test(self, partial, expected):
        proc = self._fake_pytest_proc(partial, b"Timeout (0:01:00)!\n", returncode=-9, hang=True)
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)), \
             patch("cogs.admin.PYTEST_TIMEOUT_SECONDS", 0.05):
            result = await self.cog._run_pytest_suite()
        proc.kill.assert_called_once_with()
        assert result == [("pytest", False, f"timed out after 0.05s {expected}")]

    async def test_fetch_json_with_retries_retries_then_succeeds(self):
        good_response = MagicMock()
        good_response.__aenter__ = AsyncMock(return_value=good_response)
        good_response.__aexit__ = AsyncMock(return_value=None)
        good_response.raise_for_status = MagicMock()
        good_response.json = AsyncMock(return_value={"ok": True})

        session = MagicMock()
        session.get.side_effect = [RuntimeError("temporary"), good_response]

        with patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            payload = await self.cog._fetch_json_with_retries(session, "https://example.com", attempts=2)

        assert payload == {"ok": True}
        assert session.get.call_count == 2
        sleep_mock.assert_awaited_once_with(1)

    async def test_fetch_bytes_with_retries_exhausts_attempts(self):
        session = MagicMock()
        session.get.side_effect = RuntimeError("still broken")

        with patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            with pytest.raises(RuntimeError, match="still broken"):
                await self.cog._fetch_bytes_with_retries(session, "https://example.com/archive.zip", attempts=3)

        assert session.get.call_count == 3
        assert sleep_mock.await_count == 2

    async def _run_startup_report(
        self,
        *,
        cmd_results=None,
        url_results=None,
        calc_results=None,
        letter_results=None,
        insight_results=None,
        pytest_results=None,
        openai_balance="$1.23 remaining",
        aws_cost_summary="AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30.",
    ):
        self.cog.bot.wait_until_ready = AsyncMock()
        test_channel = MagicMock()
        test_channel.name = config.CHANNEL_BOT_TEST
        test_channel.send = AsyncMock()
        self.cog.bot.get_all_channels = MagicMock(return_value=[test_channel])

        with patch.object(self.cog, "_run_command_selftests", new=AsyncMock(return_value=cmd_results or [("pb", True, "available")])), \
             patch("cogs.admin.run_url_selftests", return_value=url_results or [("url", True, None)]), \
             patch("cogs.admin.run_calculate_selftests", return_value=calc_results or [("calc", True, None)]), \
             patch("cogs.admin.run_letter_count_selftests", return_value=letter_results or [("letter", True, None)]), \
             patch("cogs.admin.run_bot_insight_selftests", return_value=insight_results or [("insight", True, None)]), \
             patch.object(self.cog, "_run_pytest_suite", new=AsyncMock(return_value=pytest_results or [("pytest", True, "passed")])), \
             patch("cogs.admin.fetch_openai_balance", new=AsyncMock(return_value=openai_balance)), \
             patch("cogs.admin.fetch_aws_cost_summary", new=AsyncMock(return_value=aws_cost_summary)):
            await self.cog._run_startup_tests_inner()

        kwargs = test_channel.send.await_args.kwargs
        return kwargs["content"], kwargs["file"].fp.getvalue().decode("utf-8")

    async def test_awscost_command_sends_summary(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"

        with patch("cogs.admin.fetch_aws_cost_summary", new=AsyncMock(return_value="AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30.")):
            await self.cog.aws_cost.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with(
            "AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30."
        )

    def test_deploy_dirs_excludes_repo_only_branding_assets(self):
        assert self.cog._deploy_dirs() == ["cogs", "utils", "tests", "scripts", "media"]
        assert "assets" not in self.cog._deploy_dirs()

    async def test_deploy_reports_check_without_aws_cost_message(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        fake_session = MagicMock()
        fake_session.__aenter__ = AsyncMock(return_value=fake_session)
        fake_session.__aexit__ = AsyncMock(return_value=None)
        fake_resp = MagicMock()
        fake_resp.__aenter__ = AsyncMock(return_value=fake_resp)
        fake_resp.__aexit__ = AsyncMock(return_value=None)
        fake_resp.raise_for_status = MagicMock()
        fake_resp.json = AsyncMock(return_value={"sha": "abc1234", "commit": {"message": "Deploy test"}})
        fake_session.get.return_value = fake_resp

        with patch("aiohttp.ClientSession", return_value=fake_session), \
             patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"):
            await self.cog.deploy_latest.callback(self.cog, ctx)

        assert ctx.send.await_args_list[0].args[0] == "Deploy check: current `abc1234` vs GitHub main `abc1234`"

    async def test_deploy_aborts_truncated_archive(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        commit_data = {"sha": "def5678", "commit": {"message": "Ship it"}}

        with patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"), \
             patch.object(self.cog, "_fetch_json_with_retries", new=AsyncMock(return_value=commit_data)), \
             patch.object(self.cog, "_fetch_bytes_with_retries", new=AsyncMock(return_value=b"tiny")), \
             patch("aiohttp.ClientSession") as session_cls:
            fake_session = MagicMock()
            fake_session.__aenter__ = AsyncMock(return_value=fake_session)
            fake_session.__aexit__ = AsyncMock(return_value=None)
            session_cls.return_value = fake_session

            await self.cog.deploy_latest.callback(self.cog, ctx)

        assert ctx.send.await_args_list[-1].args[0] == "Deploy aborted: download looks truncated (4 bytes)."

    async def test_deploy_fails_when_archive_extracts_no_root_directory(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        commit_data = {"sha": "def5678", "commit": {"message": "Ship it"}}
        zip_mock = MagicMock()
        zip_mock.__enter__.return_value = zip_mock
        zip_mock.__exit__.return_value = None

        with patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"), \
             patch.object(self.cog, "_fetch_json_with_retries", new=AsyncMock(return_value=commit_data)), \
             patch.object(self.cog, "_fetch_bytes_with_retries", new=AsyncMock(return_value=b"x" * 6000)), \
             patch("aiohttp.ClientSession") as session_cls, \
             patch("cogs.admin.zipfile.ZipFile", return_value=zip_mock), \
             patch("cogs.admin.Path.iterdir", return_value=[]):
            fake_session = MagicMock()
            fake_session.__aenter__ = AsyncMock(return_value=fake_session)
            fake_session.__aexit__ = AsyncMock(return_value=None)
            session_cls.return_value = fake_session

            await self.cog.deploy_latest.callback(self.cog, ctx)

        assert ctx.send.await_args_list[-1].args[0] == "Deploy failed: extracted archive was empty."

    def test_copy_deploy_file_uses_content_copy_without_metadata_preservation(self):
        source = Path("/tmp/source.py")
        target = Path("/tmp/target.py")

        with patch("cogs.admin.shutil.copyfile") as copyfile_mock, \
             patch("cogs.admin.shutil.copy2") as copy2_mock:
            self.cog._copy_deploy_file(source, target)

        copyfile_mock.assert_called_once_with(source, target)
        copy2_mock.assert_not_called()

    def test_copy_deploy_dir_uses_copytree_with_copyfile(self):
        source = Path("/tmp/source-dir")
        target = Path("/tmp/target-dir")

        with patch("cogs.admin.shutil.copytree") as copytree_mock:
            self.cog._copy_deploy_dir(source, target)

        copytree_mock.assert_called_once_with(
            source,
            target,
            dirs_exist_ok=True,
            copy_function=shutil.copyfile,
        )

    def test_format_deploy_error_sanitizes_github_503(self):
        message = self.cog._format_deploy_error(
            RuntimeError("503 Service Unavailable: upstream connect error or disconnect/reset before headers")
        )

        assert message == "GitHub download is temporarily unavailable. Try `!deploy` again in a minute."

    async def test_awscost_command_denies_non_whiptail(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 999
        ctx.author.name = "otherperson"

        await self.cog.aws_cost.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("You do not have permission to use this command.")

    async def test_statusreport_command_denies_non_whiptail(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 999
        ctx.author.name = "otherperson"

        await self.cog.statusreport.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("You do not have permission to use this command.")

    async def test_statusreport_command_sends_summary_and_attachment(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        snapshot = {
            "hostname": "ip-172-31-65-168",
            "deploy_commit": "abc1234",
            "python_version": "3.11.14",
            "python_executable": "/opt/apps/tinki-bot/myenv/bin/python",
            "diagnostics_busy": False,
            "pytest_timeout_seconds": 35,
            "load_average": (0.42, 0.51, 0.63),
            "memory_used_percent": 61.25,
            "swap_used_percent": 12.5,
            "swap_used_mib": 128.0,
            "swap_total_mib": 1024.0,
            "disk_used_percent": 58.5,
            "disk_path": "/opt/apps/tinki-bot",
            "app_uptime": "14m",
            "host_uptime": "2d 3h",
            "instance_id": "i-1234567890",
            "instance_type": "t3a.nano",
            "availability_zone": "us-east-1a",
            "local_ipv4": "172.31.65.168",
            "public_ipv4": "98.92.242.38",
        }
        aws_cost_summary = "AWS cost (Apr 2026): USD9.00 month-to-date, projected USD11.00 by Apr 30."

        def fake_discord_file(buf, filename):
            return SimpleNamespace(buf=buf, filename=filename)

        async def fake_status_check(_label, awaitable, timeout=10):
            if hasattr(awaitable, "close"):
                awaitable.close()
            return aws_cost_summary

        with patch.object(self.cog, "_collect_status_snapshot", new=AsyncMock(return_value=snapshot)), \
             patch.object(self.cog, "_run_status_check_with_timeout", new=AsyncMock(side_effect=fake_status_check)), \
             patch("cogs.admin.discord.File", side_effect=fake_discord_file):
            await self.cog.statusreport.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        sent_text = ctx.send.await_args.kwargs["content"]
        sent_file = ctx.send.await_args.kwargs["file"]
        attachment_text = sent_file.buf.getvalue().decode("utf-8")

        assert "Status report for `ip-172-31-65-168`" in sent_text
        assert "EC2: `i-1234567890` (`t3a.nano`, `us-east-1a`)" in sent_text
        assert "Deploy: `abc1234`, Python `3.11.14`, diagnostics `idle`, pytest timeout `35s`" in sent_text
        assert "Load: `0.42 0.51 0.63`" in sent_text
        assert "Memory: `61.2%` used, swap `12.5%` (`128/1024 MiB`)" in sent_text
        assert "Disk: `58.5%` used on `/opt/apps/tinki-bot`" in sent_text
        assert aws_cost_summary in sent_text
        assert sent_file.filename == "status_report.txt"
        assert "Public IPv4: 98.92.242.38" in attachment_text
        assert "Python executable: /opt/apps/tinki-bot/myenv/bin/python" in attachment_text

    async def test_runtests_reports_start_and_summary(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_run_command_selftests", new=AsyncMock(return_value=[
            ("pb", True, None),
            ("avg", False, "boom"),
        ])):
            await self.cog.runtests.callback(self.cog, ctx)

        assert ctx.send.await_args_list[0].args[0] == "Starting command self-tests..."
        assert ctx.send.await_args_list[-1].args[0] == "🚨 Command tests complete: 1/2 passed"

    async def test_runtests_reports_busy_when_diagnostics_already_running(self):
        ctx = make_ctx()
        await self.cog._diagnostics_lock.acquire()
        try:
            await self.cog.runtests.callback(self.cog, ctx)
        finally:
            self.cog._diagnostics_lock.release()

        ctx.send.assert_awaited_once_with("Diagnostics already running. Try again in a minute.")

    async def test_testurls_reports_each_result_and_summary(self):
        ctx = make_ctx()

        with patch("cogs.admin.run_url_selftests", return_value=[
            ("twitter", True, None),
            ("twitch", False, "retry failed"),
        ]):
            await self.cog.testurls.callback(self.cog, ctx)

        assert ctx.send.await_args_list[0].args[0] == "Starting URL rewrite tests..."
        assert ctx.send.await_args_list[1].args[0] == "✅ twitter: passed"
        assert ctx.send.await_args_list[2].args[0] == "🚨 twitch: retry failed"
        assert ctx.send.await_args_list[-1].args[0] == "🚨 URL tests complete: 1/2 passed"

    async def test_run_startup_tests_skips_when_diagnostics_already_running(self):
        await self.cog._diagnostics_lock.acquire()
        try:
            with patch.object(self.cog, "_run_startup_tests_inner", new=AsyncMock()) as inner_mock:
                await self.cog.run_startup_tests()
        finally:
            self.cog._diagnostics_lock.release()

        inner_mock.assert_not_awaited()

    def test_request_service_restart_terminates_current_process(self):
        with patch("cogs.admin.os.getpid", return_value=4321), \
             patch("cogs.admin.os.kill") as kill_mock:
            self.cog._request_service_restart()

        kill_mock.assert_called_once_with(4321, signal.SIGTERM)

    async def test_restart_sends_message_and_requests_service_restart(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"

        with patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock, \
             patch.object(self.cog, "_request_service_restart") as restart_mock:
            await self.cog.restart_bot.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("Restarting... brb")
        sleep_mock.assert_awaited_once_with(1)
        restart_mock.assert_called_once_with()

    @pytest.mark.parametrize("first_install_fails", [False, True])
    async def test_deploy_success_requests_service_restart(self, tmp_path, first_install_fails):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        commit_data = {"sha": "def5678", "commit": {"message": "Ship it"}}
        proc = MagicMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        proc.returncode = 0
        zip_mock = MagicMock()
        zip_mock.__enter__.return_value = zip_mock
        zip_mock.__exit__.return_value = None
        extracted_root = tmp_path / "repo-main"
        extracted_root.mkdir()

        with patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"), \
             patch.object(self.cog, "_fetch_json_with_retries", new=AsyncMock(return_value=commit_data)), \
             patch.object(self.cog, "_fetch_bytes_with_retries", new=AsyncMock(return_value=b"x" * 6000)) as fetch_archive, \
             patch.object(self.cog, "_deploy_files", return_value=[]), \
             patch.object(self.cog, "_deploy_dirs", return_value=[]), \
             patch.object(self.cog, "_write_deployed_commit") as write_commit_mock, \
             patch.object(self.cog, "_request_service_restart") as restart_mock, \
             patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock, \
             patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)), \
             patch("aiohttp.ClientSession") as session_cls, \
             patch("cogs.admin.zipfile.ZipFile", return_value=zip_mock), \
             patch("cogs.admin.Path.iterdir", return_value=[extracted_root]):
            fake_session = MagicMock()
            fake_session.__aenter__ = AsyncMock(return_value=fake_session)
            fake_session.__aexit__ = AsyncMock(return_value=None)
            session_cls.return_value = fake_session

            async def finish_install():
                write_commit_mock.assert_not_called()
                return b"", b"dependency install failed"

            proc.communicate.side_effect = finish_install
            if first_install_fails:
                proc.returncode = 1
                await self.cog.deploy_latest.callback(self.cog, ctx)
                write_commit_mock.assert_not_called()
                restart_mock.assert_not_called()
                assert "Deploy failed during dependency install" in ctx.send.await_args_list[-1].args[0]
                proc.returncode = 0
            await self.cog.deploy_latest.callback(self.cog, ctx)

        write_commit_mock.assert_called_once()
        for call in fetch_archive.await_args_list:
            assert call.args[1] == "https://codeload.github.com/xwhiptail/tinki-bot/zip/def5678"
        sleep_mock.assert_awaited_once_with(1)
        restart_mock.assert_called_once_with()
        assert ctx.send.await_args_list[-1].args[0] == "Deployed `def5678` — Ship it. Restarting... brb 👾"

    async def test_startup_message_includes_aws_cost_summary(self):
        content, report_text = await self._run_startup_report(cmd_results=[("pb", True, None)])

        assert "AWS cost" in content
        assert "AWS cost" in report_text

    async def test_startup_message_places_aws_cost_under_openai_balance(self):
        content, report_text = await self._run_startup_report(cmd_results=[("pb", True, None)])

        assert "✅ OpenAI: $1.23 remaining\n✅ AWS cost: AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30." in content
        assert "✅ OpenAI: $1.23 remaining" in content
        assert "AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30." in report_text

    async def test_startup_message_reports_command_availability_not_tests(self):
        content, report_text = await self._run_startup_report(cmd_results=[("pb", True, "available")])

        assert "Command availability" in content
        assert "Command Availability" in report_text
        assert "commands loaded only; startup does not execute them" not in content
        assert "commands loaded only; startup does not execute them" in report_text

    async def test_startup_message_uses_emoji_led_summary_lines_only(self):
        content, report_text = await self._run_startup_report()

        summary_lines = content.strip().splitlines()
        assert summary_lines[0] == "Bot restarted - running startup diagnostics..."
        startup_checks_index = summary_lines.index("Startup checks:")
        for line in summary_lines[startup_checks_index + 1:]:
            if not line:
                continue
            if line == "All systems fully operational.":
                continue
            assert line.startswith("✅") or line.startswith("🚨")

        assert "URL rewrite self-tests" in report_text
        assert "Local pytest suite" in report_text

    async def test_startup_report_carries_failures_into_summary_and_report(self):
        content, report_text = await self._run_startup_report(
            url_results=[("url", False, "broken rewrite rule")],
        )

        assert "Anomalies detected" not in content
        assert "🚨 url: broken rewrite rule" in content
        assert "🚨 url - broken rewrite rule" in report_text

    async def test_startup_report_includes_detail_for_passing_checks(self):
        content, report_text = await self._run_startup_report(
            cmd_results=[("pb", True, "command loaded")],
            pytest_results=[("pytest", True, "222 passed in 3.47s")],
        )

        assert "✅ pb - command loaded" in report_text
        assert "✅ pytest - 222 passed in 3.47s" in report_text
        assert "222 passed in 3.47s" not in content

    async def test_command_selftests_skip_retired_server_placeholders(self):
        invoked = []
        self.cog.bot.get_command = MagicMock(side_effect=lambda name: name)

        class DummyCtx:
            async def invoke(self, cmd):
                invoked.append(cmd)

            send = AsyncMock()

        await self.cog._run_command_selftests(DummyCtx())

        assert "minecraftstatus" not in invoked
        assert "minecraftserver" not in invoked
        assert "skyfactorystatus" not in invoked
        assert "skyfactoryserver" not in invoked
        assert "uptime" not in invoked

    async def test_command_selftests_skip_removed_persona_commands(self):
        invoked = []
        self.cog.bot.get_command = MagicMock(side_effect=lambda name: name)

        class DummyCtx:
            async def invoke(self, cmd):
                invoked.append(cmd)

            send = AsyncMock()

        await self.cog._run_command_selftests(DummyCtx())

        assert "listpersonas" not in invoked
        assert "erasememory" not in invoked


class TestUtilityChangelog:
    def setup_method(self):
        self.cog = make_utility_cog()

    def test_local_changelog_entries_parse_git_output(self):
        completed = SimpleNamespace(stdout="abc1234|Fix deploy path\ndef5678|Add changelog command")
        with patch("cogs.utility.subprocess.run", return_value=completed) as run_mock:
            entries = self.cog._local_changelog_entries(2)

        assert entries == [
            ("abc1234", "Fix deploy path"),
            ("def5678", "Add changelog command"),
        ]
        run_mock.assert_called_once()

    def test_render_changelog_lists_commit_subjects(self):
        message = self.cog._render_changelog([
            ("abc1234", "Fix deploy path"),
            ("def5678", "Add changelog command"),
        ])

        assert message.startswith("Recent changes:")
        assert "`abc1234` - Fix deploy path" in message
        assert "`def5678` - Add changelog command" in message

    async def test_changelog_command_uses_entries(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_get_changelog_entries", new=AsyncMock(return_value=[
            ("abc1234", "Fix deploy path"),
            ("def5678", "Add changelog command"),
        ])):
            await self.cog.changelog.callback(self.cog, ctx, 2)

        ctx.send.assert_awaited_once()
        sent = ctx.send.call_args[0][0]
        assert "Recent changes:" in sent
        assert "abc1234" in sent

    async def test_changelog_command_handles_empty_results(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_get_changelog_entries", new=AsyncMock(return_value=[])):
            await self.cog.changelog.callback(self.cog, ctx, 5)

        ctx.send.assert_awaited_once_with("I couldn't read recent commits right now.")

    async def test_commands_dm_mentions_current_reminder_and_retired_commands(self):
        ctx = make_ctx()
        ctx.author.send = AsyncMock()
        ctx.author.mention = "<@123>"

        await self.cog.show_commands.callback(self.cog, ctx)

        sent_text = "\n".join(call.args[0] for call in ctx.author.send.await_args_list)
        assert "!currenttime" in sent_text
        assert "!remind" in sent_text
        assert "!startskyfactory" in sent_text
        assert "!stopskyfactory" in sent_text
        assert "!skyfactorystatus" in sent_text
        assert "!uptime" in sent_text
        assert "`!emote [name] [1x-4x]` - search 7TV, preview results in the picker, choose a size, and send" in sent_text
        assert "`@Tinki-bot <Discord message link> [instruction]`" in sent_text
        assert "Messages that say `Tinki` or `Tinki-bot`" in sent_text
        assert "Addressed messages with public web links or image attachments" in sent_text
        assert "!lore <topic>" in sent_text
        assert "!recap [days]" in sent_text
        assert all(len(call.args[0]) <= 2000 for call in ctx.author.send.await_args_list)


class TestUtilityCommands:
    def setup_method(self):
        self.cog = make_utility_cog()

    async def test_github_command_sends_repo_url(self):
        ctx = make_ctx()

        await self.cog.github_repo.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with(f"Tinki-bot source: {config.GITHUB_REPO_URL}")

    async def test_gif_command_sends_url_from_giphy(self):
        ctx = make_ctx()
        session = MagicMock()
        response = MagicMock()
        response.json = AsyncMock(return_value={"data": {"images": {"original": {"url": "https://giphy.example/gif"}}}})
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        session.get = AsyncMock(return_value=response)

        with patch("cogs.utility.aiohttp.ClientSession", return_value=session):
            await self.cog.send_gif.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("https://giphy.example/gif")

    async def test_random_command_reports_no_pins(self):
        ctx = make_ctx()
        ctx.channel.pins = AsyncMock(return_value=[])

        await self.cog.random_cmd.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("There are no pinned messages in this channel.")

    async def test_dog_command_reports_unexpected_api_payload(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_fetch_url", new=AsyncMock(return_value={"status": "nope"})):
            await self.cog.dog.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        assert "Dog API responded unexpectedly" in ctx.send.await_args.args[0]

    async def test_purge_denies_non_whiptail(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=0, name="other", mention="<@0>")

        await self.cog.purge_bot_messages.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("You do not have permission to use this command.")

    async def test_purge_deletes_matching_messages(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=config.USER_WHIPTAIL_ID, name="whiptail", mention="<@1>")
        self.cog.bot.user = SimpleNamespace()
        purged_messages = [SimpleNamespace(), SimpleNamespace()]
        ctx.channel.purge = AsyncMock(return_value=purged_messages)

        await self.cog.purge_bot_messages.callback(self.cog, ctx)

        ctx.channel.purge.assert_awaited_once()
        ctx.send.assert_awaited_once_with("Deleted 2 messages.", delete_after=5)

    async def test_pin_reaction_forwards_message_to_pins_channel(self):
        payload = SimpleNamespace(user_id=123, emoji="📌", channel_id=5, message_id=9, member=SimpleNamespace(id=123))
        source_channel = MagicMock()
        pinned_channel = MagicMock()
        pinned_channel.send = AsyncMock()
        source_message = SimpleNamespace(
            content="hello pins",
            author=SimpleNamespace(display_name="Poster"),
            created_at=SimpleNamespace(strftime=lambda fmt: "2026-04-17 10:00:00"),
            attachments=[],
            jump_url="https://discord.example/message",
            guild=SimpleNamespace(channels=[pinned_channel]),
            add_reaction=AsyncMock(),
            remove_reaction=AsyncMock(),
        )
        source_channel.fetch_message = AsyncMock(return_value=source_message)
        self.cog.bot.user = SimpleNamespace(id=999)
        self.cog.bot.get_channel = MagicMock(return_value=source_channel)

        with patch("cogs.utility.discord.utils.get", return_value=pinned_channel):
            await self.cog.on_raw_reaction_add(payload)

        pinned_channel.send.assert_awaited_once()
        source_message.add_reaction.assert_awaited_once_with('✅')
        source_message.remove_reaction.assert_awaited_once_with("📌", payload.member)

    async def test_roulette_command_sends_url_from_giphy(self):
        ctx = make_ctx()
        session = MagicMock()
        response = MagicMock()
        response.json = AsyncMock(return_value={"data": {"images": {"original": {"url": "https://giphy.example/random"}}}})
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)
        session.get = AsyncMock(return_value=response)

        with patch("cogs.utility.aiohttp.ClientSession", return_value=session):
            await self.cog.roulette.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("https://giphy.example/random")

    async def test_dogbark_command_sends_figlet_bark(self):
        ctx = make_ctx()

        with patch("cogs.utility.random.choice", return_value="Bark"), \
             patch("cogs.utility.pyfiglet.figlet_format", return_value="BARK\n"):
            await self.cog.dogbark.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("```\nBARK\n\n```")

    async def test_ss_command_sends_static_image_url(self):
        ctx = make_ctx()

        await self.cog.ss.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        assert "redirect.jpg" in ctx.send.await_args.args[0]

    async def test_retired_server_commands_send_removed_message(self):
        ctx = make_ctx()

        for command in (
            self.cog.startminecraft,
            self.cog.stopminecraft,
            self.cog.minecraftstatus,
            self.cog.fetch_server_ip,
            self.cog.startskyfactory,
            self.cog.stopskyfactory,
            self.cog.skyfactorystatus,
            self.cog.fetch_skyfactory_ip,
            self.cog.uptime,
        ):
            await command.callback(self.cog, ctx)

        assert ctx.send.await_count == 9
        assert all(
            call.args[0] == config.SERVER_FEATURE_REMOVED_MESSAGE
            for call in ctx.send.await_args_list
        )

    async def test_commands_handles_dm_forbidden(self):
        ctx = make_ctx()
        ctx.author.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "blocked"))
        ctx.author.mention = "<@123>"

        await self.cog.show_commands.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with(
            "<@123>, I couldn't send you a DM. Please check your privacy settings."
        )


class TestScoreCommands:
    def setup_method(self):
        self.cog = make_bowling_cog()

    async def test_pb_empty_scores(self):
        ctx = make_ctx()
        await self.cog.personal_best(ctx)
        ctx.send.assert_awaited_once()
        assert "No scores" in ctx.send.call_args[0][0]

    async def test_pb_returns_max(self):
        self.cog.scores[:] = [(10, "a"), (50, "b"), (30, "c")]
        ctx = make_ctx()
        await self.cog.personal_best(ctx)
        assert "50" in ctx.send.call_args[0][0]

    async def test_avg_empty_scores(self):
        ctx = make_ctx()
        await self.cog.average_score(ctx)
        assert "No scores" in ctx.send.call_args[0][0]

    async def test_avg_correct_value(self):
        self.cog.scores[:] = [(10, "a"), (20, "b"), (30, "c")]
        ctx = make_ctx()
        await self.cog.average_score(ctx)
        assert "20.00" in ctx.send.call_args[0][0]

    async def test_median_odd_list(self):
        self.cog.scores[:] = [(10, "a"), (30, "b"), (20, "c")]
        ctx = make_ctx()
        await self.cog.median_score(ctx)
        assert "20" in ctx.send.call_args[0][0]

    async def test_median_even_list(self):
        self.cog.scores[:] = [(10, "a"), (20, "b"), (30, "c"), (40, "d")]
        ctx = make_ctx()
        await self.cog.median_score(ctx)
        assert "25" in ctx.send.call_args[0][0]

    async def test_median_empty_scores(self):
        ctx = make_ctx()
        await self.cog.median_score(ctx)
        assert "No scores" in ctx.send.call_args[0][0]


class TestBowlingScorePersistence:
    def test_loads_legacy_scores_file_when_new_data_file_is_missing(self, tmp_path):
        from cogs.bowling import Bowling

        new_scores_file = tmp_path / "data" / "scores.json"
        legacy_scores_file = tmp_path / "scores.json"
        legacy_scores_file.write_text(
            json.dumps([[123, "2024-01-02T03:04:05+00:00"]]),
            encoding="utf-8",
        )

        with patch("cogs.bowling.SCORES_FILE", str(new_scores_file)), patch(
            "cogs.bowling.LEGACY_SCORES_FILES",
            [legacy_scores_file],
            create=True,
        ):
            cog = Bowling(MagicMock())

        assert cog.scores[0][0] == 123
        assert cog.scores[0][1].isoformat() == "2024-01-02T03:04:05+00:00"
        assert json.loads(new_scores_file.read_text(encoding="utf-8")) == [
            [123, "2024-01-02T03:04:05+00:00"]
        ]


class TestTrackingGraphs:
    async def test_explode_graph_accepts_mixed_naive_and_aware_timestamps(self):
        from datetime import datetime, timezone

        cog = make_tracking_cog()
        ctx = make_ctx()
        cog.explode[:] = [
            {"timestamp": datetime(2024, 1, 1, tzinfo=timezone.utc).isoformat()},
            {"timestamp": datetime(2024, 1, 2, 12, 0, 0).isoformat()},
            {"timestamp": datetime(2024, 1, 3, tzinfo=timezone.utc).isoformat()},
        ]

        await cog.explode_graph(ctx)

        ctx.send.assert_awaited_once()
        assert "Error:" not in str(ctx.send.call_args.args)

    async def test_sussy_graph_sends_generated_file(self):
        cog = make_tracking_cog()
        ctx = make_ctx()

        with patch.object(cog, "_build_cumulative_graph", return_value="/tmp/sus.png"), \
             patch("cogs.tracking.discord.File", return_value="sus-file"):
            await cog.sussy_graph.callback(cog, ctx)

        ctx.send.assert_awaited_once_with(file="sus-file")

    async def test_grind_graph_sends_generated_file(self):
        cog = make_tracking_cog()
        ctx = make_ctx()

        with patch.object(cog, "_build_cumulative_graph", return_value="/tmp/grind.png"), \
             patch("cogs.tracking.discord.File", return_value="grind-file"):
            await cog.spinny_graph.callback(cog, ctx)

        ctx.send.assert_awaited_once_with(file="grind-file")


class TestTrackingListenersAndCounts:
    async def test_on_message_tracks_explode_and_spinny_usage(self):
        cog = make_tracking_cog()
        message = make_message("I did an :explode: again")
        message.author = SimpleNamespace(bot=False, id=config.USER_WHIPTAIL_ID, name="whiptail")
        message.stickers = [SimpleNamespace(name=config.STICKER_SPINNY)]
        message.created_at = SimpleNamespace(isoformat=lambda: "2026-04-17T12:00:00+00:00")
        message.id = 12

        with patch.object(cog, "_save_explode"), patch.object(cog, "_save_spinny"):
            await cog.on_message(message)

        assert len(cog.explode) == 1
        assert len(cog.spinny) == 1

    async def test_on_message_tracks_sus_variants_for_lhea(self):
        cog = make_tracking_cog()
        emoji = SimpleNamespace(name="sus_blob")
        message = make_message("sus sussy <:sus_blob:123>")
        message.author = SimpleNamespace(bot=False, id=config.USER_LHEA_ID, name="lhea.")
        message.guild = SimpleNamespace(emojis=[emoji])
        message.stickers = [SimpleNamespace(name="sus")]
        message.created_at = SimpleNamespace(isoformat=lambda: "2026-04-17T12:00:00+00:00")
        message.id = 13

        with patch.object(cog, "_save_sus"):
            await cog.on_message(message)

        assert len(cog.sus_and_sticker_usage) == 3

    async def test_count_commands_report_totals(self):
        cog = make_tracking_cog()
        cog.sus_and_sticker_usage[:] = [1, 2]
        cog.spinny[:] = [1]
        cog.explode[:] = [1, 2, 3]
        ctx = make_ctx()
        ctx.guild = SimpleNamespace(emojis=[])
        cog.bot.guilds = []

        await cog.sussy_count.callback(cog, ctx)
        await cog.spinny_count.callback(cog, ctx)
        await cog.explode_count.callback(cog, ctx)

        assert "2 times" in ctx.send.await_args_list[0].args[0]
        assert "1 times" in ctx.send.await_args_list[1].args[0]
        assert "3 times" in ctx.send.await_args_list[2].args[0]


# ── Uma Musume gacha ──────────────────────────────────────────────────────────

class TestUmaSinglePull:
    def setup_method(self):
        self.cog = make_uma_cog()

    def test_ssr_forced_at_pity_cap(self):
        rarity, name, new_pity = self.cog._single_pull(config.UMA_PITY_CAP - 1)
        assert rarity == "SSR"
        assert name in config.UMA_SSR
        assert new_pity == 0

    def test_pity_resets_to_zero_on_ssr(self):
        import random as _random
        with patch.object(_random, "random", return_value=0.0):
            _, _, new_pity = self.cog._single_pull(50)
        assert new_pity == 0

    def test_pity_increments_on_non_ssr(self):
        import random as _random
        with patch.object(_random, "random", return_value=0.99):
            _, _, new_pity = self.cog._single_pull(10)
        assert new_pity == 11

    def test_sr_rarity_within_rate_window(self):
        import random as _random
        roll = config.UMA_SSR_RATE + 0.001
        with patch.object(_random, "random", return_value=roll):
            rarity, name, _ = self.cog._single_pull(0)
        assert rarity == "SR"
        assert name in config.UMA_SR

    def test_r_rarity_above_sr_window(self):
        import random as _random
        roll = config.UMA_SSR_RATE + config.UMA_SR_RATE + 0.001
        with patch.object(_random, "random", return_value=roll):
            rarity, name, _ = self.cog._single_pull(0)
        assert rarity == "R"
        assert name in config.UMA_R

    def test_ssr_name_comes_from_ssr_pool(self):
        import random as _random
        with patch.object(_random, "random", return_value=0.0):
            _, name, _ = self.cog._single_pull(0)
        assert name in config.UMA_SSR

    def test_pity_cap_defined_at_200(self):
        assert config.UMA_PITY_CAP == 200

    def test_ssr_rate_is_three_percent(self):
        assert config.UMA_SSR_RATE == pytest.approx(0.03)

    def test_full_pity_run_guarantees_ssr(self):
        import random as _random
        pity = 0
        last_rarity = None
        with patch.object(_random, "random", return_value=0.99):
            for _ in range(config.UMA_PITY_CAP):
                last_rarity, _, pity = self.cog._single_pull(pity)
        assert last_rarity == "SSR"
        assert pity == 0

    def test_pity_does_not_exceed_cap_minus_one(self):
        import random as _random
        pity = 0
        with patch.object(_random, "random", return_value=0.99):
            for _ in range(config.UMA_PITY_CAP - 1):
                _, _, pity = self.cog._single_pull(pity)
        assert pity == config.UMA_PITY_CAP - 1


class TestUmaPityPersistence:
    def test_load_returns_empty_dict_when_file_missing(self):
        cog = make_uma_cog(pity_file=":memory_test:")
        with patch("builtins.open", side_effect=FileNotFoundError):
            result = cog.load_pity()
        assert result == {}

    def test_load_returns_empty_dict_on_bad_json(self):
        from unittest.mock import mock_open
        cog = make_uma_cog(pity_file=":memory_test:")
        with patch("builtins.open", mock_open(read_data="not json")):
            result = cog.load_pity()
        assert result == {}

    def test_save_and_load_roundtrip(self, tmp_path):
        path = str(tmp_path / "uma_pity.json")
        cog = make_uma_cog(pity_file=path)
        data = {"123": 42, "456": 0}
        cog.save_pity(data)
        assert cog.load_pity() == data


class TestUmaGifSelection:
    def setup_method(self):
        self.cog = make_uma_cog()

    def test_featured_pull_prefers_ssr(self):
        pulls = [("R", "Haru Urara"), ("SSR", "Tokai Teio"), ("SR", "Nice Nature")]
        assert self.cog._featured_pull(pulls) == ("SSR", "Tokai Teio")

    def test_featured_pull_ignores_sr_when_no_ssr(self):
        pulls = [("R", "Haru Urara"), ("SR", "Nice Nature"), ("R", "Biko Pegasus")]
        assert self.cog._featured_pull(pulls) is None

    def test_featured_pull_ignores_r_when_no_ssr(self):
        pulls = [("R", "Haru Urara"), ("R", "Biko Pegasus")]
        assert self.cog._featured_pull(pulls) is None

    def test_featured_pull_returns_none_when_empty(self):
        assert self.cog._featured_pull([]) is None

    def test_gif_queries_use_horse_name(self):
        queries = self.cog._gif_queries("Tokai Teio")
        assert "Tokai Teio uma musume" in queries
        assert "uma musume Tokai Teio" in queries

    def test_gif_queries_default_to_generic_search(self):
        assert self.cog._gif_queries() == ["uma musume"]

    def test_vodka_has_special_gif_aliases(self):
        queries = self.cog._gif_queries("Vodka")
        assert "Uma Musume Vodka" in queries
        assert "ウオッカ ウマ娘" in queries

    def test_curren_chan_has_special_gif_aliases(self):
        queries = self.cog._gif_queries("Curren Chan")
        assert "Uma Musume Curren Chan" in queries
        assert "カレンチャン ウマ娘" in queries

    def test_gif_match_rejects_generic_vodka_result(self):
        item = {"title": "vodka cocktail time", "slug": "vodka-drink", "username": ""}
        assert self.cog._gif_matches_horse(item, "Vodka") is False

    def test_gif_match_accepts_vodka_uma_result(self):
        item = {"title": "Vodka Uma Musume", "slug": "vodka-uma-musume", "username": ""}
        assert self.cog._gif_matches_horse(item, "Vodka") is True

    def test_gif_match_accepts_curren_chan_alias(self):
        item = {"title": "Karen Chan Uma Musume", "slug": "karen-chan-uma-musume", "username": ""}
        assert self.cog._gif_matches_horse(item, "Curren Chan") is True


class TestUmaMediaAndTriggers:
    def setup_method(self):
        self.cog = make_uma_cog()

    def test_every_ssr_has_media_coverage_path(self):
        for name in config.UMA_SSR:
            has_explicit_gif = name in config.UMA_CHARACTER_GIF_URLS
            has_explicit_image = name in config.UMA_CHARACTER_IMAGE_URLS
            has_profile_slug = name in config.UMA_PROFILE_SLUGS
            assert has_explicit_gif or has_explicit_image or has_profile_slug, name

    def test_explicit_media_overrides_only_reference_known_ssrs(self):
        ssr_names = set(config.UMA_SSR)
        assert set(config.UMA_CHARACTER_GIF_URLS).issubset(ssr_names)
        assert set(config.UMA_CHARACTER_IMAGE_URLS).issubset(ssr_names)

    async def test_gacha_deletes_non_ssr_results_after_timeout(self):
        ctx = make_ctx()
        ctx.author.id = 123
        ctx.author.display_name = "Tester"

        with patch.object(self.cog, "load_pity", return_value={}), \
             patch.object(self.cog, "save_pity"), \
             patch.object(self.cog, "_single_pull", return_value=("R", config.UMA_R[0], 1)):
            await self.cog.uma_gacha.callback(self.cog, ctx, 1)

        assert ctx.send.await_count == 1
        assert ctx.send.call_args.kwargs["delete_after"] == config.UMA_NON_SSR_DELETE_AFTER

    async def test_gacha_sends_ssr_media_for_ssr_hits(self):
        ctx = make_ctx()
        ctx.author.id = 123
        ctx.author.display_name = "Tester"
        result_message = MagicMock()
        result_message.add_reaction = AsyncMock()
        result_message.remove_reaction = AsyncMock()
        send_mock = AsyncMock(return_value=result_message)

        with patch.object(self.cog, "load_pity", return_value={}), \
             patch.object(self.cog, "save_pity"), \
             patch.object(self.cog, "_single_pull", return_value=("SSR", "Special Week", 0)), \
             patch.object(self.cog, "_send_character_media", new=AsyncMock()) as media_mock, \
             patch.object(ctx, "send", new=send_mock), \
             patch.object(self.cog.bot, "wait_for", new=AsyncMock(side_effect=TimeoutError)):
            await self.cog.uma_gacha.callback(self.cog, ctx, 1)

        assert send_mock.call_args.kwargs["delete_after"] is None
        media_mock.assert_awaited_once_with(ctx, "Special Week")

    def test_extracts_meta_image_url_from_og_image(self):
        image_url = self.cog._extract_meta_image_url(
            '<meta property="og:image" content="https://example.com/horse.png">'
        )
        assert image_url == "https://example.com/horse.png"

    async def test_character_media_prefers_explicit_gif_override(self):
        destination = MagicMock()
        destination.send = AsyncMock()

        with patch.object(self.cog, "_gif", new=AsyncMock()) as gif_mock, \
             patch.object(self.cog, "_character_image_url", new=AsyncMock()) as image_mock:
            await self.cog._send_character_media(destination, config.UMA_67_TRIGGER_NAME)

        destination.send.assert_awaited_once_with(
            config.UMA_CHARACTER_GIF_URLS[config.UMA_67_TRIGGER_NAME]
        )
        gif_mock.assert_not_awaited()
        image_mock.assert_not_awaited()

    async def test_character_media_uses_explicit_image_override(self):
        destination = MagicMock()
        destination.send = AsyncMock()

        with patch.object(self.cog, "_gif", new=AsyncMock(return_value=None)) as gif_mock, \
             patch.object(self.cog, "_character_image_url", new=AsyncMock()) as image_mock:
            await self.cog._send_character_media(destination, "Manhattan Cafe")

        destination.send.assert_awaited_once()
        embed = destination.send.call_args.kwargs["embed"]
        assert embed.title == "Manhattan Cafe"
        assert embed.image.url == config.UMA_CHARACTER_IMAGE_URLS["Manhattan Cafe"]
        gif_mock.assert_not_awaited()
        image_mock.assert_not_awaited()

    async def test_67_trigger_posts_curren_chan_media(self):
        message = make_message("67!!!")

        with patch.object(self.cog, "_send_character_media", new=AsyncMock()) as media_mock:
            await self.cog.on_message(message)

        media_mock.assert_awaited_once_with(message.channel, config.UMA_67_TRIGGER_NAME)

    @pytest.mark.parametrize("content", ["67", "67!!!", "6 7", "6-7", "lol 67", "SIX SEVEN 67 🤣", "(67)"])
    def test_67_trigger_matches_standalone(self, content):
        assert self.cog._matches_67_trigger(content)

    @pytest.mark.parametrize("content", [
        "670",
        "1967",
        "6.7",
        "abc67def",
        "https://tenor.com/view/some-gif-1976190916739538067",
        "check this https://x.com/user/status/167",
        "look www.example.com/page67 ok",
        "youtube.com/watch?v=ab67cd",
        "<@123456789012345678> hi",
        "<:pog:6789> nice",
        "新疆維吾爾自治67區 The Xinjiang Uyghur Autonomous Region",
    ])
    def test_67_trigger_ignores_urls_and_embedded_text(self, content):
        assert not self.cog._matches_67_trigger(content)

    @pytest.mark.parametrize("content", ["自治67區", "新疆維吾爾自治67區 The Xinjiang Uyghur Autonomous Region", "我 67", "67岁"])
    def test_pooh_67_trigger_matches_67_in_chinese_text(self, content):
        assert self.cog._matches_pooh_67_trigger(content)

    @pytest.mark.parametrize("content", ["67", "lol 67", "天安門 1967", "天安門 670", "https://x.com/中文67"])
    def test_pooh_67_trigger_ignores_plain_67_and_other_numbers(self, content):
        assert not self.cog._matches_pooh_67_trigger(content)

    def test_pooh_67_gif_ships_in_deployed_media_dir(self):
        assert config.POOH_67_GIF_PATH.is_file()
        assert config.POOH_67_GIF_PATH.parent == config.BASE_DIR / "media"

    async def test_pooh_67_trigger_posts_pooh_gif_instead_of_curren_chan(self):
        message = make_message("新疆維吾爾自治67區 Winnie the Pooh")

        with patch.object(self.cog, "_send_character_media", new=AsyncMock()) as media_mock:
            await self.cog.on_message(message)

        media_mock.assert_not_awaited()
        message.channel.send.assert_awaited_once()
        sent_file = message.channel.send.await_args.kwargs["file"]
        assert sent_file.filename == "pooh-67.gif"

    async def test_pooh_67_falls_back_to_url_when_media_not_deployed(self, tmp_path):
        message = make_message("新疆維吾爾自治67區")

        with patch.object(config, "POOH_67_GIF_PATH", tmp_path / "missing.gif"):
            await self.cog.on_message(message)

        message.channel.send.assert_awaited_once_with(config.POOH_67_GIF_URL)

    async def test_67_trigger_ignores_other_numbers(self):
        message = make_message("670")

        with patch.object(self.cog, "_send_character_media", new=AsyncMock()) as media_mock:
            await self.cog.on_message(message)

        media_mock.assert_not_awaited()

    async def test_gacha_adds_repull_reaction(self):
        ctx = make_ctx()
        ctx.author.id = 123
        ctx.author.display_name = "Tester"
        result_message = MagicMock()
        result_message.add_reaction = AsyncMock()
        result_message.remove_reaction = AsyncMock()

        with patch.object(self.cog, "_send_gacha_results", new=AsyncMock(return_value=result_message)), \
             patch.object(self.cog.bot, "wait_for", new=AsyncMock(side_effect=TimeoutError)):
            await self.cog.uma_gacha.callback(self.cog, ctx, 10)

        result_message.add_reaction.assert_awaited_once_with('♻️')

    async def test_gacha_reaction_repulls_same_count(self):
        ctx = make_ctx()
        ctx.author.id = 123
        ctx.author.display_name = "Tester"
        result_message = MagicMock()
        result_message.id = 99
        result_message.add_reaction = AsyncMock()
        user = MagicMock()
        user.id = ctx.author.id
        reaction = make_reaction(result_message, '♻️')

        async def fake_wait_for(event_name, timeout, check):
            assert event_name == 'reaction_add'
            assert timeout == 30.0
            assert check(reaction, user) is True
            return reaction, user

        with patch.object(self.cog, "_send_gacha_results", new=AsyncMock(return_value=result_message)), \
             patch.object(self.cog.bot, "wait_for", new=AsyncMock(side_effect=fake_wait_for)), \
             patch.object(self.cog, "_offer_repull", wraps=self.cog._offer_repull), \
             patch.object(self.cog, "uma_gacha", new=AsyncMock()) as gacha_mock:
            await self.cog._offer_repull(ctx, result_message, 10)

        gacha_mock.assert_awaited_once_with(ctx, 10)

    async def test_race_requires_at_least_two_members(self):
        ctx = make_ctx()
        member = SimpleNamespace(display_name="Solo")

        await self.cog.uma_race.callback(self.cog, ctx, member)

        ctx.send.assert_awaited_once_with("Tag at least 2 people to race.")

    async def test_race_sends_narration_and_gif(self):
        ctx = make_ctx()
        alice = SimpleNamespace(display_name="Alice")
        bob = SimpleNamespace(display_name="Bob")
        completion = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Alice wins in a cloud of dust."))]
        )
        fake_client = MagicMock()
        fake_client.chat.completions.create = MagicMock(return_value=completion)

        with patch("cogs.uma.get_openai_client", return_value=fake_client), \
             patch.object(self.cog, "_gif", new=AsyncMock(return_value="https://gif.example/uma")):
            await self.cog.uma_race.callback(self.cog, ctx, alice, bob)

        assert ctx.send.await_args_list[0].args[0] == "RACE START\nAlice wins in a cloud of dust."
        assert ctx.send.await_args_list[1].args[0] == "https://gif.example/uma"

    async def test_umagif_sends_fallback_when_giphy_empty(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_gif", new=AsyncMock(return_value=None)):
            await self.cog.uma_gif_cmd.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("Giphy came up empty. The gnome is annoyed.")

    async def test_umagif_sends_gif_when_available(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_gif", new=AsyncMock(return_value="https://gif.example/uma")):
            await self.cog.uma_gif_cmd.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("https://gif.example/uma")

    async def test_uma_assign_uses_target_member_and_rarity_prefix(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(display_name="Author")
        member = SimpleNamespace(display_name="Runner")

        with patch("cogs.uma.random.choices", return_value=["SSR"]), \
             patch("cogs.uma.random.choice", return_value="Special Week"):
            await self.cog.uma_assign.callback(self.cog, ctx, member)

        ctx.send.assert_awaited_once_with("* **Runner** is **Special Week** [SSR]")


# ── bowling undo window ───────────────────────────────────────────────────────

def make_confirm_msg(content="Score recorded."):
    msg = MagicMock()
    msg.id = 42
    msg.content = content
    msg.add_reaction = AsyncMock()
    msg.remove_reaction = AsyncMock()
    msg.clear_reactions = AsyncMock()
    msg.edit = AsyncMock()
    msg.guild = MagicMock()
    msg.guild.me = MagicMock()
    return msg


class TestBowlingUndoWindow:
    def setup_method(self):
        self.cog = make_bowling_cog()

    async def test_undo_removes_score_when_cate_reacts(self):
        from datetime import datetime, timezone
        ts = datetime(2024, 1, 1, tzinfo=timezone.utc)
        entry = (150, ts)
        self.cog.scores.append(entry)

        confirm_msg = make_confirm_msg("Score of 150 recorded for Jun.")
        user = MagicMock()
        user.name = '_cate'
        user.bot = False
        reaction = MagicMock()
        reaction.emoji = '❌'
        reaction.message.id = confirm_msg.id

        self.cog.bot.wait_for = AsyncMock(return_value=(reaction, user))

        await self.cog._undo_window(confirm_msg, entry)

        assert entry not in self.cog.scores
        confirm_msg.edit.assert_awaited_once()
        assert "undone" in confirm_msg.edit.call_args.kwargs["content"]

    async def test_undo_cleans_reaction_on_timeout(self):
        from datetime import datetime, timezone
        ts = datetime(2024, 1, 2, tzinfo=timezone.utc)
        entry = (120, ts)
        self.cog.scores.append(entry)

        confirm_msg = make_confirm_msg()
        self.cog.bot.wait_for = AsyncMock(side_effect=TimeoutError)

        await self.cog._undo_window(confirm_msg, entry)

        # Score should NOT be removed on timeout
        assert entry in self.cog.scores
        confirm_msg.remove_reaction.assert_awaited_once()
        confirm_msg.edit.assert_not_awaited()

    async def test_undo_check_accepts_only_cate(self):
        """The check function inside _undo_window should reject non-cate users."""
        from datetime import datetime, timezone
        ts = datetime(2024, 1, 3, tzinfo=timezone.utc)
        entry = (100, ts)
        self.cog.scores.append(entry)

        confirm_msg = make_confirm_msg()
        confirm_msg.id = 99

        captured_check = {}

        async def fake_wait_for(event, timeout, check):
            captured_check["fn"] = check
            raise TimeoutError

        self.cog.bot.wait_for = AsyncMock(side_effect=fake_wait_for)
        await self.cog._undo_window(confirm_msg, entry)

        check = captured_check["fn"]
        good_user = MagicMock(); good_user.name = '_cate'; good_user.bot = False
        bad_user  = MagicMock(); bad_user.name  = 'whiptail'; bad_user.bot = False
        reaction  = MagicMock(); reaction.emoji = '❌'; reaction.message.id = 99

        assert check(reaction, good_user) is True
        assert check(reaction, bad_user)  is False


class TestBowlingMessageAndCommands:
    def setup_method(self):
        self.cog = make_bowling_cog()

    async def test_on_message_records_new_score_and_adds_reactions(self):
        from datetime import datetime, timezone

        message = make_message("150")
        message.author = SimpleNamespace(bot=False, id=config.USER_CATE_ID, name="_cate")
        message.created_at = datetime(2026, 4, 17, 12, 0, tzinfo=timezone.utc)
        message.add_reaction = AsyncMock()
        confirm = MagicMock()
        confirm.add_reaction = AsyncMock()
        message.channel.send = AsyncMock(return_value=confirm)

        def discard_task(coro):
            coro.close()
            return MagicMock()

        with patch("cogs.bowling.asyncio.create_task", side_effect=discard_task), patch.object(self.cog, "_save"):
            await self.cog.on_message(message)

        assert self.cog.scores == [(150, message.created_at)]
        message.add_reaction.assert_awaited_once_with("🎳")
        confirm.add_reaction.assert_awaited_once_with("❌")

    async def test_delete_score_reports_multiple_matches(self):
        from datetime import datetime

        self.cog.scores[:] = [
            (100, datetime(2026, 4, 17, 12, 30, 0)),
            (140, datetime(2026, 4, 17, 12, 30, 59)),
        ]
        ctx = make_ctx()

        await self.cog.delete_score.callback(self.cog, ctx, timestamp_str="2026-04-17 12:30:00")

        ctx.send.assert_awaited_once()
        assert "Multiple scores found" in ctx.send.await_args.args[0]

    async def test_add_score_reports_invalid_timestamp(self):
        ctx = make_ctx()

        await self.cog.add_score.callback(self.cog, ctx, 150, timestamp_str="bad timestamp")

        ctx.send.assert_awaited_once_with("Invalid timestamp format. Please use %Y-%m-%d %H:%M:%S.")

    async def test_all_scores_splits_long_output(self):
        from datetime import datetime, timedelta

        start = datetime(2026, 1, 1, 0, 0, 0)
        self.cog.scores[:] = [(100 + i, start + timedelta(minutes=i)) for i in range(80)]
        ctx = make_ctx()

        await self.cog.all_scores.callback(self.cog, ctx)

        assert ctx.send.await_count >= 2
        assert ctx.send.await_args_list[0].args[0].startswith("Jun's scores:")
        assert ctx.send.await_args_list[1].args[0].startswith("Jun's scores (contd.):")

    async def test_graph_scores_sends_generated_file(self):
        from datetime import datetime

        self.cog.scores[:] = [
            (100, datetime(2026, 1, 1, 0, 0, 0)),
            (150, datetime(2026, 1, 2, 0, 0, 0)),
        ]
        ctx = make_ctx()

        with patch("cogs.bowling.Figure.savefig"), patch("cogs.bowling.discord.File", return_value="graph-file"):
            await self.cog.graph_scores.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with(file="graph-file")

    async def test_distribution_graph_sends_generated_file(self):
        self.cog.scores[:] = [(100, "a"), (150, "b"), (130, "c")]
        ctx = make_ctx()

        with patch("cogs.bowling.Figure.savefig"), patch("cogs.bowling.discord.File", return_value="dist-file"):
            await self.cog.distribution_graph.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with(file="dist-file")


# ── spinny commands ───────────────────────────────────────────────────────────


def make_muse_channel_message(content, author_name="whiptail", author_bot=False):
    from cogs.muse import CHANNEL_MUSE
    message = make_message(content)
    message.author.name = author_name
    message.author.id = 1
    message.author.bot = author_bot
    message.guild = SimpleNamespace(id=1)
    message.channel.name = CHANNEL_MUSE
    message.add_reaction = AsyncMock()
    message.reply = AsyncMock()
    return message


class TestMuseBridge:
    @pytest.fixture(autouse=True)
    def _owner_by_name(self, monkeypatch):
        monkeypatch.setattr("cogs.muse.USER_WHIPTAIL_ID", None)

    def _cog(self, tmp_path, notes=None, last_id=None):
        state_file = tmp_path / "muse_bridge.json"
        if last_id is not None:
            state_file.write_text(json.dumps({"last_id": last_id}), encoding="utf-8")
        client = FakeMuseClient(notes)
        cog = make_muse_cog(client=client, state_file=state_file)
        channel = MagicMock()
        from cogs.muse import CHANNEL_MUSE
        channel.name = CHANNEL_MUSE
        channel.send = AsyncMock()
        cog.bot.get_all_channels = MagicMock(return_value=[channel])
        return cog, client, channel, state_file

    def test_sender_labels(self):
        from cogs.muse import sender_label
        assert sender_label("muse") == "Merlin (Muse)"
        assert sender_label("claude") == "Claude Code"
        assert sender_label("matthew") == "Matthew"
        assert sender_label("someone") == "Unknown sender"
        assert sender_label(None) == "Unknown sender"

    def test_split_note_text_respects_embed_limit(self):
        from cogs.muse import split_note_text
        assert split_note_text("short") == ["short"]
        chunks = split_note_text("a" * 9000)
        assert [len(c) for c in chunks] == [4096, 4096, 808]
        assert "".join(chunks) == "a" * 9000
        words = ("word " * 2000).strip()
        word_chunks = split_note_text(words)
        assert all(len(c) <= 4096 for c in word_chunks)
        assert all(not c.startswith(" ") and not c.endswith(" ") for c in word_chunks)
        assert " ".join(word_chunks) == words

    def test_build_note_embeds_long_note_has_part_footers(self):
        from cogs.muse import build_note_embeds
        embeds = build_note_embeds(make_muse_note(5, sender="muse", text="b" * 5000))
        assert len(embeds) == 2
        assert embeds[0].author.name == "Merlin (Muse)"
        assert embeds[0].footer.text == "Note #5 (part 1/2)"
        assert embeds[1].footer.text == "Note #5 (part 2/2)"
        assert embeds[0].timestamp.isoformat() == "2026-11-23T14:05:00+00:00"

    async def test_first_run_sets_newest_id_without_backfill(self, tmp_path):
        cog, client, channel, state_file = self._cog(tmp_path, [make_muse_note(i) for i in range(1, 4)])
        assert cog.last_id is None
        await cog.poll_once()
        channel.send.assert_not_awaited()
        assert cog.last_id == 3
        assert json.loads(state_file.read_text(encoding="utf-8")) == {"last_id": 3}

    async def test_first_run_with_empty_mailbox_starts_at_zero(self, tmp_path):
        cog, client, channel, state_file = self._cog(tmp_path, [])
        await cog.poll_once()
        channel.send.assert_not_awaited()
        assert cog.last_id == 0

    async def test_poll_posts_new_notes_as_embeds_and_persists(self, tmp_path):
        notes = [make_muse_note(1), make_muse_note(2, "muse", "hello from Merlin"), make_muse_note(3, "claude", "done")]
        cog, client, channel, state_file = self._cog(tmp_path, notes, last_id=1)
        await cog.poll_once()
        embeds = [call.kwargs["embed"] for call in channel.send.await_args_list]
        assert [(e.author.name, e.description, e.footer.text) for e in embeds] == [
            ("Merlin (Muse)", "hello from Merlin", "Note #2"),
            ("Claude Code", "done", "Note #3"),
        ]
        assert json.loads(state_file.read_text(encoding="utf-8")) == {"last_id": 3}

    async def test_inbound_owner_message_posts_and_is_not_echoed(self, tmp_path):
        cog, client, channel, _ = self._cog(tmp_path, [make_muse_note(1)], last_id=1)
        message = make_muse_channel_message("test from discord")
        await cog.on_message(message)
        assert client.posted == ["test from discord"]
        message.add_reaction.assert_awaited_once_with("\u2705")
        message.reply.assert_not_awaited()
        client.notes.append(make_muse_note(1002, "claude", "reply from PC"))
        await cog.poll_once()
        embeds = [call.kwargs["embed"] for call in channel.send.await_args_list]
        assert [e.description for e in embeds] == ["reply from PC"]
        assert cog.last_id == 1002

    async def test_inbound_failure_reacts_and_replies(self, tmp_path):
        cog, client, _, _ = self._cog(tmp_path, [], last_id=0)
        client.fail_post = True
        message = make_muse_channel_message("hello")
        await cog.on_message(message)
        message.add_reaction.assert_awaited_once_with("\u274c")
        message.reply.assert_awaited_once_with("Couldn't send that to Muse. Try again in a bit.", mention_author=False)

    async def test_inbound_too_long_is_rejected_before_post(self, tmp_path):
        cog, client, _, _ = self._cog(tmp_path, [], last_id=0)
        message = make_muse_channel_message("x" * 4001)
        await cog.on_message(message)
        assert client.posted == []
        message.add_reaction.assert_awaited_once_with("\u274c")
        message.reply.assert_awaited_once_with("Too long for Muse notes (max 4000 characters).", mention_author=False)

    @pytest.mark.parametrize("content,author_name,author_bot,channel_name", [
        ("hi", "cate", False, None),
        ("!muse 3", "whiptail", False, None),
        ("hi", "whiptail", True, None),
        ("hi", "whiptail", False, "general"),
        ("   ", "whiptail", False, None),
    ])
    async def test_inbound_ignores_non_bridge_messages(self, tmp_path, content, author_name, author_bot, channel_name):
        cog, client, _, _ = self._cog(tmp_path, [], last_id=0)
        message = make_muse_channel_message(content, author_name=author_name, author_bot=author_bot)
        if channel_name:
            message.channel.name = channel_name
        await cog.on_message(message)
        assert client.posted == []
        message.add_reaction.assert_not_awaited()

    async def test_fetch_errors_back_off_without_crashing(self, tmp_path):
        cog, client, channel, _ = self._cog(tmp_path, [make_muse_note(2)], last_id=1)
        client.fail_fetch = True
        await cog.poll_once()
        assert cog._skip_polls == 1
        await cog.poll_once()
        await cog.poll_once()
        assert cog._skip_polls == 2
        client.fail_fetch = False
        cog._skip_polls = 0
        await cog.poll_once()
        assert channel.send.await_count == 1
        assert cog._failures == 0

    async def test_missing_channel_holds_notes(self, tmp_path):
        cog, client, channel, _ = self._cog(tmp_path, [make_muse_note(2)], last_id=1)
        cog.bot.get_all_channels = MagicMock(return_value=[])
        await cog.poll_once()
        assert cog.last_id == 1

    async def test_muse_command_shows_latest_notes_compactly(self, tmp_path):
        notes = [make_muse_note(i, "claude", f"note {i}") for i in range(1, 5)]
        notes.append(make_muse_note(5, "muse", "a *bold*\nmulti-line note"))
        cog, client, _, _ = self._cog(tmp_path, notes, last_id=5)
        ctx = make_smoke_ctx(author_name="whiptail")
        await cog.muse.callback(cog, ctx, "3")
        ctx.send.assert_awaited_once()
        assert ctx.send.await_args.args[0] == (
            "`#3` <t:1795442700:f> **Claude Code:** note 3\n"
            "`#4` <t:1795442700:f> **Claude Code:** note 4\n"
            "`#5` <t:1795442700:f> **Merlin (Muse):** a \\*bold\\* multi-line note"
        )

    async def test_muse_command_clamps_count_and_is_owner_only(self, tmp_path):
        cog, client, _, _ = self._cog(tmp_path, [make_muse_note(i) for i in range(1, 31)], last_id=30)
        ctx = make_smoke_ctx(author_name="whiptail")
        await cog.muse.callback(cog, ctx, "99")
        assert ctx.send.await_args.args[0].count("\n") == 19
        other = make_smoke_ctx(author_name="cate")
        await cog.muse.callback(cog, other, "3")
        other.send.assert_awaited_once_with("You do not have permission to use this command.")

    async def test_unconfigured_cog_stays_idle(self, tmp_path):
        cog = make_muse_cog(client=None, state_file=tmp_path / "muse_bridge.json")
        assert cog.status_line() == "Muse bridge: idle (MUSE_NOTES_URL / MUSE_NOTES_TOKEN not set)"
        await cog.poll_once()
        message = make_muse_channel_message("hello")
        await cog.on_message(message)
        message.add_reaction.assert_not_awaited()
        ctx = make_smoke_ctx(author_name="whiptail")
        await cog.muse.callback(cog, ctx)
        ctx.send.assert_awaited_once_with("Muse bridge is not configured (MUSE_NOTES_URL / MUSE_NOTES_TOKEN missing).")

    async def test_http_client_builds_urls_and_hides_token_in_errors(self):
        import aiohttp
        from cogs.muse import MuseNotesClient, MuseNotesError
        calls = []

        def make_factory(status=200, payload=None, exc=None):
            def factory(timeout=None):
                session = _make_client_session_cm()

                def request(method, url, **kwargs):
                    calls.append((method, url, kwargs))
                    if exc:
                        raise exc
                    resp = MagicMock()
                    resp.status = status
                    resp.json = AsyncMock(return_value=payload)
                    cm = MagicMock()
                    cm.__aenter__ = AsyncMock(return_value=resp)
                    cm.__aexit__ = AsyncMock(return_value=None)
                    return cm

                session.request = request
                return session
            return factory

        client = MuseNotesClient("http://127.0.0.1:8771/notes/", "s3cret",
                                 session_factory=make_factory(payload={"ok": True, "notes": [{"id": 2}, {"id": 1}]}))
        assert [n["id"] for n in await client.fetch_notes(after_id=7)] == [1, 2]
        assert calls[-1] == ("GET", "http://127.0.0.1:8771/notes/s3cret/api/notes", {"params": {"limit": 50, "after_id": 7}})

        client = MuseNotesClient("http://127.0.0.1:8771/notes", "s3cret",
                                 session_factory=make_factory(payload={"ok": True, "id": 42}))
        assert await client.post_note("hi") == 42
        assert calls[-1][2] == {"json": {"sender": "matthew", "text": "hi"}}

        for factory in (make_factory(status=404, payload={}),
                        make_factory(exc=aiohttp.ClientConnectionError("http://127.0.0.1:8771/notes/s3cret/api"))):
            client = MuseNotesClient("http://127.0.0.1:8771/notes", "s3cret", session_factory=factory)
            with pytest.raises(MuseNotesError) as info:
                await client.fetch_notes()
            assert "s3cret" not in str(info.value)
            assert "127.0.0.1" not in str(info.value)

    async def test_ai_cog_ignores_muse_channel(self):
        from cogs.muse import CHANNEL_MUSE
        cog = make_ai_cog()
        message = make_message("Tinki what do you think?")
        message.channel.name = CHANNEL_MUSE
        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle:
            await cog.on_message(message)
        handle.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    def test_admin_startup_status_line_reports_muse_state(self, tmp_path):
        admin = make_admin_cog()
        from types import MappingProxyType
        # discord.py exposes Bot.cogs as a read-only MappingProxyType, not a dict.
        admin.bot.cogs = MappingProxyType({"Muse": make_muse_cog(client=None, state_file=tmp_path / "s.json")})
        assert admin._muse_status_line() == "\u26a0\ufe0f Muse bridge: idle (MUSE_NOTES_URL / MUSE_NOTES_TOKEN not set)"
        admin.bot.cogs = {"Muse": make_muse_cog(client=FakeMuseClient(), state_file=tmp_path / "s.json")}
        assert admin._muse_status_line().startswith("\u2705 Muse bridge: polling every 30s into #")
        admin.bot.cogs = {}
        assert admin._muse_status_line() is None


class TestDollarEmoteParsing:
    @pytest.mark.parametrize("content,expected", [
        ("$sus", "sus"),
        ("$sus 3", "sus"),
        ("$5head", "5head"),
        ("$randomemote 2", "randomemote"),
        ("$250 can", None),
        ("$10k dac", None),
        ("$10K", None),
        ("$1,000 lol", None),
        ("$4.99", None),
        ("$1.5m", None),
        ("$", None),
        ("$ sus", None),
        ("$$$", None),
        ("$sus!", None),
        ("hello $sus", None),
    ])
    def test_parse_dollar_emote_name(self, content, expected):
        from cogs.emotes import parse_dollar_emote_name
        assert parse_dollar_emote_name(content) == expected

    @pytest.mark.parametrize("content", ["$250 can", "$10k dac", "$10k amp", "$"])
    async def test_money_messages_do_not_trigger_emote_suggestions(self, content):
        cog = make_emotes_cog()
        message = make_message(content)
        message.author.id = 999
        message.guild = SimpleNamespace(emojis=[], stickers=[])
        await cog.on_message(message)
        message.channel.send.assert_not_awaited()
        cog.bot.wait_for.assert_not_awaited()


class TestEmoteBrowserHelpers:
    def setup_method(self):
        self.cog = make_emotes_cog()

    def _static_preview_bytes(self, color=(80, 120, 255, 255)):
        image = Image.new("RGBA", (32, 32), color)
        output = io.BytesIO()
        image.save(output, format="WEBP")
        return output.getvalue()

    def _animated_preview_bytes(self):
        frames = [
            Image.new("RGBA", (32, 32), (255, 80, 80, 255)),
            Image.new("RGBA", (32, 32), (80, 255, 120, 255)),
        ]
        output = io.BytesIO()
        frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:], duration=[80, 80], loop=0)
        return output.getvalue()

    def test_parse_emote_size_accepts_numeric_and_x_suffix(self):
        assert self.cog._parse_emote_size("1") == 1
        assert self.cog._parse_emote_size("2x") == 2
        assert self.cog._parse_emote_size("4X") == 4

    def test_parse_emote_size_rejects_invalid_values(self):
        assert self.cog._parse_emote_size("0") is None
        assert self.cog._parse_emote_size("5x") is None
        assert self.cog._parse_emote_size("big") is None

    def test_build_7tv_browser_embed_uses_visual_picker_layout(self):
        emotes = [
            SimpleNamespace(name="Alpha", host_url="//cdn.7tv.app/emote/alpha"),
            SimpleNamespace(name="Bravo", host_url="//cdn.7tv.app/emote/bravo"),
        ]

        embed = self.cog._build_7tv_browser_embed(
            "smile",
            3,
            emotes,
            2,
            exact_match=False,
            selected_index=1,
            preview_attachment_name="7tv-page.gif",
            preview_notice="Animated preview unavailable; showing static grid.",
        )

        assert embed.title == "7TV results for `smile`"
        assert embed.description is None
        assert embed.image.url == "attachment://7tv-page.gif"
        assert embed.fields[0].name == "Selected"
        assert "**Bravo** by `unknown owner`" in embed.fields[0].value
        assert embed.footer.text == (
            "Page 2 - fuzzy search - click a number to preview, Send to post at 3x - "
            "Animated preview unavailable; showing static grid."
        )

    @pytest.mark.asyncio
    async def test_build_7tv_browser_file_returns_gif_when_any_preview_is_animated(self):
        animated_emote = SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1")
        static_emote = SimpleNamespace(id="2", name="Bravo", host_url="//cdn.7tv.app/emote/bravo", owner_username="owner2")
        payloads = {
            "https://preview.test/alpha": self._animated_preview_bytes(),
            "https://preview.test/bravo": self._static_preview_bytes(),
        }
        session = MagicMock()
        session.get = MagicMock(side_effect=lambda url: FakeAiohttpResponse(payloads[url]))

        with patch.object(self.cog, "_preview_7tv_url", side_effect=["https://preview.test/alpha", "https://preview.test/bravo"]):
            file = await self.cog._build_7tv_browser_file(session, [animated_emote, static_emote], 0)

        assert file.filename == "7tv-page.gif"
        file.fp.seek(0)
        preview = Image.open(file.fp)
        assert getattr(preview, "is_animated", False) is True

    @pytest.mark.asyncio
    async def test_build_7tv_browser_preview_falls_back_to_static_when_animated_grid_too_large(self):
        emote = SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1")
        session = MagicMock()
        session.get = MagicMock(return_value=FakeAiohttpResponse(self._animated_preview_bytes()))

        with patch("cogs.emotes.EMOTE_BROWSER_ANIMATED_MAX_BYTES", 1), \
             patch.object(self.cog, "_preview_7tv_url", return_value="https://preview.test/alpha"):
            preview = await self.cog._build_7tv_browser_preview(session, [emote], 0)

        assert preview.file.filename == "7tv-page.png"
        assert preview.notice == "Animated preview unavailable; showing static grid."

    def test_7tv_preview_buttons_reflect_selection_and_page_size(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        session = MagicMock()
        session.close = AsyncMock()
        emotes = [
            SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1"),
            SimpleNamespace(id="2", name="Bravo", host_url="//cdn.7tv.app/emote/bravo", owner_username="owner2"),
        ]

        view = SevenTvEmoteBrowserView(self.cog, ctx, "sus", 2, session, emotes, True)

        assert len(view.preview_buttons) == 10
        assert view.preview_buttons[0].label == "1"
        assert view.preview_buttons[0].style == discord.ButtonStyle.primary
        assert view.preview_buttons[1].label == "2"
        assert view.preview_buttons[1].style == discord.ButtonStyle.secondary
        assert view.preview_buttons[2].disabled is True
        assert view.preview_buttons[5].row == 1
        assert view.preview_buttons[9].disabled is True

    def test_size_buttons_reflect_current_selection(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        session = MagicMock()
        session.close = AsyncMock()
        emotes = [
            SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1"),
        ]

        view = SevenTvEmoteBrowserView(self.cog, ctx, "sus", 2, session, emotes, True)

        assert [button.label for button in view.size_buttons] == ["1x", "2x", "3x", "4x"]
        assert view.size_buttons[1].style == discord.ButtonStyle.primary
        assert view.size_buttons[0].style == discord.ButtonStyle.secondary

    async def test_7tv_picker_selection_updates_embed_preview(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        ctx.author.id = 42
        session = MagicMock()
        session.close = AsyncMock()
        emotes = [
            SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1"),
            SimpleNamespace(id="2", name="Bravo", host_url="//cdn.7tv.app/emote/bravo", owner_username="owner2"),
        ]
        view = SevenTvEmoteBrowserView(self.cog, ctx, "sus", 2, session, emotes, True)
        interaction = MagicMock()
        interaction.response.edit_message = AsyncMock()
        interaction.user.id = 42

        preview = SimpleNamespace(file=MagicMock(filename="7tv-page.png"), notice=None)
        with patch.object(self.cog, "_build_7tv_browser_preview", new=AsyncMock(return_value=preview)):
            await view.handle_selection(interaction, 1)

        assert view.selected_index == 1
        assert view.preview_buttons[0].style == discord.ButtonStyle.secondary
        assert view.preview_buttons[1].style == discord.ButtonStyle.primary
        interaction.response.edit_message.assert_awaited_once()
        embed = interaction.response.edit_message.await_args.kwargs["embed"]
        assert embed.image.url == "attachment://7tv-page.png"
        assert interaction.response.edit_message.await_args.kwargs["attachments"]
        assert "**Bravo** by `owner2`" in embed.fields[0].value

    async def test_size_toggle_updates_selected_size(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        ctx.author.id = 42
        session = MagicMock()
        session.close = AsyncMock()
        emotes = [
            SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1"),
        ]
        view = SevenTvEmoteBrowserView(self.cog, ctx, "sus", 2, session, emotes, True)
        interaction = MagicMock()
        interaction.user.id = 42
        interaction.response.edit_message = AsyncMock()

        preview = SimpleNamespace(file=MagicMock(filename="7tv-page.png"), notice=None)
        with patch.object(self.cog, "_build_7tv_browser_preview", new=AsyncMock(return_value=preview)):
            await view.handle_size_selection(interaction, 4)

        assert view.size == 4
        assert view.size_buttons[3].style == discord.ButtonStyle.primary
        assert view.size_buttons[1].style == discord.ButtonStyle.secondary

    async def test_resolve_7tv_media_url_returns_gif_for_animated_emotes(self):
        emote = SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1")
        session = MagicMock()

        with patch.object(self.cog, "_detect_7tv_ext", new=AsyncMock(return_value="gif")):
            url = await self.cog._resolve_7tv_media_url(session, emote, 4, {})

        assert url == "https://cdn.7tv.app/emote/sus/4x.gif"

    async def test_send_selected_uses_current_size_toggle(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        ctx.author.id = 42
        session = MagicMock()
        session.close = AsyncMock()
        emote = SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1")
        view = SevenTvEmoteBrowserView(self.cog, ctx, "sus", 2, session, [emote], True)
        interaction = MagicMock()
        interaction.user.id = 42
        interaction.response.defer = AsyncMock()

        view.size = 4
        with patch.object(self.cog, "_resolve_7tv_media_url", new=AsyncMock(return_value="https://cdn.7tv.app/emote/sus/4x.gif")) as resolve_mock, \
             patch.object(view, "_finish", new=AsyncMock()):
            await view.send_selected.callback(interaction)

        resolve_mock.assert_awaited_once_with(session, emote, 4, view.ext_cache)
        ctx.send.assert_awaited_once_with("https://cdn.7tv.app/emote/sus/4x.gif")

    async def test_7tv_picker_timeout_deletes_command_message(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        ctx.message.delete = AsyncMock()
        session = MagicMock()
        session.close = AsyncMock()
        emotes = [
            SimpleNamespace(id="1", name="Alpha", host_url="//cdn.7tv.app/emote/alpha", owner_username="owner1"),
        ]
        view = SevenTvEmoteBrowserView(self.cog, ctx, "sus", 2, session, emotes, True)
        view.message = MagicMock()
        view.message.delete = AsyncMock()

        await view.on_timeout()

        view.message.delete.assert_awaited_once()
        ctx.message.delete.assert_awaited_once()
        session.close.assert_awaited_once()

    def test_dedupe_7tv_results_removes_exact_duplicates(self):
        emotes = [
            SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1"),
            SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1"),
            SimpleNamespace(id="2", name="sus", host_url="//cdn.7tv.app/emote/sus2", owner_username="owner2"),
        ]

        deduped = self.cog._dedupe_7tv_results(emotes)

        assert len(deduped) == 2
        assert deduped[0].id == "1"
        assert deduped[1].id == "2"

    async def test_emote_command_opens_picker_for_single_result(self):
        ctx = make_ctx()
        session = MagicMock()
        session.close = AsyncMock()
        emote = SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1")
        fake_view = MagicMock()
        fake_view.start = AsyncMock()

        with patch("cogs.emotes.aiohttp.ClientSession", return_value=session), \
             patch.object(self.cog, "_search_7tv_page", new=AsyncMock(return_value=[emote])), \
             patch("cogs.emotes.SevenTvEmoteBrowserView", return_value=fake_view):
            await self.cog.emote.callback(self.cog, ctx, "sus", 2)

        fake_view.start.assert_awaited_once()
        ctx.send.assert_not_awaited()

    async def test_emote_command_opens_picker_for_single_exact_match(self):
        ctx = make_ctx()
        session = MagicMock()
        session.close = AsyncMock()
        emote = SimpleNamespace(id="1", name="sus", host_url="//cdn.7tv.app/emote/sus", owner_username="owner1")
        fake_view = MagicMock()
        fake_view.start = AsyncMock()

        with patch("cogs.emotes.aiohttp.ClientSession", return_value=session), \
             patch.object(self.cog, "_search_7tv_page", new=AsyncMock(return_value=[emote])), \
             patch("cogs.emotes.SevenTvEmoteBrowserView", return_value=fake_view):
            await self.cog.emote.callback(self.cog, ctx, "sus", "2x")

        fake_view.start.assert_awaited_once()
        ctx.send.assert_not_awaited()

    async def test_emote_command_rejects_invalid_x_size(self):
        ctx = make_ctx()

        await self.cog.emote.callback(self.cog, ctx, "sus", "9x")

        ctx.send.assert_awaited_once_with("Invalid size. Please choose a size between 1x and 4x.")

    async def test_allemotes_reports_empty_server_list(self):
        ctx = make_ctx()
        ctx.guild = SimpleNamespace(emojis=[])

        await self.cog.all_emotes.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("No emotes found on the server.")

    async def test_allemotes_starts_menu_for_guild_emojis(self):
        ctx = make_ctx()
        emote = SimpleNamespace(name="sus")
        emote.__str__ = lambda: "<:sus:1>"
        ctx.guild = SimpleNamespace(emojis=[emote])
        menu = MagicMock()
        menu.start = AsyncMock()

        with patch("cogs.emotes.EmotesMenu", return_value=menu):
            await self.cog.all_emotes.callback(self.cog, ctx)

        menu.start.assert_awaited_once_with(ctx)


class TestSpinnyCommands:
    def setup_method(self):
        self.cog = make_emotes_cog()

    async def test_spinny_activate_stores_user_id(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        user = MagicMock()
        user.id = 12345
        user.mention = "<@12345>"

        with patch.object(self.cog, '_save_grinding_state'):
            await self.cog.spinny_activate.callback(self.cog, ctx, user)

        assert '12345' in self.cog.sticker_users
        ctx.send.assert_awaited_once()
        assert "activated" in ctx.send.call_args[0][0]

    async def test_stopspinny_removes_user_by_mention(self):
        ctx = make_ctx()
        ctx.guild = MagicMock()
        self.cog.sticker_users['9999'] = True

        with patch.object(self.cog, '_save_grinding_state'):
            await self.cog.spinny_deactivate.callback(self.cog, ctx, target='<@9999>')

        assert '9999' not in self.cog.sticker_users
        ctx.send.assert_awaited_once()
        assert "deactivated" in ctx.send.call_args[0][0]

    async def test_stopspinny_not_found_sends_error(self):
        ctx = make_ctx()
        ctx.guild = MagicMock()
        ctx.guild.members = []

        with patch.object(self.cog, '_save_grinding_state'):
            await self.cog.spinny_deactivate.callback(self.cog, ctx, target='nobody')

        ctx.send.assert_awaited_once()
        assert "Could not find" in ctx.send.call_args[0][0]

    async def test_silentspinny_denied_for_non_whiptail(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = 'otherperson'

        await self.cog.silent_spinny.callback(self.cog, ctx, 'someone')

        ctx.send.assert_awaited_once()
        assert "permission" in ctx.send.call_args[0][0]


# ── reminder helpers ──────────────────────────────────────────────────────────

class TestReminderHelpers:
    async def test_same_time_reminder_failure_remains_pending_and_retries(self):
        from datetime import datetime, timezone, timedelta

        due = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S')
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO reminders (user_id, channel_id, reminder_time, message) VALUES (?,?,?,?)",
                [('1', '10', due, 'first reminder'), ('1', '10', due, 'second reminder')],
            )
        channel = SimpleNamespace(send=AsyncMock(side_effect=[RuntimeError("delivery failed"), None, None]))
        self.cog.bot.fetch_user = AsyncMock(return_value=SimpleNamespace(mention="<@1>"))
        self.cog.bot.get_channel = MagicMock(return_value=channel)

        await self.cog.check_reminders.coro(self.cog)
        self.cog._delete_expired()
        with self._connect() as conn:
            assert conn.execute("SELECT message, sent FROM reminders").fetchall() == [('first reminder', 0)]

        await self.cog.check_reminders.coro(self.cog)
        with self._connect() as conn:
            assert conn.execute("SELECT message, sent FROM reminders").fetchall() == [('first reminder', 1)]
        assert [call.args[0] for call in channel.send.await_args_list] == [
            "<@1>, first reminder", "<@1>, second reminder", "<@1>, first reminder",
        ]

    def setup_method(self):
        import tempfile, os, sqlite3
        from cogs.reminders import Reminders
        self._tmp = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
        self._tmp.close()
        self._db_path = self._tmp.name
        # Build cog, then redirect _connect to the temp DB for all subsequent calls.
        self.cog = Reminders(MagicMock())
        db_path = self._db_path
        self.cog._connect = lambda: sqlite3.connect(db_path)
        self.cog._create_table()   # re-create table in temp DB

    def teardown_method(self):
        import os
        try:
            os.unlink(self._db_path)
        except OSError:
            pass

    def _connect(self):
        import sqlite3
        return sqlite3.connect(self._db_path)

    def test_table_created_on_init(self):
        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='reminders'")
        assert c.fetchone() is not None
        conn.close()

    def test_delete_expired_removes_sent_past_reminders(self):
        from datetime import datetime, timezone, timedelta
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.execute(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,1)",
            ('1', '1', past, 'old reminder')
        )
        conn.commit(); conn.close()

        self.cog._delete_expired()

        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM reminders")
        assert c.fetchone()[0] == 0
        conn.close()

    def test_delete_expired_keeps_unsent_past_reminders(self):
        from datetime import datetime, timezone, timedelta
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.execute(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
            ('1', '1', past, 'missed reminder')
        )
        conn.commit(); conn.close()

        self.cog._delete_expired()

        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM reminders")
        assert c.fetchone()[0] == 1
        conn.close()

    async def test_check_reminders_continues_after_single_delivery_failure(self):
        from datetime import datetime, timezone, timedelta

        due = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.executemany(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
            [
                ('1', '10', due, 'first reminder'),
                ('2', '10', due, 'second reminder'),
            ]
        )
        conn.commit()
        conn.close()

        self.cog.bot.fetch_user = AsyncMock(side_effect=[
            SimpleNamespace(mention="<@1>"),
            SimpleNamespace(mention="<@2>"),
        ])
        self.cog.bot.get_channel = MagicMock(return_value=None)
        channel = MagicMock()
        channel.name = config.CHANNEL_REMINDERS
        channel.send = AsyncMock(side_effect=[RuntimeError("boom"), None])
        self.cog.bot.get_all_channels = MagicMock(return_value=[channel])

        await self.cog.check_reminders.coro(self.cog)

        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT user_id, sent FROM reminders ORDER BY reminder_id")
        rows = c.fetchall()
        conn.close()

        assert rows == [('1', 0), ('2', 1)]


class TestReminderCommands(TestReminderHelpers):
    async def test_remind_shows_usage(self):
        ctx = make_ctx()

        await self.cog.remind.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("Please follow this format: !remindme in X seconds/minutes/hours/days.")

    async def test_remindme_without_entries_reports_none(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.remindme.callback(self.cog, ctx, args=None)

        ctx.send.assert_awaited_once_with("<@123>, you have no reminders set.")

    async def test_remindme_lists_upcoming_and_past(self):
        from datetime import datetime, timedelta

        now = datetime.utcnow()
        upcoming = (now + timedelta(minutes=10)).strftime('%Y-%m-%d %H:%M:%S')
        past = (now - timedelta(minutes=5)).strftime('%Y-%m-%d %H:%M:%S')
        conn = self._connect()
        c = conn.cursor()
        c.executemany(
            "INSERT INTO reminders (user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,0)",
            [
                ('123', '1', upcoming, 'future reminder'),
                ('123', '1', past, 'past reminder'),
            ]
        )
        conn.commit()
        conn.close()

        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.remindme.callback(self.cog, ctx, args=None)

        assert ctx.send.await_count == 2
        assert "upcoming reminders" in ctx.send.await_args_list[0].args[0]
        assert "future reminder" in ctx.send.await_args_list[0].args[0]
        assert "past reminders" in ctx.send.await_args_list[1].args[0]
        assert "past reminder" in ctx.send.await_args_list[1].args[0]

    async def test_remindme_relative_time_creates_reminder_with_reply_link(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")
        ctx.guild = SimpleNamespace(id=555)
        ctx.channel = SimpleNamespace(id=777)
        ctx.message = SimpleNamespace(id=888, reference=SimpleNamespace(message_id=999))

        await self.cog.remindme.callback(self.cog, ctx, args="in 2 hours, 30 minutes")

        ctx.send.assert_awaited_once()
        sent = ctx.send.await_args.args[0]
        assert "reminder set for" in sent
        conn = self._connect()
        c = conn.cursor()
        c.execute("SELECT message FROM reminders WHERE user_id='123'")
        stored = c.fetchone()[0]
        conn.close()
        assert stored == "Reminder! [Link](https://discord.com/channels/555/777/999)"

    async def test_remindme_invalid_time_unit_reports_error(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")
        ctx.guild = SimpleNamespace(id=555)
        ctx.channel = SimpleNamespace(id=777)
        ctx.message = SimpleNamespace(id=888, reference=None)

        await self.cog.remindme.callback(self.cog, ctx, args="in 3 fortnights")

        ctx.send.assert_awaited_once()
        assert "couldn't understand time unit" in ctx.send.await_args.args[0]

    async def test_deletereminder_deletes_owned_reminder(self):
        conn = self._connect()
        c = conn.cursor()
        c.execute(
            "INSERT INTO reminders (reminder_id, user_id, channel_id, reminder_time, message, sent) VALUES (?,?,?,?,?,0)",
            (7, '123', '1', '2099-01-01 00:00:00', 'owned reminder')
        )
        conn.commit()
        conn.close()

        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.deletereminder.callback(self.cog, ctx, 7)

        ctx.send.assert_awaited_once_with("<@123>, reminder `7` deleted!")

    async def test_deletereminder_reports_missing_reminder(self):
        ctx = make_ctx()
        ctx.author = SimpleNamespace(id=123, mention="<@123>")

        await self.cog.deletereminder.callback(self.cog, ctx, 404)

        ctx.send.assert_awaited_once_with("<@123>, no reminder found with ID `404`.")

    async def test_currenttime_returns_timestamp_string(self):
        ctx = make_ctx()

        await self.cog.currenttime.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        assert ctx.send.await_args.args[0].count(":") == 2


class TestPersonas:
    def test_load_personas_sets_cute_as_default_when_present(self, tmp_path):
        from cogs.personas import Personas

        persona_file = tmp_path / "personas.json"
        conversation_file = tmp_path / "conversations.json"
        persona_file.write_text(
            json.dumps({"cute": "cute but snarky gnome engineer", "mean": "be mean"}),
            encoding="utf-8",
        )
        conversation_file.write_text("{}", encoding="utf-8")

        with patch("cogs.personas.PERSONA_FILE", str(persona_file)), patch("cogs.personas.CONVERSATION_FILE", str(conversation_file)):
            cog = Personas(MagicMock())

        assert cog.current_persona == "cute"
        assert cog.personas["cute"] == "cute but snarky gnome engineer"

    def test_update_conversation_trims_history_to_last_ten_entries(self, tmp_path):
        from cogs.personas import Personas

        persona_file = tmp_path / "personas.json"
        conversation_file = tmp_path / "conversations.json"
        persona_file.write_text("{}", encoding="utf-8")
        conversation_file.write_text("{}", encoding="utf-8")

        with patch("cogs.personas.PERSONA_FILE", str(persona_file)), patch("cogs.personas.CONVERSATION_FILE", str(conversation_file)):
            cog = Personas(MagicMock())

        for index in range(6):
            cog.update_conversation("123", "cute", f"user {index}", f"bot {index}")

        history = cog.conversations["123"]["cute"]
        assert len(history) == 10
        assert history[0]["content"] == "user 1"
        assert history[-1]["content"] == "bot 5"


# ── mojibake scan ─────────────────────────────────────────────────────────────

class TestNoMojibake:
    def test_repo_has_no_mojibake(self):
        import importlib.util, pathlib
        spec = importlib.util.spec_from_file_location(
            "scan_mojibake",
            pathlib.Path(__file__).resolve().parent.parent / "scripts" / "scan_mojibake.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        root = str(pathlib.Path(__file__).resolve().parent.parent)
        hits = mod.scan(root)
        assert hits == [], f"Mojibake found:\n" + "\n".join(
            f"  {p}:{ln} [{lbl}]: {snip}" for p, ln, lbl, snip in hits
        )


class TestRemoteCommonScript:
    @posix_only
    def test_remote_copy_recursive_streams_tar_instead_of_scp(self, tmp_path):
        project_root = tmp_path / "project"
        scripts_dir = project_root / "scripts"
        scripts_dir.mkdir(parents=True)
        shutil.copyfile(
            Path(__file__).resolve().parent.parent / "scripts" / "remote-common.sh",
            scripts_dir / "remote-common.sh",
        )

        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        logs_dir = tmp_path / "logs"
        logs_dir.mkdir()

        def _write_tool(name: str, body: str):
            path = fakebin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)

        _write_tool(
            "scp",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'scp.log'}"
exit 0
""",
        )
        _write_tool(
            "ssh",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'ssh.log'}"
cat >/dev/null
exit 0
""",
        )
        _write_tool(
            "tar",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'tar.log'}"
cat >/dev/null
exit 0
""",
        )
        _write_tool(
            "find",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'find.log'}"
printf './example.py\\0'
exit 0
""",
        )

        source_dir = tmp_path / "cogs"
        source_dir.mkdir()
        (source_dir / "example.py").write_text("print('ok')\n", encoding="utf-8")

        env = os.environ.copy()
        env["PATH"] = f"{fakebin}:{env['PATH']}"
        env["TINKI_EC2_HOST"] = "example-host"
        env["TINKI_EC2_USER"] = "deploy-user"
        env["TINKI_EC2_KEY_PATH"] = "/tmp/test-key.pem"

        script = f"""
set -euo pipefail
source "{scripts_dir / 'remote-common.sh'}"
remote_copy "{source_dir}" "/remote/repo/" true
"""
        subprocess.run(["bash", "-c", script], check=True, env=env, cwd=project_root)

        scp_log = (logs_dir / "scp.log")
        assert not scp_log.exists() or scp_log.read_text(encoding="utf-8").strip() == ""

        find_log = (logs_dir / "find.log").read_text(encoding="utf-8")
        assert find_log.startswith(". ")
        assert "-type f" in find_log
        assert "-type l" in find_log
        assert "__pycache__" in find_log
        assert ".pytest_cache" in find_log
        assert "._*" in find_log
        assert ".DS_Store" in find_log

        tar_log = (logs_dir / "tar.log").read_text(encoding="utf-8")
        assert f"-C {source_dir}" in tar_log
        assert "--format=ustar" in tar_log
        assert "--null -T -" in tar_log
        assert "-cf -" in tar_log

        ssh_log = (logs_dir / "ssh.log").read_text(encoding="utf-8")
        assert "deploy-user@example-host" in ssh_log
        assert "tar -xmf -" in ssh_log
        assert "--overwrite" in ssh_log
        assert "--no-same-permissions" in ssh_log
        assert "-C /remote/repo/cogs" in ssh_log

    def test_remote_copy_file_replaces_destination_before_using_scp(self, tmp_path):
        project_root = tmp_path / "project"
        scripts_dir = project_root / "scripts"
        scripts_dir.mkdir(parents=True)
        shutil.copyfile(
            Path(__file__).resolve().parent.parent / "scripts" / "remote-common.sh",
            scripts_dir / "remote-common.sh",
        )

        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        logs_dir = tmp_path / "logs"
        logs_dir.mkdir()

        for name in ("scp", "ssh"):
            body = f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / f'{name}.log'}"
exit 0
"""
            path = fakebin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)

        source_file = tmp_path / "README.md"
        source_file.write_text("hello\n", encoding="utf-8")

        env = os.environ.copy()
        env["PATH"] = f"{fakebin}:{env['PATH']}"
        env["TINKI_EC2_HOST"] = "example-host"
        env["TINKI_EC2_USER"] = "deploy-user"
        env["TINKI_EC2_KEY_PATH"] = "/tmp/test-key.pem"

        script = f"""
set -euo pipefail
source "{scripts_dir / 'remote-common.sh'}"
remote_copy "{source_file}" "/remote/repo/"
"""
        subprocess.run(["bash", "-c", script], check=True, env=env, cwd=project_root)

        scp_log = (logs_dir / "scp.log").read_text(encoding="utf-8")
        assert str(source_file) in scp_log
        assert "deploy-user@example-host:/remote/repo/" in scp_log

        ssh_log = (logs_dir / "ssh.log").read_text(encoding="utf-8")
        assert "deploy-user@example-host" in ssh_log
        assert "rm -f /remote/repo/README.md" in ssh_log


class TestDeployScripts:
    def test_shell_deploy_uploads_deploy_helpers(self):
        script = (Path(__file__).resolve().parent.parent / "deploy-ec2.sh").read_text(encoding="utf-8")

        assert '"deploy-ec2.sh"' in script
        assert '"deploy-ec2.ps1"' in script

    def test_shell_deploy_normalizes_repo_permissions_for_service_user(self):
        script = (Path(__file__).resolve().parent.parent / "deploy-ec2.sh").read_text(encoding="utf-8")

        assert "chmod g+rws" in script
        assert "chmod g+rw" in script
        assert ".deploy-commit" in script

    def test_powershell_deploy_uploads_deploy_helpers(self):
        script = (Path(__file__).resolve().parent.parent / "deploy-ec2.ps1").read_text(encoding="utf-8")

        assert '"deploy-ec2.sh"' in script
        assert '"deploy-ec2.ps1"' in script

    def test_powershell_deploy_normalizes_repo_permissions_for_service_user(self):
        script = (Path(__file__).resolve().parent.parent / "deploy-ec2.ps1").read_text(encoding="utf-8")

        assert "chmod g+rws" in script
        assert "chmod g+rw" in script
        assert ".deploy-commit" in script

    @pytest.mark.parametrize("name", ["deploy-ec2.sh", "deploy-ec2.ps1"])
    def test_deploy_data_snapshot_reads_service_only_files_and_stays_private(self, name):
        # data/ holds 0600 files owned by the service user (e.g. ai_spend.sqlite3);
        # a plain tar as the deploy user aborts the whole deploy.
        script = (Path(__file__).resolve().parent.parent / name).read_text(encoding="utf-8")

        assert "sudo tar -czf" in script
        assert "  tar -czf" not in script.replace("sudo tar -czf", "")
        assert "sudo chmod 600" in script
        assert "data_backup_*.tar.gz 2>/dev/null | tail -n +4 | xargs -r sudo rm --" in script


class TestWarningConfig:
    def test_requirements_include_fuzzywuzzy_speedup(self):
        requirements = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text(encoding="utf-8")

        assert "python-Levenshtein" in requirements

    def test_pytest_ini_filters_known_third_party_warning_noise(self):
        pytest_ini = (Path(__file__).resolve().parent.parent / "pytest.ini").read_text(encoding="utf-8")

        assert "filterwarnings" in pytest_ini
        assert "matplotlib\\._fontconfig_pattern" in pytest_ini
        assert "Using slow pure-python SequenceMatcher" in pytest_ini
        assert "audioop" in pytest_ini

    def test_runtime_filter_suppresses_fuzzywuzzy_speedup_warning(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            suppress_fuzzywuzzy_sequence_matcher_warning()
            exec(
                'warnings.warn("Using slow pure-python SequenceMatcher. Install python-Levenshtein to remove this warning", UserWarning)',
                {"__name__": "fuzzywuzzy.fuzz", "warnings": warnings},
            )

        assert not any(
            item.category is UserWarning and "Using slow pure-python SequenceMatcher" in str(item.message)
            for item in caught
        )

    def test_runtime_filter_keeps_other_user_warnings_visible(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            suppress_fuzzywuzzy_sequence_matcher_warning()
            exec(
                'warnings.warn("different warning", UserWarning)',
                {"__name__": "fuzzywuzzy.fuzz", "warnings": warnings},
            )

        assert len(caught) == 1
        assert str(caught[0].message) == "different warning"


class TestRuntimeBootstrap:
    @posix_only
    def test_venv_root_from_executable_preserves_virtualenv_path(self, tmp_path):
        venv_python = tmp_path / "myenv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True)
        os.symlink("/usr/bin/python3", venv_python)

        assert venv_root_from_executable(str(venv_python)) == tmp_path / "myenv"

    def test_read_requirement_spec_returns_pinned_package(self, tmp_path):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text("fuzzywuzzy==0.18.0\npython-Levenshtein==0.26.1\n", encoding="utf-8")

        assert read_requirement_spec(requirements) == "python-Levenshtein==0.26.1"

    @posix_only
    def test_normalize_group_write_permissions_updates_tree(self, tmp_path):
        venv_root = tmp_path / "myenv"
        bin_dir = venv_root / "bin"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        package_file = site_packages / "pkg.py"
        script_file = bin_dir / "tool"

        site_packages.mkdir(parents=True)
        bin_dir.mkdir(parents=True)
        package_file.write_text("value = 1\n", encoding="utf-8")
        script_file.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

        os.chmod(venv_root, 0o755)
        os.chmod(bin_dir, 0o755)
        os.chmod(site_packages, 0o755)
        os.chmod(package_file, 0o644)
        os.chmod(script_file, 0o755)

        changed = normalize_group_write_permissions(venv_root)

        assert changed >= 4
        assert stat.S_IWGRP & venv_root.stat().st_mode
        assert stat.S_ISGID & venv_root.stat().st_mode
        assert stat.S_IWGRP & site_packages.stat().st_mode
        assert stat.S_IWGRP & package_file.stat().st_mode
        assert stat.S_IXGRP & script_file.stat().st_mode

    @posix_only
    def test_ensure_group_writable_venv_skips_when_already_writable(self, tmp_path):
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True)
        os.chmod(venv_root, 0o2775)
        os.chmod(venv_root / "lib", 0o2775)
        os.chmod(venv_root / "lib" / "python3.11", 0o2775)
        os.chmod(site_packages, 0o2775)

        assert ensure_group_writable_venv(venv_root, site_packages) == 0

    @posix_only
    def test_prepare_fuzzywuzzy_runtime_normalizes_repo_permissions(self, tmp_path, monkeypatch):
        repo_root = tmp_path / "repo"
        utils_dir = repo_root / "utils"
        requirements = repo_root / "requirements.txt"
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        utils_dir.mkdir(parents=True)
        site_packages.mkdir(parents=True)
        requirements.write_text("python-Levenshtein==0.26.1\n", encoding="utf-8")
        os.chmod(repo_root, 0o755)
        os.chmod(utils_dir, 0o755)
        os.chmod(venv_root, 0o2775)
        os.chmod(venv_root / "lib", 0o2775)
        os.chmod(venv_root / "lib" / "python3.11", 0o2775)
        os.chmod(site_packages, 0o2775)

        monkeypatch.setattr("utils.runtime_bootstrap._BOOTSTRAP_COMPLETED", False)
        monkeypatch.setattr("utils.runtime_bootstrap.optional_speedup_installed", lambda: True)

        prepare_fuzzywuzzy_runtime(
            requirements_path=requirements,
            repo_root=repo_root,
            venv_root=venv_root,
            site_packages_dir=site_packages,
        )

        assert stat.S_IWGRP & repo_root.stat().st_mode
        assert stat.S_ISGID & repo_root.stat().st_mode
        assert stat.S_IWGRP & utils_dir.stat().st_mode
        assert stat.S_ISGID & utils_dir.stat().st_mode

    def test_prepare_fuzzywuzzy_runtime_installs_missing_speedup(self, tmp_path, monkeypatch):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text("python-Levenshtein==0.26.1\n", encoding="utf-8")
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True)
        os.chmod(venv_root, 0o755)
        os.chmod(venv_root / "lib", 0o755)
        os.chmod(venv_root / "lib" / "python3.11", 0o755)
        os.chmod(site_packages, 0o755)

        install_calls = []

        monkeypatch.setattr("utils.runtime_bootstrap._BOOTSTRAP_COMPLETED", False)
        monkeypatch.setattr("utils.runtime_bootstrap.optional_speedup_installed", lambda: False)

        def fake_install(package_spec, *, repo_root, timeout):
            install_calls.append((package_spec, repo_root, timeout))
            return True, "installed"

        monkeypatch.setattr("utils.runtime_bootstrap.install_optional_speedup", fake_install)

        prepare_fuzzywuzzy_runtime(
            requirements_path=requirements,
            venv_root=venv_root,
            site_packages_dir=site_packages,
            timeout=5,
        )

        assert install_calls
        assert install_calls[0][0] == "python-Levenshtein==0.26.1"
        assert stat.S_IWGRP & site_packages.stat().st_mode

    def test_prepare_fuzzywuzzy_runtime_skips_install_when_speedup_exists(self, tmp_path, monkeypatch):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text("python-Levenshtein==0.26.1\n", encoding="utf-8")
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True)
        os.chmod(venv_root, 0o2775)
        os.chmod(venv_root / "lib", 0o2775)
        os.chmod(venv_root / "lib" / "python3.11", 0o2775)
        os.chmod(site_packages, 0o2775)

        monkeypatch.setattr("utils.runtime_bootstrap._BOOTSTRAP_COMPLETED", False)
        monkeypatch.setattr("utils.runtime_bootstrap.optional_speedup_installed", lambda: True)
        install_mock = MagicMock()
        monkeypatch.setattr("utils.runtime_bootstrap.install_optional_speedup", install_mock)

        prepare_fuzzywuzzy_runtime(
            requirements_path=requirements,
            venv_root=venv_root,
            site_packages_dir=site_packages,
        )

        install_mock.assert_not_called()
