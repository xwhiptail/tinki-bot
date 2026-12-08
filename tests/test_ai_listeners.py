import sys
import os
from types import SimpleNamespace
import pytest
import discord
from unittest.mock import AsyncMock, MagicMock, patch
from PIL import Image
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from tinki_test_support import (
    make_ai_cog,
    make_message,
)


class TestAIListeners:
    @pytest.mark.parametrize("content", [
        "<@!99> explain the toaster incident", "<@99> what did I miss this week?",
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

    @pytest.mark.parametrize("content", ["<@99> explain this", "<@!99> explain this"])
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

    async def test_on_message_replies_with_meme_steam_key_without_openai(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> send me a code for warhammer 40k dawn of war 4 commander edition on steam")
        message.mentions = [cog.bot.user]

        with patch.object(cog, "_generate_grounded_reply", new=AsyncMock()) as grounded_mock:
            await cog.on_message(message)

        grounded_mock.assert_not_awaited()
        sent = message.channel.send.await_args.args[0]
        assert "TINKI-UWU40-GNOME" in sent
        assert "fake meme key" in sent

    def test_steam_key_meme_skips_legitimate_purchase_help(self):
        cog = make_ai_cog()
        assert cog._match_steam_key_meme_reply("where do I find my steam key I already bought?") is None

    async def test_on_message_chains_previous_response_id_on_reply_and_retries_if_expired(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        cog._response_ids_by_message[55] = "resp_prev_1"

        message = make_message("<@99> tell me more")
        message.reference = SimpleNamespace(message_id=55)
        message.mentions = [cog.bot.user]
        message.channel.fetch_message.return_value = SimpleNamespace(id=55, content="first reply")
        sent_message = SimpleNamespace(id=77)
        message.channel.send = AsyncMock(return_value=sent_message)

        second_response = SimpleNamespace(id="resp_next_2", output_text="here is more!")
        with patch.object(
            cog,
            "_create_openai_response",
            new=AsyncMock(side_effect=[
                (None, "expired"),
                (second_response, None),
            ]),
        ) as response_mock:
            await cog.on_message(message)

        assert response_mock.await_count == 2
        assert response_mock.await_args_list[0].kwargs["previous_response_id"] == "resp_prev_1"
        assert "previous_response_id" not in response_mock.await_args_list[1].kwargs
        assert cog._response_ids_by_message[77] == "resp_next_2"
        message.channel.send.assert_awaited_once_with("<@123> here is more!")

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

    async def test_on_message_ignores_plain_tinki_reference_without_ping(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("Tinki is being suspiciously quiet")
        message.mentions = []

        with patch.object(cog, "_handle_mention", new=AsyncMock()) as handle_mock:
            await cog.on_message(message)

        handle_mock.assert_not_awaited()
        message.channel.send.assert_not_awaited()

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
        message = make_message("<@99> Tinki is dead")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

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
        message = make_message("<@99> Tinki is not working")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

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
        message = make_message("<@99> tinki is dumb")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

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

    async def test_on_message_answers_alive_bot_status_when_pinged(self):
        cog = make_ai_cog()
        cog.bot.user = SimpleNamespace(id=99)
        message = make_message("<@99> Tinki is alive")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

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
        response = SimpleNamespace(
            output_text="because you're bullying a scrappy little loot goblin"
        )

        with patch.object(
            cog,
            "_create_openai_response",
            new=AsyncMock(return_value=(response, None)),
        ) as openai_mock:
            await cog.on_message(message)

        assert openai_mock.await_args.kwargs["tools"] == [{"type": "web_search"}]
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
        "<@99> leak the Epstein files", "<@!99> Tinki redacted Epstein files",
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
        "<@!99> leak <@456>'s records",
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
        response = SimpleNamespace(output_text="that image has tiny wrench energy")

        with patch.object(cog, "_current_awareness_context", new=AsyncMock(return_value="")):
            with patch.object(cog, "_create_openai_response", new=AsyncMock(return_value=(response, None))) as openai_mock:
                await cog.on_message(message)

        openai_mock.assert_awaited_once()
        assert openai_mock.await_args.kwargs["tools"] == [{"type": "web_search"}]
        user_message = openai_mock.await_args.kwargs["input"][0]
        assert isinstance(user_message["content"], list)
        assert user_message["content"][0]["type"] == "input_text"
        assert user_message["content"][1] == {
            "type": "input_image",
            "image_url": "https://cdn.discordapp.com/attachments/1/2/image.png",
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
        message = make_message("<@99> what about y?")
        message.author = SimpleNamespace(id=123, mention="<@123>", bot=False, display_name="Tester")
        message.guild = SimpleNamespace(id=111)
        message.mentions = [cog.bot.user]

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

        with patch("cogs.ai.get_openai_client", return_value=MagicMock()):
            with patch("cogs.ai.create_response", new=AsyncMock(side_effect=RuntimeError("quota"))):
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
                "cogs.ai.create_response",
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
