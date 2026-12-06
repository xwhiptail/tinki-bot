"""Automatic server-wide Frequent GIF tracker and persistent file/link cache."""

import asyncio
import hashlib
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, urlunparse

import aiohttp
import discord
from fuzzywuzzy import process

from utils.atomic_json import write_json_atomic
from utils.emote_vault import clean_emote_display_name, normalize_emote_key

log = logging.getLogger("discord.utils.gif_cache")

FREQUENT_GIF_MIN_USES = 2
MAX_TRACKED_GIFS = 1000
MAX_CACHED_GIF_FILES = 150
MAX_GIF_FILE_BYTES = 6_000_000
HTTP_TIMEOUT_SECONDS = 10

URL_IN_TEXT_PATTERN = re.compile(r"https?://[^\s<>|\"'`]+", re.IGNORECASE)
TENOR_VIEW_SLUG_PATTERN = re.compile(r"^/view/([a-z0-9-]+?)(?:-gif)?-\d+/?$", re.IGNORECASE)
GIPHY_SLUG_PATTERN = re.compile(r"^/gifs/([a-z0-9-]+?)-[A-Za-z0-9]+/?$", re.IGNORECASE)
STOP_SLUG_WORDS = {"gif", "gifs", "tenor", "giphy", "the", "and", "with", "meme"}
OG_IMAGE_META_PATTERN = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
DIRECT_MEDIA_GIF_PATTERN = re.compile(
    r'https://(?:media\d*\.tenor\.com|media\d*\.giphy\.com|i\.giphy\.com)/[^\s"\'<>]+\.gif(?:\?[^\s"\'<>]*)?',
    re.IGNORECASE,
)

TENOR_SHARE_HOSTS = {"tenor.com", "www.tenor.com"}
TENOR_MEDIA_HOSTS = {"media.tenor.com", "media1.tenor.com", "c.tenor.com"}
GIPHY_SHARE_HOSTS = {"giphy.com", "www.giphy.com"}
GIPHY_MEDIA_HOSTS = {
    "media.giphy.com",
    "media0.giphy.com",
    "media1.giphy.com",
    "media2.giphy.com",
    "media3.giphy.com",
    "media4.giphy.com",
    "i.giphy.com",
}
DISCORD_CDN_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonicalize_gif_url(raw_url: str) -> Optional[tuple[str, str, list[str], bool]]:
    """Return `(canonical_key_url, send_url, tags, is_direct_gif_file)` if `raw_url` is a GIF link."""
    if not raw_url:
        return None
    cleaned = raw_url.strip().rstrip(".,);!]")
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None

    host = parsed.netloc.lower()
    path = parsed.path or ""
    lower_path = path.lower()

    # Tenor share page: https://tenor.com/view/some-slug-gif-123456
    if host in TENOR_SHARE_HOSTS and lower_path.startswith("/view/"):
        norm_path = path.rstrip("/")
        canonical = urlunparse(("https", "tenor.com", norm_path, "", "", ""))
        slug_match = TENOR_VIEW_SLUG_PATTERN.match(norm_path)
        tags = _slug_to_tags(slug_match.group(1)) if slug_match else _slug_to_tags(norm_path.split("/")[-1])
        return canonical, canonical, tags, False

    # Tenor direct media
    if host in TENOR_MEDIA_HOSTS and (lower_path.endswith(".gif") or "/m/" in lower_path or len(path) > 4):
        canonical = urlunparse(("https", host, path, "", "", ""))
        tags = _slug_to_tags(Path(path).stem)
        return canonical, cleaned, tags, lower_path.endswith(".gif")

    # Giphy share page: https://giphy.com/gifs/some-slug-AbCdEf123
    if host in GIPHY_SHARE_HOSTS and lower_path.startswith("/gifs/"):
        norm_path = path.rstrip("/")
        canonical = urlunparse(("https", "giphy.com", norm_path, "", "", ""))
        slug_match = GIPHY_SLUG_PATTERN.match(norm_path)
        tags = _slug_to_tags(slug_match.group(1)) if slug_match else _slug_to_tags(norm_path.split("/")[-1])
        return canonical, canonical, tags, False

    # Giphy direct media
    if host in GIPHY_MEDIA_HOSTS and (lower_path.endswith(".gif") or "/media/" in lower_path):
        canonical = urlunparse(("https", host, path, "", "", ""))
        tags = _slug_to_tags(Path(path).stem)
        return canonical, cleaned, tags, lower_path.endswith(".gif")

    # Any direct .gif URL (including expiring Discord CDN URLs!)
    if lower_path.endswith(".gif"):
        # Strip rotating Discord ?ex=&is=&hm= query params for canonical identity
        canonical = urlunparse(("https", host, path, "", "", ""))
        tags = _slug_to_tags(Path(path).stem)
        return canonical, cleaned, tags, True

    return None


