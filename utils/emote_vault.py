"""Persistent Emote Vault for calling retired, boost-locked, and external Nitro emotes."""

import asyncio
import io
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import aiohttp
import discord
from PIL import Image, ImageFile, ImageSequence

from utils.atomic_json import write_json_atomic

ImageFile.LOAD_TRUNCATED_IMAGES = True

log = logging.getLogger("discord.utils.emote_vault")

VALID_EMOTE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{2,32}$")
CUSTOM_DISCORD_EMOJI_PATTERN = re.compile(r"<(a?):([A-Za-z0-9_]{2,32}):(\d{15,22})>")

VAULT_TARGET_HEIGHT = 96
VAULT_MAX_DOWNLOAD_BYTES = 8_000_000
VAULT_MAX_ANIMATED_FRAMES = 60
VAULT_REPEAT_ROW_LIMIT = 8
VAULT_REPEAT_GAP = 6
HTTP_TIMEOUT_SECONDS = 10


def normalize_emote_key(name: str) -> Optional[str]:
    if not name:
        return None
    cleaned = name.strip().strip(":")
    if not VALID_EMOTE_NAME_PATTERN.match(cleaned):
        return None
    return cleaned.lower()


def clean_emote_display_name(name: str) -> Optional[str]:
    if not name:
        return None
    cleaned = name.strip().strip(":")
    if not VALID_EMOTE_NAME_PATTERN.match(cleaned):
        return None
    return cleaned


def extract_custom_emojis(text: str) -> list[tuple[bool, str, str]]:
    """Return `(animated, name, emoji_id)` tuples from Discord `<:name:id>` / `<a:name:id>` tokens."""
    if not text:
        return []
    seen = set()
    found = []
    for match in CUSTOM_DISCORD_EMOJI_PATTERN.finditer(text):
        animated = bool(match.group(1))
        name = match.group(2)
        emoji_id = match.group(3)
        key = (name.lower(), emoji_id)
        if key not in seen:
            seen.add(key)
            found.append((animated, name, emoji_id))
    return found


def discord_emoji_cdn_url(emoji_id: str, animated: bool, size: int = 96) -> str:
    ext = "gif" if animated else "png"
    return f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}?size={size}&quality=lossless"


def _scale_dimensions(width: int, height: int, target_height: int = VAULT_TARGET_HEIGHT) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return (target_height, target_height)
    max_width = target_height * 3
    scale = min(1.0, target_height / height, max_width / width)
    if scale >= 1.0:
        return (width, height)
    return (max(1, int(round(width * scale))), max(1, int(round(height * scale))))


