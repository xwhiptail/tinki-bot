import asyncio
import io
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass

import aiohttp
import discord
from discord.ext import commands, menus
from utils.runtime_bootstrap import prepare_fuzzywuzzy_runtime

prepare_fuzzywuzzy_runtime()
from fuzzywuzzy import process
from PIL import Image, ImageDraw, ImageSequence

from config import (
    CHANNEL_BOT_TEST,
    CHANNEL_MUSE,
    EMOTE_VAULT_DIR,
    EMOTE_VAULT_FILE,
    GIF_CACHE_DIR,
    GIF_CACHE_FILE,
    GRINDING_STATE_FILE,
    MEDIA_BACKFILL_FILE,
    STICKER_SPINNY,
    USER_WHIPTAIL_ID,
    user_matches,
)
from utils.atomic_json import write_json_atomic
from utils.emote_vault import (
    EmoteVault,
    clean_emote_display_name,
    discord_emoji_cdn_url,
    download_emote_bytes,
    extract_custom_emojis,
    normalize_emote_key,
)
from utils.gif_cache import (
    FrequentGifCache,
    canonicalize_gif_url,
    extract_gifs_from_message,
    resolve_direct_gif_url,
)

EMOTE_SUGGESTION_DISMISS_EMOJI = "\u274c"
EMOTE_BROWSER_SAVE_EMOJI = "\U0001f4be"
EMOTE_BROWSER_MORE_EMOJI = "\U0001f4c4"
EMOTE_BROWSER_CANCEL_EMOJI = "\u274c"
NUMBER_REACTION_EMOJIS = ("1\ufe0f\u20e3", "2\ufe0f\u20e3", "3\ufe0f\u20e3", "4\ufe0f\u20e3", "5\ufe0f\u20e3")
HTTP_TIMEOUT_SECONDS = 10
EMOTE_BROWSER_COLOR = 0x55A7F7
EMOTE_BROWSER_PAGE_SIZE = 10
EMOTE_BROWSER_ANIMATED_MAX_BYTES = 7_500_000
EMOTE_BROWSER_ANIMATED_MAX_FRAMES = 24
EMOTE_BROWSER_ANIMATED_FALLBACK_NOTICE = "Animated preview unavailable; showing static grid."
# Discord custom emoji names are 2-32 chars of letters, digits, and underscores.
DOLLAR_EMOTE_NAME_PATTERN = re.compile(r"^\w{2,32}$", re.ASCII)
# Standalone `:emotename:` or `:emotename: 3` sent as plain text when user lacks Nitro.
COLON_EMOTE_CALL_PATTERN = re.compile(r"^:([A-Za-z0-9_]{2,32}):(?:\s+(\d+))?$")
# Money amounts like $250, $10k, $1,000, $4.99 should never trigger emote lookups.
DOLLAR_AMOUNT_PATTERN = re.compile(r"^\d+(?:[.,]\d+)*[kmb]?$", re.IGNORECASE)
DIRECT_IMAGE_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)


def parse_dollar_emote_name(content):
    """Return the emote name for a `$name` message, or None if it is not an emote command."""
    if not content.startswith('$'):
        return None
    parts = content[1:].split()
    if not parts or content[1].isspace():
        return None
    name = parts[0]
    if DOLLAR_AMOUNT_PATTERN.match(name) or not DOLLAR_EMOTE_NAME_PATTERN.match(name):
        return None
    return name


def parse_colon_emote_call(content):
    """Return `(name, repeat_times)` for standalone `:name:` or `:name: N`, else None."""
    if not content:
        return None
    match = COLON_EMOTE_CALL_PATTERN.match(content.strip())
    if not match:
        return None
    name = match.group(1)
    repeat_raw = match.group(2)
    repeat_times = int(repeat_raw) if repeat_raw else 1
    return name, repeat_times


SEVENTV_GQL_ENDPOINT = "https://7tv.io/v3/gql"
SEVENTV_SEARCH_QUERY = (
    "query SearchEmotes($query: String!, $page: Int, $sort: Sort, $limit: Int, $filter: EmoteSearchFilter) {\n"
    " emotes(query: $query, page: $page, sort: $sort, limit: $limit, filter: $filter) {\n"
    "  items {\n"
    "   id\n"
    "   name\n"
    "   owner {\n"
    "    username\n"
    "   }\n"
    "   host {\n"
    "    url\n"
    "   }\n"
    "  }\n"
    " }\n"
    "}"
)


@dataclass
class SevenTvEmoteResult:
    id: str
    name: str
    host_url: str
    owner_username: str = ""


@dataclass
class SevenTvPreviewMedia:
    frames: list
    durations: list
    animated: bool


@dataclass
class SevenTvBrowserPreview:
    file: discord.File = None
    notice: str = None


async def _get_user_id_from_username(guild, username):
    user = discord.utils.get(guild.members, name=username)
    return str(user.id) if user else None


class EmoteListSource(menus.ListPageSource):
    async def format_page(self, menu, items):
        embed = discord.Embed(title="Available Emotes", description='\n'.join(items), color=0x55a7f7)
        embed.set_footer(text=f"Page {menu.current_page + 1}/{self.get_max_pages()}")
        return embed


class EmotesMenu(menus.MenuPages):
    pass


class SevenTvPreviewButton(discord.ui.Button):
    def __init__(self, browser, index: int):
        self.browser = browser
        self.preview_index = index
        row = 0 if index < 5 else 1
        super().__init__(label=str(index + 1), style=discord.ButtonStyle.secondary, row=row)

    async def callback(self, interaction: discord.Interaction):
        await self.browser.handle_selection(interaction, self.preview_index)


class SevenTvSizeButton(discord.ui.Button):
    def __init__(self, browser, size_value: int):
        self.browser = browser
        self.size_value = size_value
        super().__init__(label=f"{size_value}x", style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction: discord.Interaction):
        await self.browser.handle_size_selection(interaction, self.size_value)


