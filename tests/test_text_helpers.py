import sys
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from utils.url_rewriter import rewrite_social_urls
from utils.calculator import maybe_calculate_reply
from utils.bot_insight import maybe_bot_insight_reply
from utils.letter_counter import maybe_count_letter_reply
import config
from tinki_test_support import (
    _wire_cog,
    make_message,
)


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

    def test_mobile_and_short_domains_rewritten(self):
        assert rewrite_social_urls("https://mobile.x.com/user/status/1") == "https://fixvx.com/user/status/1"
        assert rewrite_social_urls("https://mobile.twitter.com/user/status/1") == "https://vxtwitter.com/user/status/1"
        assert rewrite_social_urls("https://m.instagram.com/reel/ABC/") == "https://vxinstagram.com/reel/ABC/"
        assert rewrite_social_urls("https://instagr.am/p/ABC/") == "https://vxinstagram.com/p/ABC/"
        assert rewrite_social_urls("https://vm.tiktok.com/ZMrAbc123/") == "https://vm.tnktok.com/ZMrAbc123/"
        assert rewrite_social_urls("https://vt.tiktok.com/ZSYAbc123/") == "https://vt.tnktok.com/ZSYAbc123/"
        assert rewrite_social_urls("https://old.reddit.com/r/ffxiv/comments/1/x/") == "https://rxddit.com/r/ffxiv/comments/1/x/"
        assert rewrite_social_urls("https://www.reddit.com/r/ffxiv/s/AbCdEf") == "https://rxddit.com/r/ffxiv/s/AbCdEf"
        assert rewrite_social_urls("https://redd.it/abc123") == "https://rxddit.com/comments/abc123"
        assert rewrite_social_urls("https://www.threads.net/@user/post/C123") == "https://vxthreads.net/@user/post/C123"
        assert rewrite_social_urls("https://threads.com/@user/post/C123") == "https://vxthreads.net/@user/post/C123"
        assert rewrite_social_urls("https://www.pixiv.net/en/artworks/99999") == "https://www.phixiv.net/en/artworks/99999"

    def test_domain_boundaries_and_homepages_untouched(self):
        assert rewrite_social_urls("https://x.company/blog") == "https://x.company/blog"
        assert rewrite_social_urls("https://x.com") == "https://x.com"
        assert rewrite_social_urls("https://instagram.com/") == "https://instagram.com/"

    def test_suppressed_links_and_code_blocks_untouched_while_spoilers_rewrite(self):
        assert rewrite_social_urls("<https://x.com/user/status/1>") == "<https://x.com/user/status/1>"
        assert rewrite_social_urls("`https://x.com/user/status/1`") == "`https://x.com/user/status/1`"
        assert rewrite_social_urls("```\nhttps://x.com/user/status/1\n```") == "```\nhttps://x.com/user/status/1\n```"
        assert rewrite_social_urls("spoiler ||https://x.com/user/status/1||!") == "spoiler ||https://fixvx.com/user/status/1||!"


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

    async def test_twitch_clip_preserves_original_message_when_no_embed_succeeds(self):
        message = make_message("https://clips.twitch.tv/somechannel/clip/NoEmbed")
        sent_attempts = [MagicMock(id=i) for i in range(6)]
        fetched_attempts = [SimpleNamespace(id=i, embeds=[], delete=AsyncMock()) for i in range(6)]
        message.channel.send = AsyncMock(side_effect=sent_attempts)
        message.channel.fetch_message = AsyncMock(side_effect=fetched_attempts)

        with patch("cogs.url_filter.asyncio.sleep", new=AsyncMock()):
            await self.cog.on_message(message)

        assert all(item.delete.await_count == 1 for item in fetched_attempts)
        message.delete.assert_not_awaited()

    async def test_social_url_rewrite_tolerates_forbidden_delete(self):
        import discord
        message = make_message("look https://twitter.com/foo/status/123")
        message.delete = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "no perms"))

        await self.cog.on_message(message)

        message.channel.send.assert_awaited_once()
        message.delete.assert_awaited_once()

    async def test_bare_clips_twitch_tv_preserves_surrounding_text_and_spoilers(self):
        message = make_message("watch ||https://clips.twitch.tv/BigWipeSlug|| lol")
        sent = MagicMock(id=10)
        fetched = SimpleNamespace(id=10, embeds=[SimpleNamespace(type="video")], delete=AsyncMock())
        message.channel.send = AsyncMock(return_value=sent)
        message.channel.fetch_message = AsyncMock(return_value=fetched)

        with patch("cogs.url_filter.asyncio.sleep", new=AsyncMock()):
            await self.cog.on_message(message)

        message.channel.send.assert_awaited_once()
        reposted = message.channel.send.await_args.args[0]
        assert reposted == "<@123> originally posted: watch ||https://clips.twitch.tv/BigWipeSlug#|| lol"
        assert message.channel.send.await_args.kwargs["silent"] is True
        message.delete.assert_awaited_once()

    async def test_url_filter_preserves_reply_reference_and_keeps_message_with_attachments(self):
        message = make_message("here https://x.com/user/status/42")
        message.reference = SimpleNamespace(message_id=999)
        message.attachments = [SimpleNamespace(url="https://cdn.discord/img.png")]

        await self.cog.on_message(message)

        message.channel.send.assert_awaited_once()
        assert message.channel.send.await_args.kwargs["reference"] is message.reference
        assert message.channel.send.await_args.kwargs["mention_author"] is False
        message.delete.assert_not_awaited()

    async def test_suppressed_link_is_ignored_by_url_filter(self):
        message = make_message("<https://x.com/user/status/42> <https://clips.twitch.tv/Slug>")

        await self.cog.on_message(message)

        message.channel.send.assert_not_awaited()
        message.delete.assert_not_awaited()

    async def test_author_can_delete_reposted_url_with_x_reaction_while_others_cannot(self):
        self.cog.bot.user = SimpleNamespace(id=999)
        repost_msg = SimpleNamespace(
            author=self.cog.bot.user,
            content="<@123> originally posted: https://fixvx.com/user/status/1",
            delete=AsyncMock(),
        )
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=repost_msg))
        self.cog.bot.get_channel = MagicMock(return_value=channel)

        stranger_payload = SimpleNamespace(user_id=456, emoji="❌", channel_id=1, message_id=50)
        await self.cog.on_raw_reaction_add(stranger_payload)
        repost_msg.delete.assert_not_awaited()

        author_payload = SimpleNamespace(user_id=123, emoji="❌", channel_id=1, message_id=50)
        await self.cog.on_raw_reaction_add(author_payload)
        repost_msg.delete.assert_awaited_once()

    async def test_social_url_rewrite_uses_webhook_as_author_when_available(self):
        message = make_message("look https://twitter.com/foo/status/123")
        message.author.display_name = "Whippy"
        message.author.display_avatar = SimpleNamespace(url="https://cdn.discord/avatar.png")
        webhook = SimpleNamespace(
            name="Tinki Link Fixer",
            token="tok",
            send=AsyncMock(return_value=SimpleNamespace(id=777)),
        )
        message.channel.id = 42
        message.channel.webhooks = AsyncMock(return_value=[])
        message.channel.create_webhook = AsyncMock(return_value=webhook)

        await self.cog.on_message(message)

        webhook.send.assert_awaited_once()
        kwargs = webhook.send.await_args.kwargs
        assert kwargs["content"] == "look https://vxtwitter.com/foo/status/123"
        assert kwargs["username"] == "Whippy"
        assert kwargs["avatar_url"] == "https://cdn.discord/avatar.png"
        assert kwargs["wait"] is True
        assert kwargs["silent"] is True
        message.channel.send.assert_not_awaited()
        message.delete.assert_awaited_once()

    async def test_webhook_repost_in_thread_passes_thread_to_parent_webhook(self):
        webhook = SimpleNamespace(
            name="Tinki Link Fixer",
            token="tok",
            send=AsyncMock(return_value=SimpleNamespace(id=778)),
        )
        parent_channel = SimpleNamespace(
            id=10,
            webhooks=AsyncMock(return_value=[webhook]),
        )
        thread_channel = SimpleNamespace(
            id=11,
            name="my-thread",
            parent=parent_channel,
            send=AsyncMock(),
        )
        message = make_message("https://x.com/user/status/42")
        message.channel = thread_channel
        message.author.display_name = "Whippy"
        message.author.display_avatar = SimpleNamespace(url="https://cdn.discord/avatar.png")

        await self.cog.on_message(message)

        webhook.send.assert_awaited_once()
        assert webhook.send.await_args.kwargs["thread"] is thread_channel
        thread_channel.send.assert_not_awaited()
        message.delete.assert_awaited_once()

    async def test_author_can_delete_webhook_repost_with_x_reaction(self):
        self.cog.bot.user = SimpleNamespace(id=999)
        repost_msg = SimpleNamespace(
            id=777,
            author=SimpleNamespace(id=888, bot=True),
            content="https://fixvx.com/user/status/1",
            delete=AsyncMock(),
        )
        webhook = SimpleNamespace(
            name="Tinki Link Fixer",
            token="tok",
            send=AsyncMock(return_value=repost_msg),
        )
        message = make_message("https://x.com/user/status/1")
        message.author.id = 123
        message.author.display_name = "Whippy"
        message.author.display_avatar = SimpleNamespace(url="https://cdn.discord/avatar.png")
        message.channel.id = 55
        message.channel.webhooks = AsyncMock(return_value=[webhook])
        message.channel.fetch_message = AsyncMock(return_value=repost_msg)
        self.cog.bot.get_channel = MagicMock(return_value=message.channel)

        await self.cog.on_message(message)

        stranger_payload = SimpleNamespace(user_id=456, emoji="❌", channel_id=55, message_id=777)
        await self.cog.on_raw_reaction_add(stranger_payload)
        repost_msg.delete.assert_not_awaited()

        author_payload = SimpleNamespace(user_id=123, emoji="❌", channel_id=55, message_id=777)
        await self.cog.on_raw_reaction_add(author_payload)
        repost_msg.delete.assert_awaited_once()

    async def test_webhook_forbidden_falls_back_to_channel_send(self):
        import discord

        message = make_message("https://x.com/user/status/42")
        message.channel.id = 88
        message.channel.webhooks = AsyncMock(return_value=[])
        message.channel.create_webhook = AsyncMock(
            side_effect=discord.Forbidden(MagicMock(), "Missing Manage Webhooks")
        )

        await self.cog.on_message(message)

        message.channel.send.assert_awaited_once()
        assert "originally posted: https://fixvx.com/user/status/42" in message.channel.send.await_args.args[0]
        message.delete.assert_awaited_once()
