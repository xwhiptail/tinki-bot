"""Gateway relay for UploadForMe's individual YouTube reviews."""
import hashlib
import hmac
import json
import logging
import os
import re
import time

import aiohttp
import discord
from discord.ext import commands, tasks

import config

GUILD = 438182045236330506
CHANNEL = 1587843990747611366
URL = "https://uploadforme.com/api/discord"
ACTION = re.compile(r"(review|approve)\.[\w-]{32}\.[\w-]{43}")


async def handle_status(bot, message):
    if (getattr(message.channel, "id", None) != CHANNEL
            or getattr(message.guild, "id", None) != GUILD
            or not re.search(fr"<@!?{bot.user.id}>", message.content)
            or not re.search(r"\b(video|upload|draft)s?\b", message.content, re.I)
            or not re.search(r"\b(status(es)?|pending|awaiting review)\b", message.content, re.I)):
        return False

    reviews = bot.get_cog("UploadReviews")
    answer = "I couldn't check pending YouTube drafts. Check UploadForMe Schedule & History."
    if reviews and len(reviews.secret) >= 32:
        try:
            page = await reviews.relay(type="pending", after=None)
            actor = str(message.author.id)
            if actor != page["reviewer"] or reviews.local_reviewer not in ("", actor):
                answer = "Only the designated reviewer can check pending drafts."
            else:
                rows = page["drafts"]
                count = f"{len(rows)}" if not page["after"] else f"at least {len(rows)}"
                lines = [f"YouTube drafts awaiting approval: {count}."]
                for row in rows[:5]:
                    draft_id = row["key"].split(".")[0]
                    lines.append(f"[Preview {draft_id[:8]}](https://uploadforme.com/#review-draft={draft_id})"
                                 f" | Channel {row['channel']} | {row['when']}")
                if len(rows) > 5 or page["after"]:
                    lines.append("Showing up to five previews.")
                lines.append("For scheduled, published or failed videos, check UploadForMe Schedule & History.")
                answer = "\n".join(lines)
        except Exception:
            logging.exception("UploadForMe status lookup failed")
    await message.reply(answer, allowed_mentions=discord.AllowedMentions.none())
    return True