class SevenTvEmoteBrowserView(discord.ui.View):
    def __init__(self, cog, ctx, emote_name: str, size: int, session, emotes, exact_match: bool):
        super().__init__(timeout=60)
        self.cog = cog
        self.ctx = ctx
        self.owner_id = ctx.author.id
        self.emote_name = emote_name
        self.size = size
        self.session = session
        self.emotes = list(emotes)
        self.page = 1
        self.exact_match = exact_match
        self.ext_cache = {}
        self.message = None
        self._closed = False
        self.selected_index = 0
        self.preview_buttons = [SevenTvPreviewButton(self, index) for index in range(EMOTE_BROWSER_PAGE_SIZE)]
        for button in self.preview_buttons:
            self.add_item(button)
        self.size_buttons = [SevenTvSizeButton(self, size_value) for size_value in (1, 2, 3, 4)]
        for button in self.size_buttons:
            self.add_item(button)
        self._refresh_preview_buttons()
        self._refresh_size_buttons()

    async def start(self):
        preview = await self.cog._build_7tv_browser_preview(self.session, self.emotes, self.selected_index)
        send_kwargs = {
            "embed": self.build_embed(preview),
            "view": self,
        }
        if preview.file is not None:
            send_kwargs["file"] = preview.file
        self.message = await self.ctx.send(**send_kwargs)

    def build_embed(self, preview: SevenTvBrowserPreview = None):
        return self.cog._build_7tv_browser_embed(
            self.emote_name,
            self.size,
            self.emotes,
            self.page,
            self.exact_match,
            selected_index=self.selected_index,
            preview_attachment_name=preview.file.filename if preview and preview.file is not None else None,
            preview_notice=preview.notice if preview is not None else None,
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("This emote picker belongs to someone else.", ephemeral=True)
            return False
        return True

    async def handle_selection(self, interaction: discord.Interaction, index: int):
        self.selected_index = max(0, min(index, len(self.emotes) - 1))
        self._refresh_preview_buttons()
        await self._edit_with_preview(interaction)

    async def handle_size_selection(self, interaction: discord.Interaction, size_value: int):
        self.size = size_value
        self._refresh_size_buttons()
        await self._edit_with_preview(interaction)

    def _refresh_preview_buttons(self):
        for index, button in enumerate(self.preview_buttons):
            if index < len(self.emotes):
                button.disabled = False
                button.label = str(index + 1)
                button.style = (
                    discord.ButtonStyle.primary
                    if index == self.selected_index
                    else discord.ButtonStyle.secondary
                )
            else:
                button.disabled = True
                button.label = "-"
                button.style = discord.ButtonStyle.secondary

    def _refresh_size_buttons(self):
        for button in self.size_buttons:
            button.style = (
                discord.ButtonStyle.primary
                if button.size_value == self.size
                else discord.ButtonStyle.secondary
            )

    async def _edit_with_preview(self, interaction: discord.Interaction):
        preview = await self.cog._build_7tv_browser_preview(self.session, self.emotes, self.selected_index)
        await interaction.response.edit_message(
            embed=self.build_embed(preview),
            view=self,
            attachments=[preview.file] if preview.file is not None else [],
        )

    @discord.ui.button(label="Send", emoji="\u2705", style=discord.ButtonStyle.success, row=2)
    async def send_selected(self, interaction: discord.Interaction, button: discord.ui.Button):
        chosen = self.emotes[self.selected_index]
        url = await self.cog._resolve_7tv_media_url(self.session, chosen, self.size, self.ext_cache)
        await interaction.response.defer()
        await self.ctx.send(url)
        self.cog._schedule_7tv_auto_cache(chosen, url)
        await self._finish()

    @discord.ui.button(label="Save", emoji=EMOTE_BROWSER_SAVE_EMOJI, style=discord.ButtonStyle.secondary, row=2)
    async def save_selected(self, interaction: discord.Interaction, button: discord.ui.Button):
        chosen = self.emotes[self.selected_index]
        safe_name = clean_emote_display_name(chosen.name) or clean_emote_display_name(self.emote_name)
        if not safe_name:
            await interaction.response.send_message(
                "Couldn't derive a valid vault name for this emote; use `!saveemote <name> <url>`.",
                ephemeral=True,
            )
            return
        url = await self.cog._resolve_7tv_media_url(self.session, chosen, 2, self.ext_cache)
        entry = await self.cog.vault.save_emote(
            safe_name,
            url=url,
            source="7tv",
            overwrite=True,
            session=self.session,
        )
        if entry:
            await interaction.response.send_message(
                f"Saved `:{entry['name']}:` to the Emote Vault! Call it with `${entry['name']}` or `:{entry['name']}:`.",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message("Failed to download emote into the vault.", ephemeral=True)

    @discord.ui.button(label="More", emoji=EMOTE_BROWSER_MORE_EMOJI, style=discord.ButtonStyle.secondary, row=2)
    async def more(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            next_page = self.page + 1
            new_emotes = await self.cog._search_7tv_page(
                self.session,
                self.emote_name,
                next_page,
                exact_match=self.exact_match,
            )
            if new_emotes:
                self.page = next_page
                self.emotes = list(new_emotes)
                self.selected_index = 0
            else:
                self.page = 1
                first_page = await self.cog._search_7tv_page(
                    self.session,
                    self.emote_name,
                    1,
                    exact_match=self.exact_match,
                )
                if first_page:
                    self.emotes = list(first_page)
                    self.selected_index = 0
            self._refresh_preview_buttons()
            await self._edit_with_preview(interaction)
        except Exception as exc:
            await interaction.response.send_message(f"Search failed: {exc}", ephemeral=True)

    @discord.ui.button(label="Cancel", emoji=EMOTE_BROWSER_CANCEL_EMOJI, style=discord.ButtonStyle.danger, row=2)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await self._finish(delete_command=True)

    async def on_timeout(self):
        await self._finish(delete_command=True)

    async def _finish(self, delete_command: bool = False):
        if self._closed:
            return
        self._closed = True
        self.stop()
        try:
            if self.message is not None:
                await self.message.delete()
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass
        if delete_command:
            try:
                await self.ctx.message.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException, AttributeError):
                pass
        await self._close_clients()

    async def _close_clients(self):
        await self.session.close()


class Emotes(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.sticker_users = self._load_grinding_state()
        self.vault = EmoteVault(EMOTE_VAULT_FILE, EMOTE_VAULT_DIR)
        self.gif_cache = FrequentGifCache(GIF_CACHE_FILE, GIF_CACHE_DIR)
        self._vault_sync_lock = asyncio.Lock()
        self._initial_sync_scheduled = False

    def _load_grinding_state(self) -> dict:
        try:
            with open(GRINDING_STATE_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_grinding_state(self):
        write_json_atomic(GRINDING_STATE_FILE, self.sticker_users)

    def _backfill_completed(self) -> bool:
        try:
            with open(MEDIA_BACKFILL_FILE, "r", encoding="utf-8") as f:
                return bool(json.load(f).get("completed"))
        except (FileNotFoundError, ValueError, OSError):
            return False

    def _mark_backfill_completed(self, stats: dict) -> None:
        write_json_atomic(MEDIA_BACKFILL_FILE, {"completed": True, **stats}, indent=2)

    async def _startup_media_sync(self) -> None:
        try:
            await self.sync_guild_emotes_to_vault()
            if not self._backfill_completed():
                stats = await self.backfill_server_media(per_channel_limit=400)
                self._mark_backfill_completed(stats)
                logging.info("Initial server media backfill completed: %s", stats)
        except Exception:
            logging.warning("Startup media sync encountered an error", exc_info=True)

    @commands.Cog.listener()
    async def on_ready(self):
        if not self._initial_sync_scheduled:
            self._initial_sync_scheduled = True
            asyncio.create_task(self._startup_media_sync())

    def _schedule_7tv_auto_cache(self, chosen, media_url: str) -> None:
        raw_name = getattr(chosen, "name", None)
        safe_name = clean_emote_display_name(raw_name) if isinstance(raw_name, str) else None
        if not safe_name or not isinstance(media_url, str) or not media_url.startswith("https://"):
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        asyncio.create_task(
            self.vault.save_emote(
                safe_name,
                url=media_url,
                source="7tv",
                overwrite=False,
                increment_use=1,
            )
        )

    async def sync_guild_emotes_to_vault(self) -> tuple[int, int, int]:
        """Archive all guild emojis (both active and boost-locked) into the persistent vault."""
        async with self._vault_sync_lock:
            added = 0
            locked_seen = 0
            timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                for guild in getattr(self.bot, "guilds", ()):
                    for emoji in getattr(guild, "emojis", ()):
                        name = getattr(emoji, "name", "")
                        emoji_id = getattr(emoji, "id", None)
                        if not name or emoji_id is None:
                            continue
                        is_available = bool(getattr(emoji, "available", True))
                        if not is_available:
                            locked_seen += 1
                        if self.vault.has_cached_file(name):
                            continue
                        animated = bool(getattr(emoji, "animated", False))
                        url = discord_emoji_cdn_url(str(emoji_id), animated)
                        try:
                            saved = await self.vault.save_emote(
                                name,
                                url=url,
                                emoji_id=str(emoji_id),
                                animated=animated,
                                source="guild",
                                overwrite=True,
                                session=session,
                            )
                            if saved:
                                added += 1
                        except Exception:
                            logging.warning("Skipping guild emoji '%s' during vault sync", name, exc_info=True)
            return added, locked_seen, len(self.vault)

    async def _harvest_custom_emojis_from_text(self, text: str) -> int:
        """Passively archive custom Discord emojis used in chat and update usage counters."""
        tokens = extract_custom_emojis(text)
        if not tokens:
            return 0
        saved_count = 0
        need_download = []
        for animated, name, emoji_id in tokens:
            if self.vault.has_cached_file(name):
                self.vault.record_use(name, 1)
            else:
                need_download.append((animated, name, emoji_id))
        if not need_download:
            return 0
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for animated, name, emoji_id in need_download:
                url = discord_emoji_cdn_url(emoji_id, animated)
                saved = await self.vault.save_emote(
                    name,
                    url=url,
                    emoji_id=emoji_id,
                    animated=animated,
                    source="nitro",
                    overwrite=False,
                    increment_use=1,
                    session=session,
                )
                if saved:
                    saved_count += 1
        return saved_count

    @staticmethod
    def _extract_image_stickers(message) -> list[tuple[str, str]]:
        stickers = getattr(message, "stickers", None)
        if not isinstance(stickers, (list, tuple)):
            return []
        results = []
        for sticker in stickers:
            name = clean_emote_display_name(getattr(sticker, "name", "") or "")
            url = getattr(sticker, "url", "")
            fmt = str(getattr(sticker, "format", "")).lower()
            if not name or not isinstance(url, str) or not url.startswith(("http://", "https://")):
                continue
            # Exclude Lottie vector JSON stickers which aren't raster images
            if "lottie" in fmt or url.lower().endswith(".json"):
                continue
            results.append((name, url))
        return results

    async def _harvest_stickers(self, stickers: list[tuple[str, str]]) -> int:
        saved_count = 0
        need_download = []
        for name, url in stickers:
            if self.vault.has_cached_file(name):
                self.vault.record_use(name, 1)
            else:
                need_download.append((name, url))
        if not need_download:
            return 0
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for name, url in need_download:
                saved = await self.vault.save_emote(
                    name,
                    url=url,
                    source="sticker",
                    overwrite=False,
                    increment_use=1,
                    session=session,
                )
                if saved:
                    saved_count += 1
        return saved_count

    async def _harvest_gifs(self, candidates: list[dict]) -> int:
        if not candidates:
            return 0
        promoted = 0
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for cand in candidates:
                entry = await self.gif_cache.record_gif_candidate(cand, count=1, session=session)
                if self.gif_cache.is_frequent(entry):
                    promoted += 1
        return promoted

    async def backfill_server_media(self, per_channel_limit: int = 400) -> dict:
        """Scan recent channel history across readable server channels to cache used emotes, reactions, and frequent GIFs."""
        per_channel_limit = max(10, min(int(per_channel_limit), 1500))
        emote_counts: dict[str, tuple[bool, str, str, int]] = {}
        gif_counts: dict[str, tuple[dict, int]] = {}
        channels_scanned = 0
        messages_scanned = 0

        for guild in getattr(self.bot, "guilds", ()):
            me = getattr(guild, "me", None)
            for channel in getattr(guild, "text_channels", ()):
                if getattr(channel, "name", None) in {CHANNEL_MUSE, CHANNEL_BOT_TEST}:
                    continue
                if me is not None and hasattr(channel, "permissions_for"):
                    perms = channel.permissions_for(me)
                    if not (perms.view_channel and perms.read_message_history):
                        continue
                try:
                    async for msg in channel.history(limit=per_channel_limit):
                        messages_scanned += 1
                        if getattr(msg.author, "bot", False):
                            continue
                        text = getattr(msg, "content", "") or ""
                        if not text.startswith(("!", "$")):
                            for animated, name, emoji_id in extract_custom_emojis(text):
                                key = name.lower()
                                prev = emote_counts.get(key)
                                emote_counts[key] = (animated, name, emoji_id, (prev[3] if prev else 0) + 1)
                            for cand in extract_gifs_from_message(msg):
                                prev_gif = gif_counts.get(cand["id"])
                                gif_counts[cand["id"]] = (cand, (prev_gif[1] if prev_gif else 0) + 1)
                        # Custom emoji reactions on historical messages
                        for reaction in getattr(msg, "reactions", None) or ():
                            r_emoji = getattr(reaction, "emoji", None)
                            r_id = getattr(r_emoji, "id", None)
                            r_name = getattr(r_emoji, "name", "")
                            if r_id and r_name and clean_emote_display_name(r_name):
                                key = r_name.lower()
                                r_anim = bool(getattr(r_emoji, "animated", False))
                                r_count = max(1, int(getattr(reaction, "count", 1)))
                                prev = emote_counts.get(key)
                                emote_counts[key] = (r_anim, r_name, str(r_id), (prev[3] if prev else 0) + r_count)
                    channels_scanned += 1
                    await asyncio.sleep(0.2)
                except (discord.Forbidden, discord.HTTPException):
                    continue

        emotes_cached = 0
        gifs_frequent = 0
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for animated, name, emoji_id, count in emote_counts.values():
                already_had = self.vault.has_cached_file(name)
                saved = await self.vault.save_emote(
                    name,
                    url=discord_emoji_cdn_url(emoji_id, animated),
                    emoji_id=emoji_id,
                    animated=animated,
                    source="history",
                    overwrite=False,
                    increment_use=count,
                    session=session,
                )
                if saved and not already_had:
                    emotes_cached += 1

            for cand, count in gif_counts.values():
                entry = await self.gif_cache.record_gif_candidate(
                    cand,
                    count=count,
                    save=False,
                    session=session,
                )
                if self.gif_cache.is_frequent(entry):
                    gifs_frequent += 1
            if gif_counts:
                self.gif_cache.save()

        return {
            "channels_scanned": channels_scanned,
            "messages_scanned": messages_scanned,
            "emotes_newly_cached": emotes_cached,
            "total_vault_emotes": len(self.vault),
            "frequent_gifs": len(self.gif_cache.frequent_entries()),
        }

    def _parse_emote_size(self, raw_size):
        if raw_size is None:
            return 2
        normalized = str(raw_size).strip().lower()
        if normalized.endswith("x"):
            normalized = normalized[:-1]
        if normalized not in {"1", "2", "3", "4"}:
            return None
        return int(normalized)

    def _preview_7tv_url(self, emote: SevenTvEmoteResult) -> str:
        return f"https:{emote.host_url}/2x.webp"

    def _dedupe_7tv_results(self, emotes):
        seen = set()
        unique = []
        for emote in emotes:
            key = (emote.id, emote.host_url)
            if key in seen:
                continue
            seen.add(key)
            unique.append(emote)
        return unique

    def _display_owner(self, emote: SevenTvEmoteResult) -> str:
        return getattr(emote, "owner_username", "") or "unknown owner"

    def _build_7tv_browser_embed(
        self,
        emote_name: str,
        size: int,
        emotes,
        page: int,
        exact_match: bool,
        *,
        selected_index: int = 0,
        has_preview_grid: bool = False,
        preview_attachment_name=None,
        preview_notice=None,
    ) -> discord.Embed:
        match_mode = "exact" if exact_match else "fuzzy"
        safe_selected_index = max(0, min(selected_index, len(emotes) - 1)) if emotes else 0
        embed = discord.Embed(
            title=f"7TV results for `{emote_name}`",
            description=None if emotes else "No results found.",
            color=EMOTE_BROWSER_COLOR,
        )
        if emotes:
            selected_emote = emotes[safe_selected_index]
            embed.add_field(
                name="Selected",
                value=f"**{selected_emote.name}** by `{self._display_owner(selected_emote)}`",
                inline=False,
            )
            if preview_attachment_name:
                embed.set_image(url=f"attachment://{preview_attachment_name}")
            elif has_preview_grid:
                embed.set_image(url="attachment://7tv-page.png")
            else:
                embed.set_image(url=self._preview_7tv_url(selected_emote))
        footer = f"Page {page} - {match_mode} search - click a number to preview, Send to post at {size}x"
        if preview_notice:
            footer = f"{footer} - {preview_notice}"
        embed.set_footer(text=footer)
        return embed

    async def _fetch_7tv_preview_media(self, session: aiohttp.ClientSession, emote: SevenTvEmoteResult):
        try:
            async with session.get(self._preview_7tv_url(emote)) as resp:
                if resp.status != 200:
                    return None
                image = Image.open(io.BytesIO(await resp.read()))
                is_animated = bool(getattr(image, "is_animated", False) and getattr(image, "n_frames", 1) > 1)
                frames = []
                durations = []
                frame_limit = min(getattr(image, "n_frames", 1), EMOTE_BROWSER_ANIMATED_MAX_FRAMES)
                for frame in ImageSequence.Iterator(image):
                    rgba_frame = frame.convert("RGBA")
                    rgba_frame.thumbnail((88, 88))
                    frames.append(rgba_frame.copy())
                    durations.append(max(40, int(frame.info.get("duration") or image.info.get("duration") or 100)))
                    if len(frames) >= frame_limit:
                        break
                if not frames:
                    fallback_frame = image.convert("RGBA")
                    fallback_frame.thumbnail((88, 88))
                    frames.append(fallback_frame)
                    durations.append(100)
                return SevenTvPreviewMedia(frames=frames, durations=durations, animated=is_animated and len(frames) > 1)
        except Exception:
            return None

    def _browser_grid_dimensions(self, emotes):
        cols = 5
        rows = max(1, (len(emotes) + cols - 1) // cols)
        tile_size = 96
        gap = 8
        label_height = 18
        width = cols * tile_size + (cols + 1) * gap
        height = rows * (tile_size + label_height) + (rows + 1) * gap
        return cols, rows, tile_size, gap, label_height, width, height

    def _render_7tv_browser_frame(self, previews, selected_index: int, frame_index: int = 0):
        cols, rows, tile_size, gap, label_height, width, height = self._browser_grid_dimensions(previews)
        canvas = Image.new("RGBA", (width, height), (24, 26, 37, 255))
        draw = ImageDraw.Draw(canvas)
        for index, preview in enumerate(previews):
            col = index % cols
            row = index // cols
            x = gap + col * (tile_size + gap)
            y = gap + row * (tile_size + label_height + gap)
            draw.rounded_rectangle(
                (x, y, x + tile_size, y + tile_size),
                radius=10,
                fill=(40, 44, 61, 255),
                outline=(79, 172, 254, 255) if index == selected_index else (85, 88, 108, 255),
                width=3 if index == selected_index else 1,
            )
            if preview is not None and preview.frames:
                frame = preview.frames[frame_index % len(preview.frames)] if preview.animated else preview.frames[0]
                px = x + (tile_size - frame.width) // 2
                py = y + (tile_size - frame.height) // 2
                canvas.alpha_composite(frame, (px, py))
            draw.text((x + 6, y + tile_size + 2), str(index + 1), fill=(255, 255, 255, 255))
        return canvas

    def _build_static_7tv_browser_file(self, previews, selected_index: int):
        output = io.BytesIO()
        self._render_7tv_browser_frame(previews, selected_index).save(output, format="PNG")
        output.seek(0)
        return discord.File(output, filename="7tv-page.png")

    def _build_animated_7tv_browser_file(self, previews, selected_index: int):
        frame_count = max(len(preview.frames) for preview in previews if preview is not None)
        if frame_count <= 1:
            return None
        rendered_frames = [self._render_7tv_browser_frame(previews, selected_index, frame_index) for frame_index in range(frame_count)]
        durations = []
        animated_previews = [preview for preview in previews if preview is not None and preview.animated]
        for frame_index in range(frame_count):
            frame_durations = [preview.durations[frame_index % len(preview.durations)] for preview in animated_previews]
            durations.append(max(frame_durations) if frame_durations else 100)
        output = io.BytesIO()
        rendered_frames[0].save(
            output,
            format="GIF",
            save_all=True,
            append_images=rendered_frames[1:],
            duration=durations,
            loop=0,
            disposal=2,
        )
        if output.tell() > EMOTE_BROWSER_ANIMATED_MAX_BYTES:
            raise ValueError("animated preview exceeds size budget")
        output.seek(0)
        return discord.File(output, filename="7tv-page.gif")

    async def _build_7tv_browser_preview(self, session: aiohttp.ClientSession, emotes, selected_index: int):
        if not emotes:
            return SevenTvBrowserPreview()

        previews = await asyncio.gather(*(self._fetch_7tv_preview_media(session, emote) for emote in emotes))
        if any(preview is not None and preview.animated for preview in previews):
            try:
                animated_file = self._build_animated_7tv_browser_file(previews, selected_index)
                if animated_file is not None:
                    return SevenTvBrowserPreview(file=animated_file)
            except Exception:
                logging.warning("Animated 7TV preview failed; using static preview", exc_info=True)
            return SevenTvBrowserPreview(
                file=self._build_static_7tv_browser_file(previews, selected_index),
                notice=EMOTE_BROWSER_ANIMATED_FALLBACK_NOTICE,
            )
        return SevenTvBrowserPreview(file=self._build_static_7tv_browser_file(previews, selected_index))

    async def _build_7tv_browser_file(self, session: aiohttp.ClientSession, emotes, selected_index: int):
        preview = await self._build_7tv_browser_preview(session, emotes, selected_index)
        return preview.file

    async def _search_7tv_page(
        self,
        session: aiohttp.ClientSession,
        searchterm: str,
        page: int,
        *,
        exact_match: bool,
        limit: int = EMOTE_BROWSER_PAGE_SIZE,
        max_retries: int = 3,
        backoff: int = 1,
    ):
        payload = {
            "operationName": "SearchEmotes",
            "variables": {
                "query": searchterm,
                "limit": limit,
                "page": page,
                "sort": {
                    "value": "popularity",
                    "order": "DESCENDING",
                },
                "filter": {
                    "category": "TOP",
                    "exact_match": exact_match,
                    "case_sensitive": False,
                    "ignore_tags": False,
                    "zero_width": False,
                    "animated": False,
                    "aspect_ratio": "",
                },
            },
            "query": SEVENTV_SEARCH_QUERY,
        }
        headers = {"Content-Type": "application/json"}

        for attempt in range(max_retries + 1):
            try:
                async with session.post(SEVENTV_GQL_ENDPOINT, json=payload, headers=headers) as response:
                    response.raise_for_status()
                    response_data = await response.json()
                if response_data.get("errors"):
                    raise RuntimeError(response_data["errors"][0].get("message", "unknown 7TV error"))
                items = response_data.get("data", {}).get("emotes", {}).get("items", [])
                return self._dedupe_7tv_results([
                    SevenTvEmoteResult(
                        id=item.get("id", ""),
                        name=item.get("name", ""),
                        owner_username=item.get("owner", {}).get("username", ""),
                        host_url=item.get("host", {}).get("url", ""),
                    )
                    for item in items
                    if item.get("host", {}).get("url")
                ])
            except Exception as exc:
                retriable = any(
                    marker in str(exc)
                    for marker in ("429", "Rate Limit", "Server disconnected", "502", "503", "504")
                )
                if retriable and attempt < max_retries:
                    await asyncio.sleep(backoff * (2 ** attempt))
                    continue
                raise

    async def _detect_7tv_ext(self, session: aiohttp.ClientSession, emote: SevenTvEmoteResult, ext_cache: dict) -> str:
        if emote.host_url in ext_cache:
            return ext_cache[emote.host_url]
        try:
            async with session.get(self._preview_7tv_url(emote)) as resp:
                if resp.status == 200:
                    img = Image.open(io.BytesIO(await resp.read()))
                    ext = "gif" if getattr(img, "is_animated", False) and img.n_frames > 1 else "png"
                    ext_cache[emote.host_url] = ext
                    return ext
        except Exception:
            logging.debug("7TV preview type check failed for %s", emote.host_url, exc_info=True)
        ext_cache[emote.host_url] = "png"
        return "png"

    async def _resolve_7tv_media_url(
        self,
        session: aiohttp.ClientSession,
        emote: SevenTvEmoteResult,
        size: int,
        ext_cache: dict,
    ) -> str:
        ext = await self._detect_7tv_ext(session, emote, ext_cache)
        return f"https:{emote.host_url}/{size}x.{ext}"

    @commands.command(name='spinny')
    async def spinny_activate(self, ctx, user: discord.Member):
        self.sticker_users[str(user.id)] = True
        self._save_grinding_state()
        await ctx.send(f"Grinding activated for {user.mention}!", silent=True)

    @commands.command(name='stopspinny')
    async def spinny_deactivate(self, ctx, *, target: str):
        target = target.strip()
        if target.startswith('<@') and target.endswith('>'):
            user_id = target.strip('<@!>')
        else:
            user_id = await _get_user_id_from_username(ctx.guild, target)
        if user_id and user_id in self.sticker_users:
            self.sticker_users.pop(user_id, None)
            self._save_grinding_state()
            await ctx.send("Grinding deactivated.", silent=True)
        else:
            await ctx.send("Could not find the user you mentioned.")

    @commands.command(name='silentspinny')
    async def silent_spinny(self, ctx, target: str):
        if not user_matches(ctx.author, USER_WHIPTAIL_ID, 'whiptail'):
            await ctx.send("You do not have permission to use this command.")
            return
        user_id = await _get_user_id_from_username(ctx.guild, target)
        if user_id:
            self.sticker_users[user_id] = True
            self._save_grinding_state()
            await ctx.send(f"Grinding activated for {target}!", silent=True)
        else:
            await ctx.send("Could not find the user you mentioned.")

    def _find_guild_emoji(self, guild_emojis, name: str, *, available_only: bool = True):
        if not guild_emojis:
            return None
        candidates = [
            e for e in guild_emojis
            if (not available_only) or getattr(e, "available", True)
        ]
        exact = discord.utils.get(candidates, name=name)
        if exact is not None:
            return exact
        lowered = name.lower()
        return discord.utils.find(lambda e: getattr(e, "name", "").lower() == lowered, candidates)

    def _find_locked_emoji(self, current_guild, name: str):
        pools = []
        if current_guild is not None:
            pools.extend(getattr(current_guild, "emojis", ()))
        for guild in getattr(self.bot, "guilds", ()):
            pools.extend(getattr(guild, "emojis", ()))
        locked = [e for e in pools if getattr(e, "available", True) is False]
        return self._find_guild_emoji(locked, name, available_only=False)

    async def _send_vault_entry(self, channel, entry: dict, repeat_times: int) -> bool:
        file_obj = await self.vault.build_discord_file(entry, repeat_times=repeat_times)
        if file_obj is not None:
            await channel.send(file=file_obj, silent=True)
            return True
        if entry.get("url"):
            await channel.send(entry["url"], silent=True)
            return True
        return False

    async def _try_7tv_exact_fallback(self, channel, emote_name: str, repeat_times: int) -> bool:
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                emotes = await self._search_7tv_page(session, emote_name, 1, exact_match=True, limit=5)
                if not emotes:
                    return False
                chosen = next((e for e in emotes if e.name == emote_name), None) or next(
                    (e for e in emotes if e.name.lower() == emote_name.lower()), emotes[0]
                )
                url = await self._resolve_7tv_media_url(session, chosen, 2, {})
                safe_7tv_name = clean_emote_display_name(chosen.name) or emote_name
                if repeat_times > 1:
                    saved = await self.vault.save_emote(
                        safe_7tv_name,
                        url=url,
                        source="7tv",
                        overwrite=False,
                        increment_use=1,
                        session=session,
                    )
                    if saved and await self._send_vault_entry(channel, saved, repeat_times):
                        return True
                else:
                    self._schedule_7tv_auto_cache(chosen, url)
                await channel.send(url, silent=True)
                return True
        except Exception:
            logging.debug("7TV fallback lookup failed for %s", emote_name, exc_info=True)
            return False

    async def _resolve_and_send_emote(self, message, emote_name: str, repeat_times: int) -> bool:
        """Resolve an emote across active server -> Emote Vault -> boost-locked -> 7TV exact match."""
        guild_emojis = getattr(message.guild, "emojis", ()) if message.guild else ()
        emote = self._find_guild_emoji(guild_emojis, emote_name, available_only=True)
        if emote:
            await message.channel.send((str(emote) * repeat_times)[:2000], silent=True)
            return True

        all_available = [e for guild in self.bot.guilds for e in guild.emojis if getattr(e, "available", True)]
        emote = self._find_guild_emoji(all_available, emote_name, available_only=True)
        if emote:
            await message.channel.send((str(emote) * repeat_times)[:2000], silent=True)
            return True

        # Saved / archived / post-Nitro vault emote
        vault_entry = self.vault.get(emote_name)
        if vault_entry and await self._send_vault_entry(message.channel, vault_entry, repeat_times):
            self.vault.record_use(emote_name, 1)
            return True

        # Server emoji locked after losing Nitro Server Boosts (`available == False`)
        locked_emote = self._find_locked_emoji(message.guild, emote_name)
        if locked_emote is not None:
            emoji_id = str(getattr(locked_emote, "id", ""))
            animated = bool(getattr(locked_emote, "animated", False))
            url = str(getattr(locked_emote, "url", "") or discord_emoji_cdn_url(emoji_id, animated))
            saved = await self.vault.save_emote(
                locked_emote.name,
                url=url,
                emoji_id=emoji_id,
                animated=animated,
                source="guild",
                overwrite=False,
                increment_use=1,
            )
            if saved and await self._send_vault_entry(message.channel, saved, repeat_times):
                return True
            if url:
                await message.channel.send(url, silent=True)
                return True

        # Pinned / Frequent GIF shortcut alias (`$cinema`, `$cat_vibing`, etc.)
        gif_entry = self.gif_cache.get_by_alias(emote_name)
        if gif_entry and await self.gif_cache.send_entry(message.channel, gif_entry, silent=True):
            return True

        # Exact-name 7TV emote fallback
        if await self._try_7tv_exact_fallback(message.channel, emote_name, repeat_times):
            return True

        return False

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        """Auto-cache any custom Discord emoji used as a reaction (great for external Nitro emotes)."""
        bot_user = getattr(self.bot, "user", None)
        if bot_user and payload.user_id == getattr(bot_user, "id", None):
            return
        if getattr(payload, "member", None) and getattr(payload.member, "bot", False):
            return
        emoji = getattr(payload, "emoji", None)
        emoji_id = getattr(emoji, "id", None)
        name = getattr(emoji, "name", "")
        if not emoji_id or not name or not clean_emote_display_name(name):
            return
        animated = bool(getattr(emoji, "animated", False))
        if self.vault.has_cached_file(name):
            self.vault.record_use(name, 1)
            return
        await self.vault.save_emote(
            name,
            url=discord_emoji_cdn_url(str(emoji_id), animated),
            emoji_id=str(emoji_id),
            animated=animated,
            source="reaction",
            overwrite=False,
            increment_use=1,
        )

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if getattr(after.author, "bot", False):
            return
        if getattr(after.channel, "name", None) == CHANNEL_MUSE:
            return
        after_text = getattr(after, "content", "") or ""
        if after_text.startswith(("!", "$")):
            return
        before_emojis = set(extract_custom_emojis(getattr(before, "content", "") or ""))
        added_emojis = [t for t in extract_custom_emojis(after_text) if t not in before_emojis]
        if added_emojis:
            synthetic = " ".join(f"<{'a' if a else ''}:{n}:{eid}>" for a, n, eid in added_emojis)
            asyncio.create_task(self._harvest_custom_emojis_from_text(synthetic))

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author.bot:
            return

        content = message.content or ""
        is_muse = getattr(message.channel, "name", None) == CHANNEL_MUSE

        # Send SPINNY sticker to users with grinding active
        if message.guild and str(message.author.id) in self.sticker_users:
            sticker = discord.utils.get(message.guild.stickers, name=STICKER_SPINNY)
            if sticker and getattr(sticker, "available", True):
                await message.channel.send(stickers=[sticker], silent=True)
            else:
                vault_spinny = self.vault.get(STICKER_SPINNY)
                if not (vault_spinny and await self._send_vault_entry(message.channel, vault_spinny, 1)):
                    await message.channel.send(f"Sticker '{STICKER_SPINNY}' not found.")

        # Passively harvest custom emojis, stickers, and frequent GIFs used in normal server chat
        if not is_muse and not content.startswith(("!", "$")):
            if "<" in content and ":" in content and extract_custom_emojis(content):
                asyncio.create_task(self._harvest_custom_emojis_from_text(content))
            image_stickers = self._extract_image_stickers(message)
            if image_stickers:
                asyncio.create_task(self._harvest_stickers(image_stickers))
            gif_candidates = extract_gifs_from_message(message)
            if gif_candidates:
                asyncio.create_task(self._harvest_gifs(gif_candidates))

        # Standalone `:emotename:` or `:emotename: N` fallback for non-Nitro users
        colon_call = parse_colon_emote_call(content)
        if colon_call is not None:
            colon_name, colon_repeat = colon_call
            if 1 <= colon_repeat <= 24:
                await self._resolve_and_send_emote(message, colon_name, colon_repeat)
            return

        # $ emote commands
        if parse_dollar_emote_name(content) is None:
            return

        content_parts = content[1:].split(' ')
        emote_name = content_parts[0]

        try:
            repeat_times = int(content_parts[1]) if len(content_parts) > 1 else 1
        except ValueError:
            repeat_times = 1

        if repeat_times < 1 or repeat_times > 24:
            await message.channel.send("Error: The number of emotes must be between 1 and 24.")
            return

        if emote_name == "randomemote":
            available = [e for guild in self.bot.guilds for e in guild.emojis if getattr(e, "available", True)]
            if available:
                slot_msg = await message.channel.send(str(available[0]))
                start = time.time()
                while time.time() - start < 5:
                    await slot_msg.edit(content=str(random.choice(available)))
                    await asyncio.sleep(0.5)
                await slot_msg.edit(content=(str(random.choice(available)) * repeat_times)[:2000])
                return
            vault_entries = self.vault.entries()
            if vault_entries:
                await self._send_vault_entry(message.channel, random.choice(vault_entries), repeat_times)
                return
            await message.channel.send("No emotes found on any server.")
            return

        if await self._resolve_and_send_emote(message, emote_name, repeat_times):
            return

        # Fuzzy match suggestions across active server emotes + Emote Vault
        all_emotes = [e for guild in self.bot.guilds for e in guild.emojis if getattr(e, "available", True)]
        active_by_lower = {e.name.lower(): e for e in all_emotes}
        candidate_pool = {}
        for e in all_emotes:
            candidate_pool[e.name.lower()] = e.name
        for v_name in self.vault.names():
            candidate_pool.setdefault(v_name.lower(), v_name)

        all_names = list(candidate_pool.values())
        closest = process.extract(emote_name, all_names, limit=5) if all_names else []
        if not closest:
            await message.channel.send(f'No emote found with the name "{emote_name}".')
            return

        matched_names = [m[0] for m in closest]
        all_are_active = all(name.lower() in active_by_lower for name in matched_names)

        if all_are_active:
            suggestion_msg = await message.channel.send(
                f"Did you mean...? (React with the correct emote or {EMOTE_SUGGESTION_DISMISS_EMOJI} to dismiss)"
            )
            valid_reactions = []
            for name in matched_names:
                match_emote = active_by_lower.get(name.lower())
                if match_emote:
                    await suggestion_msg.add_reaction(match_emote)
                    valid_reactions.append(str(match_emote))
            await suggestion_msg.add_reaction(EMOTE_SUGGESTION_DISMISS_EMOJI)

            def check(reaction, user):
                return (
                    user == message.author
                    and reaction.message.id == suggestion_msg.id
                    and (str(reaction.emoji) in valid_reactions or str(reaction.emoji) == EMOTE_SUGGESTION_DISMISS_EMOJI)
                )

            try:
                reaction, _ = await self.bot.wait_for('reaction_add', timeout=60.0, check=check)
            except asyncio.TimeoutError:
                await suggestion_msg.delete()
                await message.channel.send("Suggestion timeout. Please try the command again.")
                return

            if str(reaction.emoji) == EMOTE_SUGGESTION_DISMISS_EMOJI:
                await suggestion_msg.delete()
                try:
                    await message.delete()
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    pass
                await message.channel.send("None selected... cleaning up...", delete_after=5.0)
            else:
                await message.channel.send((str(reaction.emoji) * repeat_times)[:2000], silent=True)
                await suggestion_msg.delete()
            return

        # Mixed or vault-only suggestions: use numbered reactions since vault emotes aren't guild reactions
        choice_lines = [
            f"{NUMBER_REACTION_EMOJIS[idx]} `:{name}:`"
            for idx, name in enumerate(matched_names[:len(NUMBER_REACTION_EMOJIS)])
        ]
        suggestion_msg = await message.channel.send(
            "Did you mean...?\n"
            + "\n".join(choice_lines)
            + f"\n(React with a number or {EMOTE_SUGGESTION_DISMISS_EMOJI} to dismiss)"
        )
        used_numbers = NUMBER_REACTION_EMOJIS[:len(choice_lines)]
        for num_emoji in used_numbers:
            await suggestion_msg.add_reaction(num_emoji)
        await suggestion_msg.add_reaction(EMOTE_SUGGESTION_DISMISS_EMOJI)

        def num_check(reaction, user):
            return (
                user == message.author
                and reaction.message.id == suggestion_msg.id
                and (str(reaction.emoji) in used_numbers or str(reaction.emoji) == EMOTE_SUGGESTION_DISMISS_EMOJI)
            )

        try:
            reaction, _ = await self.bot.wait_for('reaction_add', timeout=60.0, check=num_check)
        except asyncio.TimeoutError:
            await suggestion_msg.delete()
            await message.channel.send("Suggestion timeout. Please try the command again.")
            return

        if str(reaction.emoji) == EMOTE_SUGGESTION_DISMISS_EMOJI:
            await suggestion_msg.delete()
            try:
                await message.delete()
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass
            await message.channel.send("None selected... cleaning up...", delete_after=5.0)
        else:
            picked_idx = used_numbers.index(str(reaction.emoji))
            picked_name = matched_names[picked_idx]
            await self._resolve_and_send_emote(message, picked_name, repeat_times)
            await suggestion_msg.delete()

    @commands.command(name='allemotes')
    async def all_emotes(self, ctx):
        guild_emotes = list(getattr(ctx.guild, "emojis", ())) if ctx.guild else []
        guild_names_lower = {getattr(e, "name", "").lower() for e in guild_emotes}
        vault_only = [e for e in self.vault.entries() if e.get("name", "").lower() not in guild_names_lower]

        if not guild_emotes and not vault_only:
            await ctx.send("No emotes found on the server.")
            return

        emotes_list = []
        for e in guild_emotes:
            if getattr(e, "available", True):
                emotes_list.append(f"{e} :`:{e.name}:`")
            else:
                emotes_list.append(f"\U0001f512 `:{e.name}:` (boost-locked — call with `${e.name}`)")
        for entry in vault_only:
            tag = "anim" if entry.get("animated") else "static"
            emotes_list.append(f"\U0001f4e6 `:{entry['name']}:` (vault/{tag} — call with `${entry['name']}`)")

        pages = EmotesMenu(source=EmoteListSource(emotes_list, per_page=10))
        await pages.start(ctx)

    @commands.command(name='vaultemotes')
    async def vault_emotes(self, ctx):
        """List all archived emotes stored in Tinki's Emote Vault."""
        entries = self.vault.entries()
        if not entries:
            await ctx.send("The Emote Vault is empty. Use `!saveemote` or `!syncemotes` to archive emotes.")
            return
        items = [
            f"\U0001f4e6 `:{e['name']}:` ({'GIF' if e.get('animated') else 'PNG'}, {e.get('source', 'vault')}) — `${e['name']}`"
            for e in entries
        ]
        pages = EmotesMenu(source=EmoteListSource(items, per_page=10))
        await pages.start(ctx)

    @commands.command(name='syncemotes')
    async def sync_emotes(self, ctx, history_limit: int = 0):
        """Archive server emotes and optionally scan recent channel history (`!syncemotes [limit]`)."""
        added, locked_seen, total = await self.sync_guild_emotes_to_vault()
        if history_limit > 0:
            stats = await self.backfill_server_media(per_channel_limit=history_limit)
            self._mark_backfill_completed(stats)
            await ctx.send(
                f"Emote Vault + history synced: `{added}` guild + `{stats['emotes_newly_cached']}` historical emote(s) newly cached "
                f"(`{locked_seen}` boost-locked slot(s), `{stats['total_vault_emotes']}` total in vault, "
                f"`{stats['frequent_gifs']}` frequent GIF(s) across `{stats['messages_scanned']}` scanned messages)."
            )
            return
        await ctx.send(
            f"Emote Vault synced: `{added}` newly archived, `{locked_seen}` boost-locked server slot(s) seen, `{total}` total in vault."
        )

    @commands.command(name='topgifs')
    async def top_gifs(self, ctx, count: int = 10):
        """Show the server's most frequently posted GIFs with visual previews."""
        limit = max(1, min(int(count), 25))
        entries = self.gif_cache.top_frequent(limit=limit)
        if not entries:
            await ctx.send(
                "No frequent GIFs cached yet (GIFs used 2+ times in chat are cached automatically, or pin one with `!savegif <name> [url]`)."
            )
            return

        header = "**Server Frequent GIFs** (call with `!fgif <name|#>` or `$name`):"
        batch_size = 5
        cache_updated = False

        for start_idx in range(0, len(entries), batch_size):
            batch = entries[start_idx:start_idx + batch_size]
            embeds = []
            files = []
            for offset, entry in enumerate(batch):
                rank = start_idx + offset + 1
                alias = entry.get("alias") or entry.get("id", "")[:6]
                uses = int(entry.get("uses", 0))
                pin_icon = " \U0001f4cc" if entry.get("pinned") else ""
                url = (entry.get("url") or "").strip()

                embed = discord.Embed(
                    title=f"#{rank} \u00b7 {uses}x \u00b7 ${alias}{pin_icon}",
                    color=discord.Color.purple(),
                )
                embed.set_footer(text=f"Call with ${alias} or !fgif #{rank}")

                path = self.gif_cache.cached_path(entry)
                if path is not None:
                    att_name = f"{rank}_{alias}.gif"
                    files.append(discord.File(str(path), filename=att_name))
                    embed.set_image(url=f"attachment://{att_name}")
                else:
                    image_url = (entry.get("download_url") or "").strip()
                    if not image_url and url:
                        resolved = await resolve_direct_gif_url(url)
                        if resolved:
                            image_url = resolved
                            entry["download_url"] = resolved
                            cache_updated = True
                    if image_url:
                        embed.set_image(url=image_url)
                    elif url:
                        embed.description = f"[Open GIF](<{url}>)"

                embeds.append(embed)

            send_kwargs = {"embeds": embeds}
            if files:
                send_kwargs["files"] = files
            if start_idx == 0:
                await ctx.send(header, **send_kwargs)
            else:
                await ctx.send(**send_kwargs)

        if cache_updated:
            self.gif_cache.save()

    @commands.command(name='fgif', aliases=['findgif'])
    async def frequent_gif(self, ctx, *, query: str = ""):
        """Post a cached frequent GIF by rank (`1`), shortcut name, or search keywords."""
        query = (query or "").strip()
        if not query:
            await ctx.send("Usage: `!fgif <name | keywords | #rank>` (see `!topgifs` for the leaderboard).")
            return
        entry = self.gif_cache.find(query)
        if not entry:
            await ctx.send(f"No frequent GIF matched `{query}`. Check `!topgifs` or save one with `!savegif <name> [url]`.")
            return
        await self.gif_cache.send_entry(ctx.channel, entry, silent=False)

    @commands.command(name='savegif')
    async def save_gif(self, ctx, *, raw_args: str = ""):
        """Pin a GIF into the Frequent GIF Cache under a custom `$shortcut` name."""
        raw_args = (raw_args or "").strip()
        replied = await self._fetch_replied_message(ctx)

        url_match = DIRECT_IMAGE_URL_PATTERN.search(raw_args)
        explicit_url = url_match.group(0) if url_match else ""
        words = DIRECT_IMAGE_URL_PATTERN.sub(" ", raw_args).split()
        alias = clean_emote_display_name(words[0]) if words else None

        candidates = []
        if explicit_url:
            parsed = canonicalize_gif_url(explicit_url)
            if parsed:
                canonical_url, send_url, tags, is_direct = parsed
            else:
                canonical_url, send_url, tags, is_direct = explicit_url.split("?", 1)[0], explicit_url, [], explicit_url.lower().endswith(".gif")
            import hashlib
            key_id = hashlib.sha1(canonical_url.encode("utf-8")).hexdigest()[:16]
            candidates.append({
                "id": key_id,
                "canonical_url": canonical_url,
                "url": send_url,
                "download_url": send_url if is_direct else "",
                "tags": tags,
            })
        if not candidates:
            candidates = extract_gifs_from_message(ctx.message)
        if not candidates and replied is not None:
            candidates = extract_gifs_from_message(replied)

        if not alias or not candidates:
            await ctx.send(
                "Usage: `!savegif <name> <gif_url>`, attach a `.gif` with `!savegif <name>`, "
                "or reply `!savegif <name>` to any message containing a GIF."
            )
            return

        entry = await self.gif_cache.record_gif_candidate(
            candidates[0],
            count=1,
            alias_override=alias,
            pin=True,
        )
        await ctx.send(
            f"Pinned frequent GIF `${entry['alias']}`! Call it anytime with `${entry['alias']}` or `!fgif {entry['alias']}`."
        )

    async def _fetch_replied_message(self, ctx):
        ref = getattr(ctx.message, "reference", None)
        if ref is None or getattr(ref, "message_id", None) is None:
            return None
        resolved = getattr(ref, "resolved", None)
        if resolved is not None and hasattr(resolved, "content"):
            return resolved
        try:
            return await ctx.channel.fetch_message(ref.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None

    @commands.command(name='saveemote')
    async def save_emote(self, ctx, *, raw_args: str = ""):
        """Save one or more custom emojis, image URLs, attachments, or stickers to the Emote Vault."""
        raw_args = (raw_args or "").strip()
        replied = await self._fetch_replied_message(ctx)

        # Collect custom Discord `<:name:id>` / `<a:name:id>` tokens from args + replied message
        arg_emojis = extract_custom_emojis(raw_args)
        reply_emojis = extract_custom_emojis(getattr(replied, "content", "") or "") if replied else []

        # Strip custom emoji tokens out of raw_args to check if a custom alias name was provided
        stripped_words = re.sub(r"<a?:[A-Za-z0-9_]{2,32}:\d{15,22}>", " ", raw_args).split()

        custom_tokens = arg_emojis or reply_emojis
        if custom_tokens:
            timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                # Single custom emoji with an explicit alias: `!saveemote myalias <:orig:123>`
                if len(custom_tokens) == 1 and len(stripped_words) == 1 and clean_emote_display_name(stripped_words[0]):
                    animated, _, emoji_id = custom_tokens[0]
                    alias = clean_emote_display_name(stripped_words[0])
                    saved = await self.vault.save_emote(
                        alias,
                        url=discord_emoji_cdn_url(emoji_id, animated),
                        emoji_id=emoji_id,
                        animated=animated,
                        source="manual",
                        overwrite=True,
                        session=session,
                    )
                    if saved:
                        await ctx.send(f"Saved `:{saved['name']}:` to the Emote Vault! Call it with `${saved['name']}` or `:{saved['name']}:`.")
                    else:
                        await ctx.send("Couldn't download that emote into the vault.")
                    return

                # Bulk or single custom emoji save using each emoji's own name
                saved_names = []
                for animated, name, emoji_id in custom_tokens:
                    saved = await self.vault.save_emote(
                        name,
                        url=discord_emoji_cdn_url(emoji_id, animated),
                        emoji_id=emoji_id,
                        animated=animated,
                        source="manual",
                        overwrite=True,
                        session=session,
                    )
                    if saved:
                        saved_names.append(f"`:{saved['name']}:`")
                if saved_names:
                    preview = ", ".join(saved_names[:20])
                    extra = f" (+{len(saved_names) - 20} more)" if len(saved_names) > 20 else ""
                    await ctx.send(f"Saved {len(saved_names)} emote(s) to the Emote Vault: {preview}{extra}")
                else:
                    await ctx.send("Couldn't download those emotes into the vault.")
                return

        # Otherwise save from `<name> <url>`, `<name>` + attachment, or replied attachment/sticker
        url_match = DIRECT_IMAGE_URL_PATTERN.search(raw_args)
        url = url_match.group(0) if url_match else ""
        remaining_words = DIRECT_IMAGE_URL_PATTERN.sub(" ", raw_args).split()
        alias = clean_emote_display_name(remaining_words[0]) if remaining_words else None

        attachments = list(getattr(ctx.message, "attachments", None) or ())
        if not attachments and replied is not None:
            attachments = list(getattr(replied, "attachments", None) or ())
        stickers = list(getattr(ctx.message, "stickers", None) or ())
        if not stickers and replied is not None:
            stickers = list(getattr(replied, "stickers", None) or ())

        if not url and attachments:
            url = attachments[0].url
            if not alias:
                stem = os.path.splitext(getattr(attachments[0], "filename", ""))[0]
                alias = clean_emote_display_name(stem)
        elif not url and stickers:
            url = getattr(stickers[0], "url", "")
            if not alias:
                alias = clean_emote_display_name(getattr(stickers[0], "name", ""))

        if not alias or not url:
            await ctx.send(
                "Usage: `!saveemote <:emote:>` (supports pasting many Nitro emotes at once!), "
                "`!saveemote <name> <url>`, or attach/reply to an image or sticker with `!saveemote <name>`."
            )
            return

        saved = await self.vault.save_emote(alias, url=url, source="manual", overwrite=True)
        if saved:
            await ctx.send(f"Saved `:{saved['name']}:` to the Emote Vault! Call it with `${saved['name']}` or `:{saved['name']}:`.")
        else:
            await ctx.send("Couldn't download or decode that image as an emote.")

    @commands.command(name='deleteemote')
    async def delete_emote(self, ctx, name: str):
        """Remove a saved emote from the Emote Vault."""
        perms = getattr(ctx.author, "guild_permissions", None)
        can_manage = bool(getattr(perms, "manage_emojis_and_stickers", False) or getattr(perms, "administrator", False))
        if not (user_matches(ctx.author, USER_WHIPTAIL_ID, 'whiptail') or can_manage):
            await ctx.send("You do not have permission to use this command.")
            return
        removed = self.vault.remove(name)
        if removed:
            await ctx.send(f"Removed `:{removed}:` from the Emote Vault.")
        else:
            await ctx.send(f"No emote named `{name}` found in the Emote Vault.")

    @commands.command()
    async def emote(self, ctx, emote_name: str, size_raw: str = "2x"):
        """Search 7TV and pick from a page of results."""
        size = self._parse_emote_size(size_raw)
        if size is None:
            await ctx.send("Invalid size. Please choose a size between 1x and 4x.")
            return

        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS))
        try:
            exact_match = True
            emotes = await self._search_7tv_page(session, emote_name, 1, exact_match=True)
            if not emotes:
                exact_match = False
                emotes = await self._search_7tv_page(session, emote_name, 1, exact_match=False)
            if not emotes:
                await ctx.send(f"No 7TV emotes found for `{emote_name}`.")
                return

            view = SevenTvEmoteBrowserView(
                self,
                ctx,
                emote_name,
                size,
                session,
                emotes,
                exact_match,
            )
            await view.start()
        except Exception as exc:
            await session.close()
            await ctx.send(f"Search failed: {exc}")


async def setup(bot):
    await bot.add_cog(Emotes(bot))