def _slug_to_tags(slug: str) -> list[str]:
    parts = re.split(r"[^a-zA-Z0-9]+", (slug or "").lower())
    tags = []
    for p in parts:
        if len(p) >= 2 and p not in STOP_SLUG_WORDS and not p.isdigit():
            if p not in tags:
                tags.append(p)
    return tags[:8]


def _default_alias_from_tags(tags: list[str], fallback_id: str) -> str:
    if tags:
        base = "_".join(tags[:2])[:28]
        cleaned = re.sub(r"[^a-z0-9_]", "", base.lower()).strip("_")
        if len(cleaned) >= 2:
            return cleaned
    return f"gif_{fallback_id[:6]}"


def extract_gifs_from_message(message) -> list[dict]:
    """Extract unique GIF candidates (`key_id`, `canonical_url`, `send_url`, `download_url`, `tags`) from a Discord message."""
    found: dict[str, dict] = {}
    content = getattr(message, "content", "") or ""

    for match in URL_IN_TEXT_PATTERN.finditer(content):
        parsed = canonicalize_gif_url(match.group(0))
        if not parsed:
            continue
        canonical_url, send_url, tags, is_direct = parsed
        key_id = hashlib.sha1(canonical_url.encode("utf-8")).hexdigest()[:16]
        found.setdefault(
            key_id,
            {
                "id": key_id,
                "canonical_url": canonical_url,
                "url": send_url,
                "download_url": send_url if is_direct else "",
                "tags": tags,
            },
        )

    for attachment in getattr(message, "attachments", None) or ():
        att_url = getattr(attachment, "url", "") or ""
        filename = getattr(attachment, "filename", "") or ""
        ctype = (getattr(attachment, "content_type", "") or "").lower()
        if not (filename.lower().endswith(".gif") or ctype == "image/gif"):
            continue
        parsed = canonicalize_gif_url(att_url)
        if parsed:
            canonical_url, send_url, tags, _ = parsed
        else:
            canonical_url = att_url.split("?", 1)[0]
            send_url = att_url
            tags = _slug_to_tags(Path(filename).stem)
        key_id = hashlib.sha1(canonical_url.encode("utf-8")).hexdigest()[:16]
        found.setdefault(
            key_id,
            {
                "id": key_id,
                "canonical_url": canonical_url,
                "url": send_url,
                "download_url": send_url,
                "tags": tags,
            },
        )

    return list(found.values())


def _write_gif_bytes_atomic(path: Path, payload: bytes) -> None:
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


async def _download_gif_file(url: str, session: Optional[aiohttp.ClientSession] = None) -> Optional[bytes]:
    if not url or not url.startswith(("http://", "https://")):
        return None
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT_SECONDS))
    try:
        async with session.get(url) as resp:
            if resp.status != 200:
                return None
            buf = bytearray()
            while True:
                chunk = await resp.content.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_GIF_FILE_BYTES:
                    return None
            # Verify GIF87a / GIF89a magic header before caching as .gif
            if len(buf) < 6 or bytes(buf[:6]) not in (b"GIF87a", b"GIF89a"):
                return None
            return bytes(buf)
    except Exception:
        log.debug("GIF file download failed for %s", url, exc_info=True)
        return None
    finally:
        if owns_session:
            await session.close()


