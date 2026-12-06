"""Shared factories and fakes for the tinki-bot test suite (cogs without a live Discord connection)."""
import sys
import os
import importlib.util
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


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
            elif command_name == "vaultemotes":
                await cog.vault_emotes.callback(cog, ctx)
            elif command_name == "syncemotes":
                await cog.sync_emotes.callback(cog, ctx)
            elif command_name == "saveemote":
                ctx.message = SimpleNamespace(reference=None, attachments=[], stickers=[])
                await cog.save_emote.callback(cog, ctx, raw_args="")
            elif command_name == "deleteemote":
                await cog.delete_emote.callback(cog, ctx, "missing_emote")
            elif command_name == "topgifs":
                await cog.top_gifs.callback(cog, ctx, 5)
            elif command_name == "fgif":
                await cog.frequent_gif.callback(cog, ctx, query="")
            elif command_name == "savegif":
                ctx.message = SimpleNamespace(content="", reference=None, attachments=[])
                await cog.save_gif.callback(cog, ctx, raw_args="")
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
        "vaultemotes": lambda: smoke_emotes("vaultemotes"),
        "syncemotes": lambda: smoke_emotes("syncemotes"),
        "saveemote": lambda: smoke_emotes("saveemote"),
        "deleteemote": lambda: smoke_emotes("deleteemote"),
        "topgifs": lambda: smoke_emotes("topgifs"),
        "fgif": lambda: smoke_emotes("fgif"),
        "savegif": lambda: smoke_emotes("savegif"),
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
