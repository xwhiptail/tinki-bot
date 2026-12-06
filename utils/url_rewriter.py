import re

from config import (
    INSTAGRAM_COM_PATTERN,
    PIXIV_PATTERN,
    REDDIT_COM_PATTERN,
    REDDIT_SHORT_PATTERN,
    THREADS_PATTERN,
    TIKTOK_COM_PATTERN,
    TWITCH_CLIP_PATTERN,
    TWITTER_COM_PATTERN,
    X_COM_PATTERN,
)

# Respect Discord embed-suppression (<https://...>) and inline/fenced code spans.
PROTECTED_MARKDOWN_SPANS = re.compile(
    r'(```[\s\S]*?```|`[^`\n]+`|<https?://[^>\s]+>)',
    re.IGNORECASE,
)


def _rewrite_tiktok_host(match: re.Match) -> str:
    short_sub = match.group(1)
    if short_sub:
        return f"https://{short_sub.lower()}.tnktok.com"
    return "https://tnktok.com"


def _rewrite_segment(segment: str) -> str:
    segment = TWITTER_COM_PATTERN.sub('https://vxtwitter.com', segment)
    segment = X_COM_PATTERN.sub('https://fixvx.com', segment)
    segment = INSTAGRAM_COM_PATTERN.sub('https://eeinstagram.com', segment)
    segment = TIKTOK_COM_PATTERN.sub(_rewrite_tiktok_host, segment)
    segment = REDDIT_COM_PATTERN.sub('https://rxddit.com', segment)
    segment = REDDIT_SHORT_PATTERN.sub(r'https://rxddit.com/comments/\1', segment)
    segment = THREADS_PATTERN.sub('https://vxthreads.net', segment)
    segment = PIXIV_PATTERN.sub('https://www.phixiv.net', segment)
    return segment


def rewrite_social_urls(content: str) -> str:
    if not content:
        return content
    parts = PROTECTED_MARKDOWN_SPANS.split(content)
    for idx in range(0, len(parts), 2):
        parts[idx] = _rewrite_segment(parts[idx])
    return "".join(parts)


def has_unprotected_twitch_clip(content: str) -> bool:
    if not content:
        return False
    parts = PROTECTED_MARKDOWN_SPANS.split(content)
    return any(TWITCH_CLIP_PATTERN.search(parts[idx]) for idx in range(0, len(parts), 2))


def append_twitch_clip_suffix(content: str, suffix: str) -> str:
    """Append cache-busting `suffix` to unprotected Twitch clip URLs while preserving message text."""
    parts = PROTECTED_MARKDOWN_SPANS.split(content)
    for idx in range(0, len(parts), 2):
        parts[idx] = TWITCH_CLIP_PATTERN.sub(lambda m: f"{m.group(1)}{suffix}", parts[idx])
    return "".join(parts)