async def resolve_direct_gif_url(url: str, session: Optional[aiohttp.ClientSession] = None) -> Optional[str]:
    """Resolve a direct `.gif` URL from a direct link or Tenor/Giphy share page."""
    if not url:
        return None
    parsed = canonicalize_gif_url(url)
    if parsed and parsed[3]:
        return parsed[1]

    try:
        host = urlparse(url).netloc.lower()
    except ValueError:
        return None
    if host not in TENOR_SHARE_HOSTS and host not in GIPHY_SHARE_HOSTS:
        return None

    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6))
    try:
        async with session.get(url, headers={"User-Agent": "TinkiBot/1.0"}) as resp:
            if resp.status != 200:
                return None
            raw = await resp.content.read(200_000)
            html = raw.decode("utf-8", errors="ignore")
    except Exception:
        log.debug("Direct GIF URL resolution failed for %s", url, exc_info=True)
        return None
    finally:
        if owns_session:
            await session.close()

    for match in OG_IMAGE_META_PATTERN.finditer(html):
        candidate = match.group(1).strip()
        if candidate.lower().split("?", 1)[0].endswith(".gif"):
            return candidate
    media_match = DIRECT_MEDIA_GIF_PATTERN.search(html)
    if media_match:
        return media_match.group(0)
    return None


