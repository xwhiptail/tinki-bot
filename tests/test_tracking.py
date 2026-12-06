import sys
import os
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from tinki_test_support import (
    make_ctx,
    make_message,
    make_tracking_cog,
)


class TestTrackingGraphs:
    async def test_explode_graph_accepts_mixed_naive_and_aware_timestamps(self):
        from datetime import datetime, timezone

        cog = make_tracking_cog()
        ctx = make_ctx()
        cog.explode[:] = [
            {"timestamp": datetime(2024, 1, 1, tzinfo=timezone.utc).isoformat()},
            {"timestamp": datetime(2024, 1, 2, 12, 0, 0).isoformat()},
            {"timestamp": datetime(2024, 1, 3, tzinfo=timezone.utc).isoformat()},
        ]

        await cog.explode_graph(ctx)

        ctx.send.assert_awaited_once()
        assert "Error:" not in str(ctx.send.call_args.args)

    async def test_sussy_graph_sends_generated_file(self):
        cog = make_tracking_cog()
        ctx = make_ctx()

        with patch.object(cog, "_build_cumulative_graph", return_value="/tmp/sus.png"), \
             patch("cogs.tracking.discord.File", return_value="sus-file"):
            await cog.sussy_graph.callback(cog, ctx)

        ctx.send.assert_awaited_once_with(file="sus-file")

    async def test_grind_graph_sends_generated_file(self):
        cog = make_tracking_cog()
        ctx = make_ctx()

        with patch.object(cog, "_build_cumulative_graph", return_value="/tmp/grind.png"), \
             patch("cogs.tracking.discord.File", return_value="grind-file"):
            await cog.spinny_graph.callback(cog, ctx)

        ctx.send.assert_awaited_once_with(file="grind-file")


class TestTrackingListenersAndCounts:
    async def test_on_message_tracks_explode_and_spinny_usage(self):
        cog = make_tracking_cog()
        message = make_message("I did an :explode: again")
        message.author = SimpleNamespace(bot=False, id=config.USER_WHIPTAIL_ID, name="whiptail")
        message.stickers = [SimpleNamespace(name=config.STICKER_SPINNY)]
        message.created_at = SimpleNamespace(isoformat=lambda: "2026-04-17T12:00:00+00:00")
        message.id = 12

        with patch.object(cog, "_save_explode"), patch.object(cog, "_save_spinny"):
            await cog.on_message(message)

        assert len(cog.explode) == 1
        assert len(cog.spinny) == 1

    async def test_on_message_tracks_sus_variants_for_lhea(self):
        cog = make_tracking_cog()
        emoji = SimpleNamespace(name="sus_blob")
        message = make_message("sus sussy <:sus_blob:123>")
        message.author = SimpleNamespace(bot=False, id=config.USER_LHEA_ID, name="lhea.")
        message.guild = SimpleNamespace(emojis=[emoji])
        message.stickers = [SimpleNamespace(name="sus")]
        message.created_at = SimpleNamespace(isoformat=lambda: "2026-04-17T12:00:00+00:00")
        message.id = 13

        with patch.object(cog, "_save_sus"):
            await cog.on_message(message)

        assert len(cog.sus_and_sticker_usage) == 3

    async def test_count_commands_report_totals(self):
        cog = make_tracking_cog()
        cog.sus_and_sticker_usage[:] = [1, 2]
        cog.spinny[:] = [1]
        cog.explode[:] = [1, 2, 3]
        ctx = make_ctx()
        ctx.guild = SimpleNamespace(emojis=[])
        cog.bot.guilds = []

        await cog.sussy_count.callback(cog, ctx)
        await cog.spinny_count.callback(cog, ctx)
        await cog.explode_count.callback(cog, ctx)

        assert "2 times" in ctx.send.await_args_list[0].args[0]
        assert "1 times" in ctx.send.await_args_list[1].args[0]
        assert "3 times" in ctx.send.await_args_list[2].args[0]

    async def test_dm_message_and_explode_command_handle_missing_guild(self):
        cog = make_tracking_cog()
        message = make_message("sus")
        message.author = SimpleNamespace(bot=False, id=config.USER_LHEA_ID, name="lhea.")
        message.guild = None
        message.stickers = []
        message.created_at = SimpleNamespace(isoformat=lambda: "2026-04-17T12:00:00+00:00")
        message.id = 14

        with patch.object(cog, "_save_sus"):
            await cog.on_message(message)

        assert len(cog.sus_and_sticker_usage) == 1

        ctx = make_ctx()
        ctx.guild = None
        cog.bot.guilds = []
        await cog.explode_count.callback(cog, ctx)
        ctx.send.assert_awaited_once()
