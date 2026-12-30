from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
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


async def test_poll_once_across_restarts(cog):
    channel = NS(guild=NS(id=GUILD), send=AsyncMock())
    cog.bot.wait_until_ready = AsyncMock()
    cog.bot.get_channel.return_value = channel
    cog.relay.return_value = dict(reviewer="123456789012345678", drafts=[dict(key=KEY, channel="test", when="later")], after=None)
    await cog.poll()
    await cog.poll()
    assert cog.reviewer == "123456789012345678"
    cog.local_reviewer = "123456789012345679"
    await cog.poll()
    assert not cog.reviewer
    channel.send.assert_awaited_once()
    assert "<@123456789012345678>" in channel.send.call_args.args[0]
    allowed = channel.send.call_args.kwargs["allowed_mentions"].to_dict()
    assert allowed["users"] == [123456789012345678]
    assert not allowed["parse"]
    assert channel.send.call_args.kwargs["view"].children[1].custom_id == "review." + KEY


async def test_gateway_review(cog):
    cog.reviewer = "123456789012345678"
    i = NS(guild_id=GUILD, channel_id=0, user=NS(id=1), response=AsyncMock(),
           type=discord.InteractionType.component, data=dict(custom_id="review." + KEY))
    await cog.on_interaction(i)
    i.response.send_message.assert_not_called()
    i.channel_id = CHANNEL
    await cog.on_interaction(i)
    i.response.send_message.assert_awaited_once()
    cog.relay.assert_not_called()
    i.user.id = 123456789012345678
    cog.relay.return_value = dict(type=9, data=dict(title="Approve", custom_id="approve." + KEY,
        components=[dict(label="Title", component=dict(custom_id="title", required=True,
                        max_length=100, style=1, value="Example")),
                    dict(label="Visibility", component=dict(custom_id="privacy", required=True,
                        max_length=8, style=1, value="private")),
                    dict(label="Made for kids?", component=dict(custom_id="kids", required=True,
                        max_length=3, style=1))]))
    await cog.on_interaction(i)
    modal = i.response.send_modal.call_args.args[0]
    fields = [row["component"] for row in modal.to_components()]
    assert [field["value"] for field in fields] == ["Example", "public", "no"]
    i.type = discord.InteractionType.modal_submit
    i.data = dict(custom_id=modal.custom_id, components=[])
    i.edit_original_response = AsyncMock()
    cog.relay.return_value = dict(type=4, data=dict(content="Scheduled"))
    await cog.on_interaction(i)
    i.response.defer.assert_awaited_once()
    i.edit_original_response.assert_awaited_once_with(content="Scheduled")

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

@pytest.mark.parametrize("success", [True, False])
async def test_approval_card(cog, success):
    cog.reviewer = "123456789012345678"
    when = "2026-12-30T17:00:00.000Z"
    card = NS(author=cog.bot.user, content="YouTube channel test " + when + "\nPreview",
              components=[NS(children=[NS(custom_id="review." + KEY)])], edit=AsyncMock())
    i = NS(guild_id=GUILD, channel_id=CHANNEL, user=NS(id=int(cog.reviewer)), response=AsyncMock(),
           type=discord.InteractionType.modal_submit, data=dict(custom_id="approve." + KEY),
           message=card, edit_original_response=AsyncMock())
    result = "Approved and scheduled for " + when if success else "Could not confirm approval."
    cog.relay.return_value = dict(type=4, data=dict(content=result))
    await cog.on_interaction(i)
    i.edit_original_response.assert_awaited_once_with(content=result)
    if success:
        assert "Done" in card.edit.call_args.kwargs["content"]
        assert card.edit.call_args.kwargs["view"] is None
    else:
        card.edit.assert_not_awaited()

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