class FrequentGifCache:
    def __init__(self, cache_file, cache_dir, *, min_uses: int = FREQUENT_GIF_MIN_USES):
        self.cache_file = Path(cache_file)
        self.cache_dir = Path(cache_dir)
        self.min_uses = min_uses
        self._items: dict[str, dict] = {}
        self.load()

    def load(self) -> dict[str, dict]:
        try:
            import json
            with self.cache_file.open("r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self._items = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
            else:
                self._items = {}
        except (FileNotFoundError, ValueError, OSError):
            self._items = {}
        return self._items

    def save(self) -> None:
        write_json_atomic(self.cache_file, self._items, indent=2, ensure_ascii=False)

    def cached_path(self, entry: dict) -> Optional[Path]:
        filename = entry.get("file")
        if not filename:
            return None
        candidate = (self.cache_dir / filename).resolve()
        try:
            candidate.relative_to(self.cache_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def is_frequent(self, entry: dict) -> bool:
        return bool(entry.get("pinned")) or int(entry.get("uses", 0)) >= self.min_uses

    def frequent_entries(self) -> list[dict]:
        items = [e for e in self._items.values() if self.is_frequent(e)]
        items.sort(
            key=lambda e: (
                -int(e.get("uses", 0)),
                -int(bool(e.get("pinned"))),
                str(e.get("last_used_at", "")),
            )
        )
        return items

    def top_frequent(self, limit: int = 10) -> list[dict]:
        return self.frequent_entries()[: max(1, limit)]

    def _taken_aliases(self, exclude_id: str = "") -> set[str]:
        return {
            str(e.get("alias", "")).lower()
            for k, e in self._items.items()
            if k != exclude_id and e.get("alias")
        }

    def _assign_unique_alias(self, desired: str, item_id: str) -> str:
        taken = self._taken_aliases(exclude_id=item_id)
        base = normalize_emote_key(desired) or f"gif_{item_id[:6]}"
        if base not in taken:
            return base
        idx = 2
        while f"{base[:28]}_{idx}" in taken:
            idx += 1
        return f"{base[:28]}_{idx}"

    def get_by_alias(self, alias: str) -> Optional[dict]:
        key = normalize_emote_key(alias)
        if not key:
            return None
        for entry in self.frequent_entries():
            if str(entry.get("alias", "")).lower() == key:
                return entry
        return None

    def find(self, query: str) -> Optional[dict]:
        raw = (query or "").strip()
        if not raw:
            return None
        ranked = self.frequent_entries()
        if not ranked:
            return None

        # Support `#1` or `1` rank lookup from `!topgifs`
        rank_str = raw.lstrip("#")
        if rank_str.isdigit():
            rank = int(rank_str)
            if 1 <= rank <= len(ranked):
                return ranked[rank - 1]

        direct = self.get_by_alias(raw)
        if direct is not None:
            return direct

        lowered = raw.lower()
        q_tokens = [t for t in re.split(r"[^a-z0-9]+", lowered) if t]
        for entry in ranked:
            haystack = " ".join([str(entry.get("alias", "")), *(entry.get("tags") or [])]).lower()
            if q_tokens and all(tok in haystack for tok in q_tokens):
                return entry

        # Fuzzy match against aliases + joined tag labels
        label_map = {}
        for entry in ranked:
            label = " ".join([str(entry.get("alias", "")), *(entry.get("tags") or [])]).strip()
            if label:
                label_map[label] = entry
        if label_map:
            extracted = process.extractOne(lowered, list(label_map.keys()))
            if extracted and extracted[1] >= 65:
                return label_map[extracted[0]]
        return None

    def _prune_limits(self) -> None:
        # Cap total tracked metadata entries by dropping single-use oldest entries first
        if len(self._items) > MAX_TRACKED_GIFS:
            removable = [
                (k, v) for k, v in self._items.items()
                if not v.get("pinned") and int(v.get("uses", 0)) < self.min_uses
            ]
            removable.sort(key=lambda kv: str(kv[1].get("last_used_at", "")))
            excess = len(self._items) - MAX_TRACKED_GIFS
            for k, _ in removable[:excess]:
                self._items.pop(k, None)

        # Cap cached `.gif` files on disk
        with_files = [
            (k, v) for k, v in self._items.items()
            if v.get("file") and self.cached_path(v) is not None
        ]
        if len(with_files) > MAX_CACHED_GIF_FILES:
            evictable = [kv for kv in with_files if not kv[1].get("pinned")]
            evictable.sort(key=lambda kv: (int(kv[1].get("uses", 0)), str(kv[1].get("last_used_at", ""))))
            for _, entry in evictable[: len(with_files) - MAX_CACHED_GIF_FILES]:
                p = self.cached_path(entry)
                if p is not None:
                    try:
                        p.unlink()
                    except OSError:
                        pass
                entry["file"] = ""

    async def record_gif_candidate(
        self,
        candidate: dict,
        *,
        count: int = 1,
        alias_override: Optional[str] = None,
        pin: bool = False,
        save: bool = True,
        session: Optional[aiohttp.ClientSession] = None,
    ) -> dict:
        key_id = candidate["id"]
        existing = self._items.get(key_id)
        uses = (int(existing.get("uses", 0)) if existing else 0) + max(1, count)
        tags = list(dict.fromkeys([*(existing.get("tags", []) if existing else []), *(candidate.get("tags") or [])]))[:10]
        pinned = bool(pin or (existing.get("pinned") if existing else False))
        url = candidate.get("url") or (existing.get("url", "") if existing else "")
        download_url = candidate.get("download_url") or (existing.get("download_url", "") if existing else "")
        filename = existing.get("file", "") if existing else ""

        alias = existing.get("alias", "") if existing else ""
        if alias_override and clean_emote_display_name(alias_override):
            # Reclaim alias if manually assigned
            desired_norm = normalize_emote_key(alias_override)
            for other_id, other in self._items.items():
                if other_id != key_id and str(other.get("alias", "")).lower() == desired_norm:
                    other["alias"] = self._assign_unique_alias(f"{desired_norm}_old", other_id)
            alias = desired_norm
        elif not alias and (pinned or uses >= self.min_uses):
            alias = self._assign_unique_alias(_default_alias_from_tags(tags, key_id), key_id)

        entry = {
            "id": key_id,
            "canonical_url": candidate.get("canonical_url") or (existing.get("canonical_url", "") if existing else ""),
            "url": url,
            "download_url": download_url,
            "alias": alias,
            "tags": tags,
            "uses": uses,
            "pinned": pinned,
            "file": filename,
            "last_used_at": _now_iso(),
        }
        self._items[key_id] = entry

        # Once frequent (or pinned), cache direct/attachment `.gif` bytes locally so expiring Discord links survive!
        if (pinned or uses >= self.min_uses) and download_url and self.cached_path(entry) is None:
            raw_bytes = await _download_gif_file(download_url, session=session)
            if raw_bytes:
                out_name = f"{alias or key_id}.gif"
                await asyncio.to_thread(_write_gif_bytes_atomic, self.cache_dir / out_name, raw_bytes)
                entry["file"] = out_name

        self._prune_limits()
        if save:
            self.save()
        return entry

    async def send_entry(self, destination, entry: dict, *, silent: bool = True) -> bool:
        path = self.cached_path(entry)
        if path is not None:
            await destination.send(file=discord.File(str(path), filename=path.name), silent=silent)
            return True
        if entry.get("url"):
            await destination.send(entry["url"], silent=silent)
            return True
        return False
