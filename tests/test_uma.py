import sys
import os
from types import SimpleNamespace
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from tinki_test_support import (
    make_ctx,
    make_message,
    make_reaction,
    make_uma_cog,
)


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

    async def test_race_recovers_when_openai_raises(self):
        ctx = make_ctx()
        alice = SimpleNamespace(display_name="Alice")
        bob = SimpleNamespace(display_name="Bob")
        fake_client = MagicMock()
        fake_client.chat.completions.create = MagicMock(side_effect=RuntimeError("rate limited"))

        with patch("cogs.uma.get_openai_client", return_value=fake_client), \
             patch.object(self.cog, "_gif", new=AsyncMock(return_value=None)):
            await self.cog.uma_race.callback(self.cog, ctx, alice, bob)

        ctx.send.assert_awaited_once_with(
            "RACE START\nThe race commentary box caught fire. No winner."
        )

    async def test_pity_command_displays_bar_and_remaining_pulls(self):
        ctx = make_ctx()
        member = SimpleNamespace(id=42, display_name="Teio")

        with patch.object(self.cog, "load_pity", return_value={"42": 50}):
            await self.cog.uma_pity.callback(self.cog, ctx, member)

        ctx.send.assert_awaited_once_with(
            "**Teio's pity:** 50/200 (150 pulls until guaranteed SSR)\n"
            "`#####...............`"
        )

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
