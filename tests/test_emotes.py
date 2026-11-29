import io
import sys
import os
from types import SimpleNamespace
import pytest
import discord
from unittest.mock import AsyncMock, MagicMock, patch
from PIL import Image
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from tinki_test_support import (
    FakeAiohttpResponse,
    make_ctx,
    make_emotes_cog,
    make_message,
)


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
