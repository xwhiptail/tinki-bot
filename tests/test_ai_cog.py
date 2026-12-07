import json
import sys
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from tinki_test_support import (
    _async_iter,
    make_ai_cog,
    make_message,
)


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
        from cogs.ai_troubleshooting import TROUBLESHOOTING_REPLY_HINT
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> help fix my PC crashes")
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
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> can you diagnose Lhea's computer problems?")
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
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> can you help <@321> with ongoing computer issues? Consider all the things Lhea tried in the past")
        message.author.id, message.author.display_name = 123, "Whippy"
        lhea = SimpleNamespace(id=321, display_name="lhea", bot=False)
        message.mentions = [cog.bot.user, lhea]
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
        with patch("cogs.ai_troubleshooting.build_troubleshooting_context", new=AsyncMock(return_value=history)) as lookup:
            await cog.on_message(message)
        lookup.assert_awaited_once()
        assert "audio continues" in cog._generate_grounded_reply.await_args.args[6]
        assert "did not fix it" in cog._generate_grounded_reply.await_args.args[6]
        assert '"subject": "lhea"' in cog._generate_grounded_reply.await_args.args[6]
        cog._save_ai_memory.assert_not_called()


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
        assert "bubbly, nice" in prompt_text
        assert "kawaii Japanese ASCII" in prompt_text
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
        assert "bubbly, nice" in prompt_text
        assert "kawaii Japanese ASCII" in prompt_text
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
