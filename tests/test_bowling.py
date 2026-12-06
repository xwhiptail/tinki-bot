import json
import sys
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from tinki_test_support import (
    make_bowling_cog,
    make_ctx,
    make_message,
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
        user.id = config.USER_CATE_ID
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
        good_user = MagicMock(); good_user.id = config.USER_CATE_ID; good_user.name = '_cate'; good_user.bot = False
        bad_user  = MagicMock(); bad_user.id = 999999; bad_user.name  = 'whiptail'; bad_user.bot = False
        reaction  = MagicMock(); reaction.emoji = '❌'; reaction.message.id = 99

        assert check(reaction, good_user) is True
        assert check(reaction, bad_user)  is False

    async def test_undo_check_matches_by_cate_id_when_username_changes(self):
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
        with patch("cogs.bowling.USER_CATE_ID", 777):
            await self.cog._undo_window(confirm_msg, entry)
            check = captured_check["fn"]
            renamed_cate = SimpleNamespace(id=777, name="new_handle", bot=False)
            impostor = SimpleNamespace(id=888, name="_cate", bot=False)
            reaction = SimpleNamespace(emoji="❌", message=SimpleNamespace(id=99))
            assert check(reaction, renamed_cate) is True
            assert check(reaction, impostor) is False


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

    async def test_graphs_report_empty_scores(self):
        self.cog.scores[:] = []
        ctx = make_ctx()

        await self.cog.graph_scores.callback(self.cog, ctx)
        await self.cog.distribution_graph.callback(self.cog, ctx)

        assert [c.args[0] for c in ctx.send.await_args_list] == [
            "No scores found for Jun.",
            "No scores found for Jun.",
        ]