class UploadReviews(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.secret = os.getenv("TINKI_REVIEW_SECRET", "").encode()
        self.local_reviewer = os.getenv("DISCORD_REVIEWER_ID", "")
        self.reviewer = ""
        self.receipts = config.DATA_DIR / "upload_reviews.json"

    async def cog_load(self):
        if len(self.secret) >= 32:
            self.poll.start()
            self.poll_tiktok.start()

    def cog_unload(self):
        self.poll.cancel()
        self.poll_tiktok.cancel()

    async def relay(self, **event):
        raw = json.dumps(dict(event, guild_id=str(GUILD), channel_id=str(CHANNEL),
                              application_id=str(self.bot.user.id))).encode()
        stamp = str(int(time.time()))
        mac = hmac.new(self.secret, stamp.encode() + b"." + raw, hashlib.sha256)
        headers = {"X-Tinki-Time": stamp, "X-Tinki-Signature": mac.hexdigest(),
                   "Content-Type": "application/json"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.post(URL, data=raw, headers=headers, allow_redirects=False) as response:
                response.raise_for_status()
                return await response.json()

    async def mark_done(self, card, key, when):
        if not card or card.author.id != self.bot.user.id:
            return False
        if not any(getattr(button, "custom_id", None) == "review." + key
                   for row in card.components for button in row.children):
            return False
        header = card.content.splitlines()[0]
        if not header.endswith(when):
            return False
        await card.edit(content=f"\u2705 **Done** · Approved and scheduled\n{header}",
                        view=None, allowed_mentions=discord.AllowedMentions.none())
        return True

    async def restore_completed_cards(self, channel):
        # Pre-upgrade approvals verified against the scheduled YouTube media keys.
        marker = self.receipts.with_name("verified_review_cards.json")
        if not marker.exists():
            return
        verified = json.loads(marker.read_text())
        count = 0
        async for card in channel.history(limit=100):
            for row in card.components:
                for button in getattr(row, "children", []):
                    action = getattr(button, "custom_id", None) or ""
                    if action.startswith("review.") and ACTION.fullmatch(action):
                        when = verified.get(action.split(".")[1])
                        if when and await self.mark_done(card, action[7:], when):
                            count += 1
        marker.rename(marker.with_suffix(".done"))
        logging.info("Updated %s verified YouTube review cards", count)

    async def sync_tiktok_cards(self, channel, state, completed, persist):
        cards = state.setdefault("cards", {})
        missing = set(state["sent"]) - cards.keys()
        prefix = "https://uploadforme.com/tiktok-caption/#"
        marker = "**TikTok draft ready** · "
        if missing:
            async for card in channel.history(limit=100):
                if card.author.id != self.bot.user.id or marker not in card.content:
                    continue
                for row in card.components:
                    for button in getattr(row, "children", []):
                        url = getattr(button, "url", "") or ""
                        if not url.startswith(prefix):
                            continue
                        info = await self.relay(type="tiktok_receipt", token=url[len(prefix):])
                        delivery = info.get("delivery")
                        if delivery in missing:
                            cards[delivery] = card.id
                            missing.remove(delivery)
                            persist()
                            logging.info("Linked existing TikTok card %s", delivery[:10])
                if not missing:
                    break
        for delivery in set(completed) & cards.keys():
            if not cards[delivery]:
                continue
            try:
                card = await channel.fetch_message(cards[delivery])
                if card.author.id != self.bot.user.id:
                    continue
                if marker in card.content:
                    title = card.content.split(marker, 1)[1].split("\n", 1)[0]
                    await card.edit(content=f"\u2705 **Done** · Posted on TikTok\n{title}",
                                    view=None, allowed_mentions=discord.AllowedMentions.none())
                    logging.info("Completed TikTok card %s", delivery[:10])
                elif "**Done** · Posted on TikTok" not in card.content:
                    continue
            except discord.NotFound:
                pass
            except discord.HTTPException:
                logging.exception("Retrying TikTok card update next poll")
                continue
            cards[delivery] = None
            persist()

    @tasks.loop(minutes=1)
    async def poll_tiktok(self):
        await self.bot.wait_until_ready()
        try:
            channel = self.bot.get_channel(CHANNEL)
            if not channel or channel.guild.id != GUILD:
                return
            page = await self.relay(type="tiktok_inbox")
            reviewer = page.get("reviewer", "")
            if not re.fullmatch(r"[0-9]{17,20}", reviewer) or (
                    self.local_reviewer and self.local_reviewer != reviewer):
                return
            path = self.receipts.with_name("tiktok_inbox.json")
            now = int(time.time() * 1000)
            state = json.loads(path.read_text()) if path.exists() else {
                "since": now - 3600000, "sent": {}}

            def persist():
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(state))
                tmp.replace(path)

            if not path.exists():
                persist()
            for item in reversed(page["items"]):
                delivery = item["delivery"]
                if item["started"] < state["since"] or delivery in state["sent"]:
                    continue
                if not re.fullmatch(r"[A-Za-z0-9_-]{43}", delivery) or not re.fullmatch(
                        r"[A-Za-z0-9_-]{32,450}", item["token"]):
                    continue
                title = discord.utils.escape_markdown(discord.utils.escape_mentions(
                    (item.get("title") or "Untitled video").replace("\n", " ")[:140]))
                text = f"<@{reviewer}> **TikTok draft ready** · {title}\nOpen your TikTok Inbox to finish posting."
                caption = item.get("caption") or ""
                view = discord.ui.View(timeout=60)
                if caption:
                    view.add_item(discord.ui.Button(label="Copy caption and hashtags",
                        url="https://uploadforme.com/tiktok-caption/#" + item["token"]))
                    block = "\n```\n" + caption + "\n```"
                    if "```" not in caption and len((text + block).encode("utf-16-le")) <= 4000:
                        text += block
                else:
                    text += "\nNo caption was saved."
                card = await channel.send(text, view=view if caption else None, suppress_embeds=True,
                    allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=int(reviewer))],
                                                            roles=False, everyone=False, replied_user=False))
                logging.info("TikTok Inbox alert sent for %s", delivery[:10])
                state.setdefault("cards", {})[delivery] = card.id
                state["sent"][delivery] = now
                state["sent"] = {k: v for k, v in state["sent"].items() if now - v < 8 * 86400000}
                state["cards"] = {k: v for k, v in state["cards"].items() if k in state["sent"]}
                persist()
            await self.sync_tiktok_cards(channel, state, page.get("completed", []), persist)
        except Exception:
            logging.exception("UploadForMe TikTok Inbox poll failed")

    @tasks.loop(minutes=1)
    async def poll(self):
        await self.bot.wait_until_ready()
        try:
            channel = self.bot.get_channel(CHANNEL)
            if not channel or channel.guild.id != GUILD:
                return
            seen = set(json.loads(self.receipts.read_text())) if self.receipts.exists() else set()
            active = set()
            after = None
            while True:
                page = await self.relay(type="pending", after=after)
                reviewer = page.get("reviewer", "")
                if not re.fullmatch(r"[0-9]{17,20}", reviewer) or (
                        self.local_reviewer and self.local_reviewer != reviewer):
                    self.reviewer = ""
                    logging.error("UploadForMe reviewer missing or mismatched")
                    return
                self.reviewer = reviewer
                for draft in page["drafts"]:
                    key = draft["key"]
                    active.add(key)
                    if key in seen:
                        continue
                    view = discord.ui.View(timeout=60)
                    view.add_item(discord.ui.Button(label="Preview video",
                        url="https://uploadforme.com/#review-draft=" + key.split(".")[0]))
                    view.add_item(discord.ui.Button(label="Review and approve",
                        style=discord.ButtonStyle.primary, custom_id="review." + key))
                    await channel.send(
                        f"YouTube channel {draft['channel']} • {draft['when']}\n"
                        f"<@{reviewer}> Preview before approving. Submit the form to schedule this video only. "
                        "Delivery may occur up to 26 hours later.",
                        view=view, allowed_mentions=discord.AllowedMentions(
                            users=[discord.Object(id=int(reviewer))], roles=False,
                            everyone=False, replied_user=False))
                    seen.add(key)
                    self.save(seen)
                after = page["after"]
                if not after:
                    break
            if seen != active:
                self.save(active)
            await self.restore_completed_cards(channel)
        except Exception:
            logging.exception("UploadForMe review poll failed")

    def save(self, keys):
        temp = self.receipts.with_suffix(".tmp")
        temp.write_text(json.dumps(sorted(keys)))
        temp.replace(self.receipts)

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        if (interaction.guild_id != GUILD or interaction.channel_id != CHANNEL
                or len(self.secret) < 32 or not self.reviewer.isdigit()):
            return
        data = interaction.data or {}
        match = ACTION.fullmatch(data.get("custom_id", ""))
        if not match:
            return
        submit = match[1] == "approve"
        if interaction.type.value != (5 if submit else 3):
            return
        if str(interaction.user.id) != self.reviewer:
            await interaction.response.send_message("Only the designated reviewer can approve.", ephemeral=True)
            return
        if submit:
            await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            import asyncio
            result = await asyncio.wait_for(self.relay(type=interaction.type.value,
                member={"user": {"id": str(interaction.user.id)}}, data=data), 12 if submit else 2.2)
            payload = result["data"]
            if result["type"] == 9 and not submit:
                modal = discord.ui.Modal(title=payload["title"], custom_id=payload["custom_id"], timeout=600)
                for field in payload["components"]:
                    item = field["component"]
                    modal.add_item(discord.ui.Label(text=field["label"], component=discord.ui.TextInput(
                        custom_id=item["custom_id"], default={"privacy": "public", "kids": "no"}.get(item["custom_id"], item.get("value")),
                        required=item["required"],
                        max_length=item["max_length"], style=discord.TextStyle(item["style"]))))
                await interaction.response.send_modal(modal)
                return
            message = payload["content"]
        except Exception:
            logging.exception("UploadForMe interaction failed")
            message = "Review unavailable. Check Schedule & History before retrying."
        if submit:
            prefix = "Approved and scheduled for "
            if message.startswith(prefix):
                try:
                    updated = await self.mark_done(interaction.message, data["custom_id"][8:],
                                                   message[len(prefix):])
                    if not updated:
                        logging.warning("Could not match approved YouTube review card")
                except Exception:
                    logging.exception("Could not update approved YouTube review card")
            await interaction.edit_original_response(content=message)
        else:
            await interaction.response.send_message(message, ephemeral=True)


async def setup(bot):
    await bot.add_cog(UploadReviews(bot))