def normalize_emote_media_bytes(raw_bytes: bytes, target_height: int = VAULT_TARGET_HEIGHT) -> tuple[bytes, str, bool]:
    """Validate and normalize raw image/GIF/WEBP bytes to compact emote-scale PNG or GIF."""
    image = Image.open(io.BytesIO(raw_bytes))
    is_animated = bool(getattr(image, "is_animated", False) and getattr(image, "n_frames", 1) > 1)

    if is_animated:
        frames = []
        durations = []
        for frame in ImageSequence.Iterator(image):
            rgba = frame.convert("RGBA")
            new_size = _scale_dimensions(rgba.width, rgba.height, target_height)
            if new_size != rgba.size:
                rgba = rgba.resize(new_size, Image.Resampling.LANCZOS)
            frames.append(rgba)
            durations.append(max(30, int(frame.info.get("duration") or image.info.get("duration") or 80)))
            if len(frames) >= VAULT_MAX_ANIMATED_FRAMES:
                break
        if len(frames) > 1:
            out = io.BytesIO()
            frames[0].save(
                out,
                format="GIF",
                save_all=True,
                append_images=frames[1:],
                duration=durations,
                loop=0,
                disposal=2,
            )
            return out.getvalue(), "gif", True

    rgba = image.convert("RGBA")
    new_size = _scale_dimensions(rgba.width, rgba.height, target_height)
    if new_size != rgba.size:
        rgba = rgba.resize(new_size, Image.Resampling.LANCZOS)
    out = io.BytesIO()
    rgba.save(out, format="PNG")
    return out.getvalue(), "png", False


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def build_repeated_emote_bytes(file_path: Path, repeat_times: int) -> tuple[bytes, str]:
    """Tile `file_path` `repeat_times` times horizontally (wrapping at 8 per row)."""
    raw = file_path.read_bytes()
    if repeat_times <= 1:
        return raw, file_path.name

    image = Image.open(io.BytesIO(raw))
    is_animated = bool(getattr(image, "is_animated", False) and getattr(image, "n_frames", 1) > 1)
    cols = min(repeat_times, VAULT_REPEAT_ROW_LIMIT)
    rows = (repeat_times + cols - 1) // cols

    def _tile_frame(tile: Image.Image) -> Image.Image:
        rgba = tile.convert("RGBA")
        tw, th = rgba.size
        canvas_w = cols * tw + (cols - 1) * VAULT_REPEAT_GAP
        canvas_h = rows * th + (rows - 1) * VAULT_REPEAT_GAP
        canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        for i in range(repeat_times):
            r = i // cols
            c = i % cols
            canvas.alpha_composite(rgba, (c * (tw + VAULT_REPEAT_GAP), r * (th + VAULT_REPEAT_GAP)))
        return canvas

    stem = file_path.stem
    if is_animated and repeat_times <= 8:
        tiled_frames = []
        durations = []
        for frame in ImageSequence.Iterator(image):
            tiled_frames.append(_tile_frame(frame))
            durations.append(max(30, int(frame.info.get("duration") or image.info.get("duration") or 80)))
            if len(tiled_frames) >= 30:
                break
        if len(tiled_frames) > 1:
            out = io.BytesIO()
            tiled_frames[0].save(
                out,
                format="GIF",
                save_all=True,
                append_images=tiled_frames[1:],
                duration=durations,
                loop=0,
                disposal=2,
            )
            if out.tell() <= VAULT_MAX_DOWNLOAD_BYTES:
                return out.getvalue(), f"{stem}_x{repeat_times}.gif"

    # Static PNG (or fallback when animated repeat strip is large)
    first_frame = next(ImageSequence.Iterator(image))
    out = io.BytesIO()
    _tile_frame(first_frame).save(out, format="PNG")
    return out.getvalue(), f"{stem}_x{repeat_times}.png"


async def download_emote_bytes(url: str, session: Optional[aiohttp.ClientSession] = None) -> Optional[bytes]:
    if not url or not url.startswith(("http://", "https://")):
        return None
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS))
    try:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            # Read until EOF (aiohttp StreamReader.read(n) returns after a single TLS record).
            buf = bytearray()
            while True:
                chunk = await resp.content.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > VAULT_MAX_DOWNLOAD_BYTES:
                    return None
            return bytes(buf) if buf else None
    except Exception:
        log.debug("Emote download failed for %s", url, exc_info=True)
        return None
    finally:
        if owns_session:
            await session.close()


