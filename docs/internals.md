# Tinki Internals

## Emote Vault & Caching (`cogs/emotes.py`, `utils/emote_vault.py`)
- Tinki caches custom Discord emotes and 7TV emotes in `data/emote_vault.json` and `data/emote_vault/`.
- Typing `$name` or `:name:` posts a cached emote (or falls back to an exact 7TV search and auto-caches it).
- `!syncemotes` scans guild emojis and recent readable channel history (messages and reactions) to cache used emotes and frequent GIFs.
- Reaction auto-caching saves any custom Discord emoji used as a reaction on a message (`on_raw_reaction_add`).
- `!emote [name] [1x-4x]` opens an interactive 7TV browser with preview buttons and auto-caches chosen emotes; `!allemotes` lists cached emotes.

## Frequent GIF Cache (`cogs/emotes.py`, `utils/gif_cache.py`)
- Tinki tracks GIF URLs posted in chat in `data/gif_cache.json` and caches files under `data/gif_cache/`.
- GIFs posted 2 or more times in chat are automatically marked as frequent and cached locally.
- `!savegif <name> [url]` pins a GIF with a shortcut alias; `$<alias>` can also post a pinned GIF.
- `!topgifs` lists top frequent/pinned GIFs, and `!postgif <rank|name|query>` posts a cached GIF.

## Uma Musume (`cogs/uma.py`, `config.py`)
- `!gacha [1|10]` simulates Uma Musume pulls (3% SSR, 18.75% SR, pity at 200) stored in `data/uma_pity.json`.
- `!pity [@user]` shows pity progress; `!uma [@user]` assigns a random horse girl with a Gametora profile link.
- `!race @u1 @u2 ...` runs an OpenAI-narrated horse race and posts a matching Uma Musume GIF.
- `!umagif` searches Giphy for Uma Musume GIFs, filtering results for Uma Musume / character matches.

## Utility & Media (`cogs/utility.py`)
- `!gif <query>` searches Giphy for a random matching GIF; `!cat` and `!dog` fetch random animal pictures.
- `!roulette` plays Russian roulette; `!purge <n>` bulk-deletes messages (admin only); `!uptime` shows bot uptime.
- `!commands` DMs the command list; `!github` posts the repository URL.

## Bowling & Tracking (`cogs/bowling.py`, `cogs/tracking.py`)
- `cogs/bowling.py` detects bowling scores posted in chat, saves them to `data/scores.json`, and plots graphs in `asyncio.to_thread`.
- `cogs/tracking.py` tracks `sus`, `explode`, and `spinny` counts in `data/sus.json`, `data/explode.json`, and `data/spinny.json`, with graph commands.

## Reminders, Historian & URL Filter (`cogs/reminders.py`, `cogs/historian.py`, `cogs/url_filter.py`)
- `!remind` / `!remindme` stores reminders in SQLite (`data/reminders.db`) and checks due reminders every minute.
- `!lore <topic>` and `!recap [days]` (plus addressed history questions) search accessible Discord channel history with source links.
- `cogs/url_filter.py` automatically rewrites supported social links (e.g. Twitter/X, Instagram, TikTok, Reddit) to embed-friendly domains.

## AI Replies & Live Context (`cogs/ai.py`, `cogs/ai_troubleshooting.py`)
- Tinki only wakes on direct pings (`<@id>` / `<@!id>`) or active troubleshooting follow-ups.
- Direct-pinged replies use OpenAI's Responses API (`OPENAI_MODEL` defaults to `gpt-6.2-sol`; `OPENAI_FAST_MODEL` defaults to `gpt-6-luna`) with `web_search` enabled.
- Replying directly to a previous Tinki AI reply passes `previous_response_id` for coherent multi-turn conversation threads.
- Fresh gaming/world questions pull cached RSS/search context (`utils/current_awareness.py`), public URLs fetch page metadata (`utils/link_context.py`), and image attachments use vision input.

## Self-Healing & Self-Deploy (`cogs/self_heal.py`, `utils/self_healer.py`, `cogs/admin.py`)
- Tinki can deploy herself: unhandled command/event exceptions trigger rate-limited AI diagnosis, staged `pytest`, backup, and automatic service restart with a startup crash-loop rollback guard.
- Direct-pinged code-change requests (like `@Tinki-bot write ... into your code`) are additive-only (existing code and commands cannot be edited or removed), update `README.md`, run staged `pytest`, push to GitHub `main` when `GITHUB_TOKEN` is set, and then apply + restart.
- `!deploy` (whiptail only) pulls the latest commit from GitHub `main` and restarts; `!selfhealstatus` and `!rollbackfix` let whiptail inspect or roll back an auto-applied fix.
