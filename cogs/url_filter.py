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


class URLFilter(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @staticmethod
    async def _safe_delete(msg) -> bool:
        try:
            await msg.delete()
            return True
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return False

    @staticmethod
    async def _send_repost(message, rewritten_body: str):
        text = f"{message.author.mention} originally posted: {rewritten_body}"
        kwargs = {
            "silent": True,
            "allowed_mentions": NO_ALLOWED_MENTIONS,
        }
        ref = getattr(message, "reference", None)
        if ref is not None:
            try:
                return await message.channel.send(
                    text,
                    reference=ref,
                    mention_author=False,
                    **kwargs,
                )
            except discord.HTTPException:
                pass
        return await message.channel.send(text, **kwargs)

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
        if bot_user and getattr(message, "author", None) != bot_user:
            return
        if self._is_author_of_repost(getattr(message, "content", ""), payload.user_id):
            await self._safe_delete(message)


async def setup(bot):
    await bot.add_cog(URLFilter(bot))
