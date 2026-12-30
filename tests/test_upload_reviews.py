from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from cogs.upload_reviews import UploadReviews, CHANNEL, GUILD

KEY = "a" * 32 + "." + "b" * 43


@pytest.fixture
def cog(monkeypatch, tmp_path):
    monkeypatch.setenv("TINKI_REVIEW_SECRET", "x" * 64)
    monkeypatch.delenv("DISCORD_REVIEWER_ID", raising=False)
    obj = UploadReviews(Mock())
    obj.receipts = tmp_path / "seen.json"
    obj.relay = AsyncMock()
    return obj


async def test_only_tiktok_poll_starts(cog, monkeypatch):
    loop = Mock()
    monkeypatch.setattr(cog, "poll_tiktok", loop)
    await cog.cog_load()
    loop.start.assert_called_once()
    cog.cog_unload()
    loop.cancel.assert_called_once()
    cog.relay.assert_not_awaited()


@pytest.mark.parametrize("prefix", ["review", "approve"])
async def test_old_cards_redirect_privately_without_approving(cog, prefix):
    i = NS(guild_id=GUILD, channel_id=0, response=AsyncMock(),
           data=dict(custom_id=prefix + "." + KEY))
    await cog.on_interaction(i)
    i.response.send_message.assert_not_awaited()
    i.channel_id = CHANNEL
    await cog.on_interaction(i)
    i.response.send_message.assert_awaited_once()
    assert i.response.send_message.call_args.kwargs["ephemeral"]
    assert "uploadforme.com/#queue" in i.response.send_message.call_args.args[0]
    cog.relay.assert_not_awaited()


async def test_status_mention(cog):
    from cogs.ai import AI
    cog.bot.user.id = 99
    cog.bot.get_cog.return_value = cog
    msg = NS(author=NS(id=123456789012345678, bot=False), guild=NS(id=GUILD),
             channel=NS(id=CHANNEL), reply=AsyncMock(),
             content="<@99> can you see the video statuses")
    cog.relay.return_value = dict(reviewer=str(msg.author.id), after=None,
        drafts=[dict(key=KEY, channel="test", when="later")])
    await AI.on_message(NS(bot=cog.bot), msg)
    msg.reply.assert_awaited_once()
    assert "approval: 1" in msg.reply.call_args.args[0]
    assert KEY not in msg.reply.call_args.args[0]
    msg.author.id += 1
    await AI.on_message(NS(bot=cog.bot), msg)
    assert "Only the designated" in msg.reply.call_args.args[0]
    cog.relay.side_effect = RuntimeError()
    await AI.on_message(NS(bot=cog.bot), msg)
    assert "couldn't check" in msg.reply.call_args.args[0]

async def test_tiktok_inbox_once_across_restart(cog):
    import time
    channel = NS(guild=NS(id=GUILD), send=AsyncMock())
    cog.bot.wait_until_ready = AsyncMock()
    cog.bot.get_channel.return_value = channel
    channel.send.return_value = NS(id=101)
    item = dict(delivery="d"*43, started=int(time.time()*1000), title="Clip",
                caption="Why?\n#shorts #InspectorFig", token="z"*80)
    cog.relay.return_value = dict(reviewer="123456789012345678",
        items=[item,dict(item, delivery="o"*43, started=1)])
    cog.local_reviewer = "111111111111111111"
    await cog.poll_tiktok()
    channel.send.assert_not_awaited()
    cog.local_reviewer = ""
    await cog.poll_tiktok()
    await cog.poll_tiktok()
    channel.send.assert_awaited_once()
    args = channel.send.call_args
    assert "<@123456789012345678>" in args.args[0] and item["caption"] in args.args[0]
    assert args.kwargs["allowed_mentions"].to_dict()["users"] == [123456789012345678]
    assert args.kwargs["view"].children[0].url == "https://uploadforme.com/tiktok-caption/#" + item["token"]
    item.update(delivery="b"*43, caption="x"*2200)
    await cog.poll_tiktok()
    assert channel.send.await_count == 2
    assert len(channel.send.call_args.args[0]) < 2000
    assert channel.send.call_args.kwargs["view"].children[0].label == "Copy caption and hashtags"

async def test_tiktok_card_completion_and_legacy_lookup(cog):
    card = NS(author=cog.bot.user, id=902, edit=AsyncMock(),
              content="<@123> **TikTok draft ready** · Airbag\nOpen your TikTok Inbox",
              components=[NS(children=[NS(url="https://uploadforme.com/tiktok-caption/#receipt")])])
    async def history(limit):
        yield card
    channel = NS(history=history, fetch_message=AsyncMock(return_value=card))
    delivery = "d"*43
    state = {"sent": {delivery: 10}}
    cog.relay.return_value = {"delivery":delivery}
    await cog.sync_tiktok_cards(channel, state, [], Mock())
    assert state["cards"][delivery] == card.id
    card.edit.assert_not_awaited()
    await cog.sync_tiktok_cards(channel, state, [delivery], Mock())
    await cog.sync_tiktok_cards(channel, state, [delivery], Mock())
    card.edit.assert_awaited_once()
    args = card.edit.call_args.kwargs
    assert "**Done** · Posted on TikTok\nAirbag" in args["content"]
    assert "<@" not in args["content"] and args["view"] is None
    assert not args["allowed_mentions"].to_dict()["parse"]
