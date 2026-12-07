import sys
import os
from types import SimpleNamespace
import discord
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from tinki_test_support import (
    make_ctx,
    make_utility_cog,
)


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
        assert "Messages that say `Tinki` or `Tinki-bot`" not in sent_text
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

    async def test_cat_command_sends_embed_image(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_fetch_url", new=AsyncMock(return_value=[{"url": "https://cat.example/meow.jpg"}])):
            await self.cog.cat.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        embed = ctx.send.await_args.kwargs["embed"]
        assert embed.image.url == "https://cat.example/meow.jpg"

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

    async def test_pin_reaction_ignores_dm_messages(self):
        payload = SimpleNamespace(user_id=123, emoji="📌", channel_id=5, message_id=9, member=None)
        dm_channel = MagicMock()
        dm_message = SimpleNamespace(guild=None, add_reaction=AsyncMock())
        dm_channel.fetch_message = AsyncMock(return_value=dm_message)
        self.cog.bot.user = SimpleNamespace(id=999)
        self.cog.bot.get_channel = MagicMock(return_value=dm_channel)

        await self.cog.on_raw_reaction_add(payload)

        dm_message.add_reaction.assert_not_awaited()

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
