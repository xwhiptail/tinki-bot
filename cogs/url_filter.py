import asyncio

import discord
from discord.ext import commands

from config import (
    TWITTER_COM_PATTERN, X_COM_PATTERN, INSTAGRAM_COM_PATTERN,
    TIKTOK_COM_PATTERN, REDDIT_COM_PATTERN, TWITCH_CLIP_PATTERN,
)
from utils.url_rewriter import rewrite_social_urls

_SOCIAL_PATTERNS = [
    TWITTER_COM_PATTERN,
    X_COM_PATTERN,
    INSTAGRAM_COM_PATTERN,
    TIKTOK_COM_PATTERN,
    REDDIT_COM_PATTERN,
]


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

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot:
            return

        original_deleted = False

        # Social URL rewrites
        if any(p.search(message.content) for p in _SOCIAL_PATTERNS):
            rewritten = rewrite_social_urls(message.content)
            if rewritten != message.content:
                await message.channel.send(
                    f"{message.author.mention} originally posted: {rewritten}",
                    silent=True,
                )
                original_deleted = await self._safe_delete(message)

        # Twitch clip embed fix
        clip_match = TWITCH_CLIP_PATTERN.search(message.content)
        if clip_match:
            if any(embed.type == 'video' for embed in message.embeds):
                return
            base_url = clip_match.group(1)
            embedded = False
            for suffix in ['#', '?a', '?b', '?c', '?d', '?e']:
                sent = await message.channel.send(
                    f"{message.author.mention} originally posted: {base_url}{suffix}"
                )
                await asyncio.sleep(3)
                try:
                    sent = await message.channel.fetch_message(sent.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    break
                if any(embed.type == 'video' for embed in sent.embeds):
                    embedded = True
                    break
                await self._safe_delete(sent)
            if embedded and not original_deleted:
                await self._safe_delete(message)


async def setup(bot):
    await bot.add_cog(URLFilter(bot))
