import asyncio

import discord
from discord.ext import commands

from config import CHANNEL_MUSE
from utils.url_rewriter import (
    append_twitch_clip_suffix,
    has_unprotected_twitch_clip,
    rewrite_social_urls,
)

DELETE_REPOST_EMOJI = "\u274c"
NO_ALLOWED_MENTIONS = discord.AllowedMentions.none()
WEBHOOK_NAME = "Tinki Link Fixer"
MAX_TRACKED_REPOSTS = 500


class URLFilter(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._webhook_cache: dict[int, discord.Webhook] = {}
        self._repost_authors: dict[int, int] = {}

    @staticmethod
    async def _safe_delete(msg) -> bool:
        try:
            await msg.delete()
            return True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return False

    def _track_repost_author(self, sent_message, author_id: int | None) -> None:
        msg_id = getattr(sent_message, "id", None)
        if not msg_id or not author_id:
            return
        self._repost_authors[msg_id] = author_id
        while len(self._repost_authors) > MAX_TRACKED_REPOSTS:
            oldest_id = next(iter(self._repost_authors))
            self._repost_authors.pop(oldest_id, None)

    @staticmethod
    def _resolve_webhook_target(channel):
        """Return (webhook_parent_channel, thread_or_none) if webhooks are supported."""
        if callable(getattr(channel, "webhooks", None)):
            return channel, None
        parent = getattr(channel, "parent", None)
        if parent is not None and callable(getattr(parent, "webhooks", None)):
            return parent, channel
        return None, None

    async def _get_or_create_webhook(self, target_channel):
        channel_id = getattr(target_channel, "id", None)
        if channel_id is not None and channel_id in self._webhook_cache:
            return self._webhook_cache[channel_id]

        try:
            existing = await target_channel.webhooks()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException, TypeError):
            return None

        webhook = None
        for candidate in existing or ():
            if getattr(candidate, "name", None) == WEBHOOK_NAME and getattr(candidate, "token", None):
                webhook = candidate
                break

        if webhook is None:
            try:
                webhook = await target_channel.create_webhook(
                    name=WEBHOOK_NAME,
                    reason="Repost fixed social/clip links as original author",
                )
            except (discord.Forbidden, discord.NotFound, discord.HTTPException, TypeError):
                return None

        if channel_id is not None and webhook is not None:
            self._webhook_cache[channel_id] = webhook
        return webhook

    async def _send_via_webhook(self, message, rewritten_body: str):
        target_channel, thread = self._resolve_webhook_target(message.channel)
        if target_channel is None:
            return None

        author = message.author
        username = (getattr(author, "display_name", None) or getattr(author, "name", None) or "User")[:80]
        display_avatar = getattr(author, "display_avatar", None)
        avatar_url = str(display_avatar.url) if getattr(display_avatar, "url", None) else None

        for attempt in range(2):
            webhook = await self._get_or_create_webhook(target_channel)
            if webhook is None:
                return None

            kwargs = {
                "content": rewritten_body,
                "username": username,
                "wait": True,
                "silent": True,
                "allowed_mentions": NO_ALLOWED_MENTIONS,
            }
            if avatar_url:
                kwargs["avatar_url"] = avatar_url
            if thread is not None:
                kwargs["thread"] = thread

            try:
                return await webhook.send(**kwargs)
            except discord.NotFound:
                # Cached webhook was deleted externally; clear cache and recreate once.
                channel_id = getattr(target_channel, "id", None)
                if channel_id is not None:
                    self._webhook_cache.pop(channel_id, None)
                if attempt == 0:
                    continue
                return None
            except (discord.Forbidden, discord.HTTPException, TypeError):
                return None
        return None

    async def _send_repost(self, message, rewritten_body: str):
        ref = getattr(message, "reference", None)
        # Webhooks cannot attach native Discord message replies, so preserve replies via channel.send.
        if ref is None:
            sent = await self._send_via_webhook(message, rewritten_body)
            if sent is not None:
                self._track_repost_author(sent, getattr(message.author, "id", None))
                return sent

        text = f"{message.author.mention} originally posted: {rewritten_body}"
        kwargs = {
            "silent": True,
            "allowed_mentions": NO_ALLOWED_MENTIONS,
        }
        if ref is not None:
            try:
                sent = await message.channel.send(
                    text,
                    reference=ref,
                    mention_author=False,
                    **kwargs,
                )
                self._track_repost_author(sent, getattr(message.author, "id", None))
                return sent
            except discord.HTTPException:
                pass
        sent = await message.channel.send(text, **kwargs)
        self._track_repost_author(sent, getattr(message.author, "id", None))
        return sent

    @staticmethod
    def _is_author_of_repost(content: str, user_id: int) -> bool:
        if not content:
            return False
        return content.startswith((
            f"<@{user_id}> originally posted:",
            f"<@!{user_id}> originally posted:",
        ))

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot:
            return
        content = message.content or ""
        if not content or content.startswith(('!', '$')):
            return
        if getattr(message.channel, "name", None) == CHANNEL_MUSE:
            return

        rewritten = rewrite_social_urls(content)
        social_changed = rewritten != content
        has_clip = has_unprotected_twitch_clip(rewritten)

        if not social_changed and not has_clip:
            return

        # Never delete a user message that also carries uploaded attachments.
        can_delete_original = not bool(getattr(message, "attachments", None))

        # Twitch clip embed fix (also incorporates any social URL rewrites in the same message)
        if has_clip:
            if any(embed.type == 'video' for embed in message.embeds):
                if social_changed:
                    await self._send_repost(message, rewritten)
                    if can_delete_original:
                        await self._safe_delete(message)
                return

            embedded = False
            for suffix in ['#', '?a', '?b', '?c', '?d', '?e']:
                candidate = append_twitch_clip_suffix(rewritten, suffix)
                sent = await self._send_repost(message, candidate)
                await asyncio.sleep(3)
                try:
                    sent = await message.channel.fetch_message(sent.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    break
                if any(embed.type == 'video' for embed in sent.embeds):
                    embedded = True
                    break
                await self._safe_delete(sent)

            if embedded:
                if can_delete_original:
                    await self._safe_delete(message)
            elif social_changed:
                # Clip embed failed, so fall back to posting the social URL rewrite alone.
                await self._send_repost(message, rewritten)
                if can_delete_original:
                    await self._safe_delete(message)
            return

        # Social URL rewrites only
        await self._send_repost(message, rewritten)
        if can_delete_original:
            await self._safe_delete(message)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        """Allow the original poster to react ❌ to delete their reposted link."""
        bot_user = getattr(self.bot, "user", None)
        if bot_user and payload.user_id == bot_user.id:
            return
        if str(payload.emoji) != DELETE_REPOST_EMOJI:
            return

        channel = self.bot.get_channel(payload.channel_id)
        if not channel:
            return
        try:
            message = await channel.fetch_message(payload.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        if self._repost_authors.get(payload.message_id) == payload.user_id:
            if await self._safe_delete(message):
                self._repost_authors.pop(payload.message_id, None)
            return
        if bot_user and getattr(message, "author", None) != bot_user:
            return
        if self._is_author_of_repost(getattr(message, "content", ""), payload.user_id):
            await self._safe_delete(message)


async def setup(bot):
    await bot.add_cog(URLFilter(bot))
