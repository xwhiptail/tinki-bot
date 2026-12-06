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


class TestEmoteVaultAndPostNitroFallbacks:
    def setup_method(self):
        self.cog = make_emotes_cog()

    @staticmethod
    def _sample_png_bytes(size=(128, 128), color=(255, 100, 180, 255)):
        image = Image.new("RGBA", size, color)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    @staticmethod
    def _sample_gif_bytes():
        frames = [
            Image.new("RGBA", (64, 64), (255, 0, 0, 255)),
            Image.new("RGBA", (64, 64), (0, 255, 0, 255)),
        ]
        buf = io.BytesIO()
        frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=[60, 60], loop=0)
        return buf.getvalue()

    async def test_dollar_and_colon_calls_send_vaulted_emote_and_tile_repeats(self):
        await self.cog.vault.save_emote("retiredpog", raw_bytes=self._sample_png_bytes(), source="manual")

        msg_single = make_message("$retiredpog")
        msg_single.guild = SimpleNamespace(emojis=[], stickers=[])
        await self.cog.on_message(msg_single)

        msg_single.channel.send.assert_awaited_once()
        single_file = msg_single.channel.send.await_args.kwargs["file"]
        assert single_file.filename == "retiredpog.png"

        # Standalone `:retiredpog: 3` without Nitro tiles 3 copies side-by-side
        msg_colon = make_message(":retiredpog: 3")
        msg_colon.guild = SimpleNamespace(emojis=[], stickers=[])
        await self.cog.on_message(msg_colon)

        msg_colon.channel.send.assert_awaited_once()
        tiled_file = msg_colon.channel.send.await_args.kwargs["file"]
        assert tiled_file.filename == "retiredpog_x3.png"
        tiled_file.fp.seek(0)
        tiled_img = Image.open(tiled_file.fp)
        assert tiled_img.width > 96 * 3

    async def test_boost_locked_guild_emoji_uses_vault_instead_of_broken_discord_tag(self):
        locked = SimpleNamespace(
            id=123456789012345678,
            name="boostpog",
            available=False,
            animated=True,
            url="https://cdn.discordapp.com/emojis/123456789012345678.gif",
        )
        locked.__str__ = lambda: "<a:boostpog:123456789012345678>"
        message = make_message("$boostpog")
        message.guild = SimpleNamespace(emojis=[locked], stickers=[])

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_gif_bytes())):
            await self.cog.on_message(message)

        message.channel.send.assert_awaited_once()
        sent_file = message.channel.send.await_args.kwargs["file"]
        assert sent_file.filename == "boostpog.gif"
        assert self.cog.vault.has_cached_file("boostpog")

    async def test_dollar_emote_falls_back_to_7tv_exact_match_when_not_on_server_or_vault(self):
        message = make_message("$catJAM")
        message.guild = SimpleNamespace(emojis=[], stickers=[])
        emote = SimpleNamespace(id="1", name="catJAM", host_url="//cdn.7tv.app/emote/catjam", owner_username="u")

        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=None)

        with patch("cogs.emotes.aiohttp.ClientSession", return_value=session), \
             patch.object(self.cog, "_search_7tv_page", new=AsyncMock(return_value=[emote])), \
             patch.object(self.cog, "_resolve_7tv_media_url", new=AsyncMock(return_value="https://cdn.7tv.app/emote/catjam/2x.gif")):
            await self.cog.on_message(message)

        message.channel.send.assert_awaited_once_with("https://cdn.7tv.app/emote/catjam/2x.gif", silent=True)

    async def test_saveemote_bulk_archives_nitro_custom_emojis(self):
        ctx = make_ctx()
        ctx.message = SimpleNamespace(reference=None, attachments=[], stickers=[])

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_png_bytes())):
            await self.cog.save_emote.callback(
                self.cog,
                ctx,
                raw_args="<:first_nitro:111111111111111111> <a:second_nitro:222222222222222222>",
            )

        ctx.send.assert_awaited_once()
        reply = ctx.send.await_args.args[0]
        assert "Saved 2 emote(s) to the Emote Vault" in reply
        assert self.cog.vault.has_cached_file("first_nitro")
        assert self.cog.vault.has_cached_file("second_nitro")

    async def test_saveemote_saves_custom_alias_from_url(self):
        ctx = make_ctx()
        ctx.message = SimpleNamespace(reference=None, attachments=[], stickers=[])

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_png_bytes())):
            await self.cog.save_emote.callback(
                self.cog,
                ctx,
                raw_args="myalias https://example.com/emote.png",
            )

        ctx.send.assert_awaited_once()
        assert "`:myalias:`" in ctx.send.await_args.args[0]
        assert self.cog.vault.has_cached_file("myalias")

    async def test_syncemotes_archives_active_and_boost_locked_guild_emojis(self):
        e1 = SimpleNamespace(id=111111111111111111, name="active_one", available=True, animated=False, url="")
        e2 = SimpleNamespace(id=222222222222222222, name="locked_two", available=False, animated=True, url="")
        self.cog.bot.guilds = [SimpleNamespace(emojis=[e1, e2])]
        ctx = make_ctx()

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_png_bytes())):
            await self.cog.sync_emotes.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        sent = ctx.send.await_args.args[0]
        assert "`2` newly archived" in sent
        assert "`1` boost-locked" in sent
        assert len(self.cog.vault) == 2

    async def test_vaultemotes_reports_empty_and_lists_entries(self):
        ctx = make_ctx()
        await self.cog.vault_emotes.callback(self.cog, ctx)
        assert "Emote Vault is empty" in ctx.send.await_args.args[0]

        await self.cog.vault.save_emote("saved_one", raw_bytes=self._sample_png_bytes(), source="manual")
        menu = MagicMock()
        menu.start = AsyncMock()
        with patch("cogs.emotes.EmotesMenu", return_value=menu):
            await self.cog.vault_emotes.callback(self.cog, ctx)
        menu.start.assert_awaited_once_with(ctx)

    async def test_allemotes_includes_locked_and_vault_emotes(self):
        locked = SimpleNamespace(name="locked_slot", available=False)
        await self.cog.vault.save_emote("vault_only", raw_bytes=self._sample_png_bytes(), source="manual")
        ctx = make_ctx()
        ctx.guild = SimpleNamespace(emojis=[locked])
        captured = {}

        def fake_source(items, per_page):
            captured["items"] = items
            return MagicMock()

        menu = MagicMock(start=AsyncMock())
        with patch("cogs.emotes.EmoteListSource", side_effect=fake_source), \
             patch("cogs.emotes.EmotesMenu", return_value=menu):
            await self.cog.all_emotes.callback(self.cog, ctx)

        joined = "\n".join(captured["items"])
        assert "locked_slot" in joined and "boost-locked" in joined
        assert "vault_only" in joined and "vault/static" in joined

    async def test_deleteemote_checks_permissions_and_removes_entry(self):
        await self.cog.vault.save_emote("bye_emote", raw_bytes=self._sample_png_bytes(), source="manual")

        denied_ctx = make_ctx()
        denied_ctx.author = SimpleNamespace(id=999999, name="stranger", guild_permissions=SimpleNamespace(manage_emojis_and_stickers=False, administrator=False))
        await self.cog.delete_emote.callback(self.cog, denied_ctx, "bye_emote")
        assert "permission" in denied_ctx.send.await_args.args[0]
        assert self.cog.vault.has_cached_file("bye_emote")

        admin_ctx = make_ctx()
        admin_ctx.author = SimpleNamespace(id=0, name="whiptail", guild_permissions=None)
        with patch("cogs.emotes.USER_WHIPTAIL_ID", None):
            await self.cog.delete_emote.callback(self.cog, admin_ctx, "bye_emote")
        assert "Removed `:bye_emote:`" in admin_ctx.send.await_args.args[0]
        assert not self.cog.vault.has_cached_file("bye_emote")

    async def test_7tv_picker_save_button_stores_emote_in_vault(self):
        from cogs.emotes import SevenTvEmoteBrowserView

        ctx = make_ctx()
        ctx.author.id = 42
        session = MagicMock()
        session.close = AsyncMock()
        emote = SimpleNamespace(id="1", name="PepeJam", host_url="//cdn.7tv.app/emote/pepejam", owner_username="u")
        view = SevenTvEmoteBrowserView(self.cog, ctx, "pepejam", 2, session, [emote], True)
        interaction = MagicMock()
        interaction.user.id = 42
        interaction.response.send_message = AsyncMock()

        with patch.object(self.cog, "_resolve_7tv_media_url", new=AsyncMock(return_value="https://cdn.7tv.app/emote/pepejam/2x.gif")), \
             patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_gif_bytes())):
            await view.save_selected.callback(interaction)

        interaction.response.send_message.assert_awaited_once()
        assert "Saved `:PepeJam:`" in interaction.response.send_message.await_args.args[0]
        assert self.cog.vault.has_cached_file("pepejam")

    async def test_syncemotes_survives_corrupt_emoji_payload_and_keeps_syncing(self):
        bad = SimpleNamespace(id=111111111111111111, name="corrupt_one", available=True, animated=False, url="")
        good = SimpleNamespace(id=222222222222222222, name="good_two", available=True, animated=False, url="")
        self.cog.bot.guilds = [SimpleNamespace(emojis=[bad, good])]

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(side_effect=[b"not-an-image", self._sample_png_bytes()])):
            added, _, total = await self.cog.sync_guild_emotes_to_vault()

        assert added == 2
        assert total == 2
        assert self.cog.vault.has_cached_file("good_two")
        assert self.cog.vault.get("corrupt_one")["url"] != ""

    async def test_download_emote_bytes_reads_multi_chunk_stream_until_eof(self):
        from utils.emote_vault import download_emote_bytes

        chunks = [b"chunk-one-", b"chunk-two-", b"chunk-three", b""]
        resp = MagicMock()
        resp.status = 200
        resp.content.read = AsyncMock(side_effect=chunks)
        resp.__aenter__ = AsyncMock(return_value=resp)
        resp.__aexit__ = AsyncMock(return_value=None)
        session = MagicMock()
        session.get = MagicMock(return_value=resp)

        result = await download_emote_bytes("https://cdn.discordapp.com/emojis/1.gif", session=session)

        assert result == b"chunk-one-chunk-two-chunk-three"
        assert resp.content.read.await_count == 4

    async def test_reaction_with_custom_nitro_emoji_auto_caches_in_vault(self):
        self.cog.bot.user = SimpleNamespace(id=999)
        payload = SimpleNamespace(
            user_id=42,
            member=SimpleNamespace(bot=False),
            emoji=SimpleNamespace(id=777777777777777777, name="reactpog", animated=True),
        )

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_gif_bytes())):
            await self.cog.on_raw_reaction_add(payload)
            await self.cog.on_raw_reaction_add(payload)

        entry = self.cog.vault.get("reactpog")
        assert entry is not None
        assert entry["source"] == "reaction"
        assert entry["uses"] == 2
        assert self.cog.vault.has_cached_file("reactpog")

    async def test_frequent_gifs_auto_promote_on_second_use_and_work_via_topgifs_fgif_and_dollar_alias(self):
        from utils.gif_cache import extract_gifs_from_message

        # Two posts of the same Discord CDN GIF with DIFFERENT ?ex= signatures merge into one frequent GIF!
        msg1 = make_message("https://cdn.discordapp.com/attachments/10/20/cat-vibing.gif?ex=111")
        msg2 = make_message("https://cdn.discordapp.com/attachments/10/20/cat-vibing.gif?ex=222")

        with patch("utils.gif_cache._download_gif_file", new=AsyncMock(return_value=self._sample_gif_bytes())):
            await self.cog._harvest_gifs(extract_gifs_from_message(msg1))
            assert self.cog.gif_cache.top_frequent() == []

            await self.cog._harvest_gifs(extract_gifs_from_message(msg2))

        top = self.cog.gif_cache.top_frequent()
        assert len(top) == 1
        assert top[0]["uses"] == 2
        assert top[0]["alias"] == "cat_vibing"
        assert self.cog.gif_cache.cached_path(top[0]) is not None

        # !topgifs shows visual embeds with the cached GIF attached
        ctx_top = make_ctx()
        await self.cog.top_gifs.callback(self.cog, ctx_top, 5)
        ctx_top.send.assert_awaited_once()
        top_kwargs = ctx_top.send.await_args.kwargs
        assert len(top_kwargs["embeds"]) == 1
        assert "$cat_vibing" in top_kwargs["embeds"][0].title
        assert "2x" in top_kwargs["embeds"][0].title
        assert top_kwargs["embeds"][0].image.url == "attachment://1_cat_vibing.gif"
        assert top_kwargs["files"][0].filename == "1_cat_vibing.gif"

        # !fgif works by rank and keywords
        ctx_fgif = make_ctx()
        ctx_fgif.channel = SimpleNamespace(send=AsyncMock())
        await self.cog.frequent_gif.callback(self.cog, ctx_fgif, query="cat vibing")
        ctx_fgif.channel.send.assert_awaited_once()
        assert ctx_fgif.channel.send.await_args.kwargs["file"].filename == "cat_vibing.gif"

        # $cat_vibing posts the cached file directly
        dollar_msg = make_message("$cat_vibing")
        dollar_msg.guild = SimpleNamespace(emojis=[], stickers=[])
        await self.cog.on_message(dollar_msg)
        dollar_msg.channel.send.assert_awaited_once()
        assert dollar_msg.channel.send.await_args.kwargs["file"].filename == "cat_vibing.gif"

    async def test_savegif_pins_replied_gif_for_immediate_dollar_lookup(self):
        replied_msg = SimpleNamespace(
            content="https://tenor.com/view/absolute-cinema-scorsese-gif-12345678",
            attachments=[],
        )
        ctx = make_ctx()
        ctx.message = SimpleNamespace(
            content="!savegif cinema",
            attachments=[],
            reference=SimpleNamespace(message_id=50, resolved=replied_msg),
        )

        await self.cog.save_gif.callback(self.cog, ctx, raw_args="cinema")

        ctx.send.assert_awaited_once()
        assert "Pinned frequent GIF `$cinema`" in ctx.send.await_args.args[0]

        dollar_msg = make_message("$cinema")
        dollar_msg.guild = SimpleNamespace(emojis=[], stickers=[])
        await self.cog.on_message(dollar_msg)
        dollar_msg.channel.send.assert_awaited_once_with(
            "https://tenor.com/view/absolute-cinema-scorsese-gif-12345678",
            silent=True,
        )

    async def test_backfill_server_media_harvests_historical_emotes_reactions_and_frequent_gifs(self):
        from tinki_test_support import _async_iter

        hist_messages = [
            SimpleNamespace(
                author=SimpleNamespace(bot=False),
                content="wipe lol <:ext_sadge:333333333333333333> https://tenor.com/view/raid-wipe-dance-gif-98765",
                attachments=[],
                reactions=[
                    SimpleNamespace(
                        emoji=SimpleNamespace(id=444444444444444444, name="ext_kek", animated=False),
                        count=4,
                    )
                ],
            ),
            SimpleNamespace(
                author=SimpleNamespace(bot=False),
                content="again https://tenor.com/view/raid-wipe-dance-gif-98765",
                attachments=[],
                reactions=[],
            ),
        ]
        general = MagicMock()
        general.name = "general"
        general.permissions_for = MagicMock(return_value=SimpleNamespace(view_channel=True, read_message_history=True))
        general.history = MagicMock(return_value=_async_iter(hist_messages))

        muse = MagicMock()
        muse.name = "muse"
        muse.history = MagicMock()

        guild = SimpleNamespace(me=SimpleNamespace(), text_channels=[general, muse])
        self.cog.bot.guilds = [guild]

        with patch("utils.emote_vault.download_emote_bytes", new=AsyncMock(return_value=self._sample_png_bytes())), \
             patch("cogs.emotes.asyncio.sleep", new=AsyncMock()):
            stats = await self.cog.backfill_server_media(per_channel_limit=50)

        muse.history.assert_not_called()
        assert stats["channels_scanned"] == 1
        assert stats["emotes_newly_cached"] == 2
        assert stats["frequent_gifs"] == 1
        assert self.cog.vault.get("ext_sadge")["uses"] == 1
        assert self.cog.vault.get("ext_kek")["uses"] == 4
        assert self.cog.gif_cache.find("raid wipe") is not None

    async def test_topgifs_resolves_tenor_share_page_to_direct_embed_image(self):
        from utils.gif_cache import extract_gifs_from_message

        msg = make_message("https://tenor.com/view/samus-terminalmontage-the-baby-gif-18285292")
        candidate = extract_gifs_from_message(msg)[0]
        await self.cog.gif_cache.record_gif_candidate(candidate, count=2)

        ctx_top = make_ctx()
        direct_gif = "https://media.tenor.com/abc123/samus-the-baby.gif"
        with patch("cogs.emotes.resolve_direct_gif_url", new=AsyncMock(return_value=direct_gif)) as resolver:
            await self.cog.top_gifs.callback(self.cog, ctx_top, 5)

        resolver.assert_awaited_once()
        embeds = ctx_top.send.await_args.kwargs["embeds"]
        assert len(embeds) == 1
        assert embeds[0].image.url == direct_gif
        assert self.cog.gif_cache.top_frequent(1)[0]["download_url"] == direct_gif