class EmoteVault:
    def __init__(self, vault_file, vault_dir):
        self.vault_file = Path(vault_file)
        self.vault_dir = Path(vault_dir)
        self._items: dict[str, dict] = {}
        self.load()

    def load(self) -> dict[str, dict]:
        try:
            with self.vault_file.open("r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self._items = {
                    str(k).lower(): v
                    for k, v in raw.items()
                    if isinstance(v, dict) and normalize_emote_key(str(k))
                }
            else:
                self._items = {}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            self._items = {}
        return self._items

    def save(self) -> None:
        write_json_atomic(self.vault_file, self._items, indent=2, ensure_ascii=False)

    def __len__(self) -> int:
        return len(self._items)

    def get(self, name: str) -> Optional[dict]:
        key = normalize_emote_key(name)
        if not key:
            return None
        return self._items.get(key)

    def entries(self) -> list[dict]:
        return [self._items[k] for k in sorted(self._items)]

    def names(self) -> list[str]:
        return [entry.get("name", key) for key, entry in sorted(self._items.items())]

    def cached_path(self, entry: dict) -> Optional[Path]:
        filename = entry.get("file")
        if not filename:
            return None
        candidate = (self.vault_dir / filename).resolve()
        try:
            candidate.relative_to(self.vault_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def has_cached_file(self, name: str) -> bool:
        entry = self.get(name)
        return bool(entry and self.cached_path(entry) is not None)

    def remove(self, name: str) -> Optional[str]:
        key = normalize_emote_key(name)
        if not key or key not in self._items:
            return None
        entry = self._items.pop(key)
        path = self.cached_path(entry)
        if path is not None:
            try:
                path.unlink()
            except OSError:
                pass
        self.save()
        return entry.get("name", key)

    def record_use(self, name: str, count: int = 1, *, save: bool = True) -> bool:
        key = normalize_emote_key(name)
        if not key or key not in self._items:
            return False
        entry = self._items[key]
        entry["uses"] = int(entry.get("uses", 0)) + max(1, count)
        entry["last_used_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if save:
            self.save()
        return True

    def top_used(self, limit: int = 10) -> list[dict]:
        ranked = sorted(
            self._items.values(),
            key=lambda e: (-int(e.get("uses", 0)), str(e.get("name", "")).lower()),
        )
        return [e for e in ranked if int(e.get("uses", 0)) > 0][:limit]

    async def save_emote(
        self,
        name: str,
        *,
        url: str = "",
        raw_bytes: Optional[bytes] = None,
        emoji_id: str = "",
        animated: bool = False,
        source: str = "manual",
        overwrite: bool = True,
        increment_use: int = 0,
        session: Optional[aiohttp.ClientSession] = None,
    ) -> Optional[dict]:
        display_name = clean_emote_display_name(name)
        key = normalize_emote_key(name)
        if not key or not display_name:
            return None

        existing = self._items.get(key)
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if existing and not overwrite and self.cached_path(existing) is not None:
            if increment_use > 0:
                existing["uses"] = int(existing.get("uses", 0)) + increment_use
                existing["last_used_at"] = now_iso
                self.save()
            return existing
        # Never overwrite a manual save with passive/guild auto-sync unless forced.
        if existing and existing.get("source") == "manual" and source != "manual":
            if self.cached_path(existing) is not None:
                if increment_use > 0:
                    existing["uses"] = int(existing.get("uses", 0)) + increment_use
                    existing["last_used_at"] = now_iso
                    self.save()
                return existing

        if raw_bytes is None and url:
            raw_bytes = await download_emote_bytes(url, session=session)

        filename = existing.get("file", "") if existing else ""
        if raw_bytes:
            try:
                normalized_bytes, ext, is_anim = await asyncio.to_thread(normalize_emote_media_bytes, raw_bytes)
                animated = is_anim
                if filename and filename != f"{key}.{ext}":
                    old_path = self.vault_dir / filename
                    try:
                        old_path.unlink()
                    except OSError:
                        pass
                filename = f"{key}.{ext}"
                await asyncio.to_thread(_write_bytes_atomic, self.vault_dir / filename, normalized_bytes)
            except Exception:
                log.warning("Could not decode media for emote '%s'; keeping URL fallback if present", display_name)
                if not url and not filename:
                    return None
        elif not url and not filename:
            return None

        prev_uses = int(existing.get("uses", 0)) if existing else 0
        entry = {
            "name": display_name,
            "animated": bool(animated),
            "emoji_id": str(emoji_id or (existing.get("emoji_id", "") if existing else "")),
            "url": str(url or (existing.get("url", "") if existing else "")),
            "file": filename,
            "source": source if not existing or overwrite else existing.get("source", source),
            "uses": prev_uses + max(0, int(increment_use)),
            "last_used_at": now_iso if increment_use > 0 else (existing.get("last_used_at", "") if existing else ""),
        }
        self._items[key] = entry
        self.save()
        return entry

    async def build_discord_file(
        self,
        entry: dict,
        repeat_times: int = 1,
        session: Optional[aiohttp.ClientSession] = None,
    ) -> Optional[discord.File]:
        path = self.cached_path(entry)
        if path is None and entry.get("url"):
            # Lazy-cache if only URL was recorded previously
            updated = await self.save_emote(
                entry.get("name", ""),
                url=entry["url"],
                emoji_id=entry.get("emoji_id", ""),
                animated=bool(entry.get("animated")),
                source=entry.get("source", "vault"),
                overwrite=True,
                session=session,
            )
            if updated:
                path = self.cached_path(updated)
        if path is None:
            return None

        if repeat_times <= 1:
            return discord.File(str(path), filename=path.name)

        payload, out_name = await asyncio.to_thread(build_repeated_emote_bytes, path, repeat_times)
        return discord.File(io.BytesIO(payload), filename=out_name)
