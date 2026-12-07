import asyncio
import sys
import os
from types import SimpleNamespace
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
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
import config
from tinki_test_support import (
    make_ai_cog,
)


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

    def test_gremlin_system_style_is_bubbly_and_nice_with_kawaii_ascii(self):
        style = config.GREMLIN_SYSTEM_STYLE

        assert "NOT a horse girl" in style
        assert "Uma Musume horse girls" in style
        assert "bubbly" in style
        assert "nice" in style
        assert "kawaii Japanese ASCII" in style
        assert "sup bitches" not in style
        assert "rude-familiar greetings" not in style
        assert "roast people" not in style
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
        stale_response = SimpleNamespace(
            output_text="The civ just added to AoE4 was the Ottomans, in the Anniversary Update."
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
            "_create_openai_response",
            new=AsyncMock(return_value=(stale_response, None)),
        ) as response_mock:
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
        assert response_mock.await_count == 2

    async def test_generate_grounded_reply_falls_back_to_resident_evil_source_hint(self):
        cog = make_ai_cog()
        stale_response = SimpleNamespace(
            output_text="If you mean released rather than announced, the newest fully out mainline entry is still Resident Evil 4 Remake (2023)."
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
            "_create_openai_response",
            new=AsyncMock(return_value=(stale_response, None)),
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

    def test_load_repo_documents_includes_internals_for_emote_and_gif_caching(self):
        from pathlib import Path
        from utils.ai_brain import load_repo_documents, retrieve_repo_context

        docs = load_repo_documents(Path(__file__).resolve().parent.parent)
        assert "docs/internals.md" in docs
        emote_chunks = "\n".join(retrieve_repo_context("how does emote vault caching work?", docs))
        gif_chunks = "\n".join(retrieve_repo_context("how does frequent gif cache and topgifs work?", docs))
        assert "emote_vault.json" in emote_chunks
        assert "gif_cache.json" in gif_chunks
