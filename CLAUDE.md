# CLAUDE.md

This repository contains a Discord bot deployed to a single EC2 instance.

## Purpose

- Main bot entrypoint: `tinki-bot.py`
- Live GitHub repo: `https://github.com/xwhiptail/tinki-bot`
- Primary deploy target: a single EC2 instance configured locally for deploys

## Important Paths

Local workspace:

- `tinki-bot.py` - thin entrypoint and cog loader
- `config.py` - shared constants, paths, patterns, and defaults
- `cogs/` - feature modules grouped by domain
- `utils/` - deterministic helpers, OpenAI wrappers, and self-tests
- `tests/` - local pytest suite
- `HANDOFF.md` - shared Codex/Claude resume file
- `assets/branding/` - avatar, banner, and branding assets (repo-only, not deployed)
- `media/` - runtime media the bot uploads (deployed, e.g. `pooh-67.gif`)
- `deploy-ec2.sh` - macOS/Linux deploy helper (primary on this machine)
- `deploy-ec2.ps1` - Windows deploy helper
- `scripts/remote-common.ps1` - shared PowerShell helpers for PuTTY + remote bash
- `scripts/Run-RemotePytest.ps1` - stable wrapper for host-side pytest
- `scripts/Check-RemoteAwsCost.ps1` - stable wrapper for host-side AWS cost checks
- `requirements.txt` - Python dependencies
- `.env.example` - local environment variable template
- `data/` - local development runtime data directory

Production server:

- app root: `/opt/apps/tinki-bot`
- deployed code: `/opt/apps/tinki-bot/repo`
- runtime data: `/opt/apps/tinki-bot/data`
- live secrets: `/etc/tinki-bot.env`
- systemd unit: `/etc/systemd/system/tinki-bot.service`

## Deployment Notes

Preferred deploy flow from the Mac:

```bash
./deploy-ec2.sh                 # full release of committed files
./deploy-ec2.sh --ai-only       # AI listener + helpers only (fixed file list; needs TINKI_EC2_INSTANCE_ID)
./deploy-ec2.sh --models-only   # OpenAI model files only (needs TINKI_EC2_INSTANCE_ID)
```

From Windows, the equivalent is `.\deploy-ec2.ps1`.

Local deploy host configuration should live in `deploy-ec2.local.sh` / `deploy-ec2.local.ps1` or the `TINKI_EC2_HOST` environment variable, not in committed repo files. New modules only reach the host through a full deploy; `--ai-only` and `--models-only` ship a fixed file list.

The full deploy (`./deploy-ec2.sh` or `.\deploy-ec2.ps1`):

- compares local `HEAD` with GitHub `main` and refuses to deploy if they differ
- builds the release with `git archive` from that commit, so uncommitted edits are never shipped
- uploads it and runs `scripts/remote-release.sh` on the host, which:
  - snapshots `/opt/apps/tinki-bot/data` to a root-only `backup/data_backup_*.tar.gz`
  - stages the release beside the live repo and runs pytest on it as the service user with a throwaway data dir; a failure stops here with the live bot untouched
  - swaps the staged directory in, writes `.deploy-commit`, and restarts `tinki-bot.service`
  - waits for `on_ready` with every cog loaded and no automatic restarts; otherwise swaps the previous code back and restarts it
  - keeps the previous code as a root-only `backup/release_rollback_*.tar.gz` (newest 3 kept)

For repeated remote checks from Windows, prefer the wrapper scripts in `scripts/` over inline
`powershell -Command` strings with nested `plink`, `bash`, and `python`.

## Project Structure

```text
tinki-bot.py          entry point - bot setup, cog loading, on_message, on_command_error
config.py             all constants, DATA_DIR, paths, UMA data, URL patterns
utils/
  calculator.py       maybe_calculate_reply + AST eval helpers
  letter_counter.py   maybe_count_letter_reply
  url_rewriter.py     rewrite_social_urls
  openai_helpers.py   get_openai_client, gpt_wrap_fact, fetch_openai_balance
  selftests.py        run_url_selftests, run_calculate_selftests, run_letter_count_selftests
  atomic_json.py      write_json_atomic - crash-safe JSON saves used by every cog
  ai_brain.py         intent classification, keyword extraction, user fact memory
  bot_insight.py      maybe_bot_insight_reply - questions about the bot itself
  channel_history.py  bounded on-demand channel history search (historian)
  current_awareness.py current time/news/web context for AI replies
  link_context.py     public link fetching and summaries for AI replies
  troubleshooting_context.py  recent-message context for computer-help requests
  redacted_files.py   TINKILEAKS redacted-document PNG renderer
  aws_costs.py        AWS cost summary for admin commands
  infra_monitoring.py host metrics, CloudWatch alarms, budget definitions
  runtime_bootstrap.py venv/permission setup and optional speedups at startup
  warning_filters.py  third-party warning suppression
cogs/
  bowling.py          Bowling cog - score data + commands + on_message score detection
  uma.py              Uma cog - gacha, pity, race, uma assign
  personas.py         Personas cog - persona/conversation data + commands
  reminders.py        Reminders cog - sqlite DB + commands + check_reminders loop
  emotes.py           Emotes cog - $ commands, !emote, !allemotes, spinny grinding
  tracking.py         Tracking cog - sus/explode/spinny tracking + graph commands
  ai.py               AI cog - @mention handler, reaction replies, troubleshooting sessions, TINKILEAKS
  historian.py        Historian cog - addressed channel history / recap questions
  muse.py             Muse cog - mirrors the Muse notes mailbox into #muse
  utility.py          Utility cog - cat, dog, gif, roulette, purge, retired server stubs
  admin.py            Admin cog - restart, deploy, runtests, testurls, startup diagnostics
  url_filter.py       URLFilter cog - URL rewrites and Twitch clip embed fix
```

## Bot Architecture

- Personality: `GREMLIN_SYSTEM_STYLE` constant in `config.py` - cute but snarky gnome energy, short replies, no therapy talk.
- AI mention handler: in `cogs/ai.py`. Strips `<@ID>` and `<@!ID>` variants. Falls through to OpenAI if no pure-function handler matches. Accesses persona data via `bot.cogs['Personas']`.
- Pure function handlers (deterministic, no GPT): `utils/calculator.py` -> `maybe_calculate_reply`, `utils/letter_counter.py` -> `maybe_count_letter_reply`. Both return a bare fact string; `gpt_wrap_fact` wraps it with personality using assistant prefill to prevent prompt leakage.
- URL rewriting: `utils/url_rewriter.py` -> `rewrite_social_urls`. Triggered by `cogs/url_filter.py` on_message listener.
- Graph PNGs: all saved to `DATA_DIR`, not the repo working directory. Rendering runs in `asyncio.to_thread` so it does not block the event loop; use matplotlib `Figure` objects there, never `pyplot` (its global state is not thread-safe).
- Uma Musume gacha: in `cogs/uma.py`. Pity stored in `cog.pity_file` (default `data/uma_pity.json`). SSR 3%, SR 18.75%, R 78.25%, hard pity at 200 pulls.
- Cog data: each cog loads its own persistent data in `cog_load()` and exposes `_save()` helpers. No global mutable state. Save JSON with `utils.atomic_json.write_json_atomic` (temp file + fsync + `os.replace`) so a crash mid-write cannot corrupt data.

## Tests

```bash
pytest
```

About 660 tests across `tests/`, one file per area (`test_ai_cog.py`, `test_ai_listeners.py`, `test_bowling.py`, `test_admin.py`, ...). Shared factories such as `make_ai_cog()` and `_wire_cog()` live in `tests/tinki_test_support.py`; autouse isolation fixtures live in `tests/conftest.py`. Use `.venv/bin/python -m pytest` locally. Tests import directly from `utils/` modules and instantiate cog classes without a live Discord connection. `_wire_cog(cog)` sets `cmd.cog` on each `Command` so direct method calls work in tests.

Startup diagnostics in `cogs/admin.py` also run `pytest -q` and post the result to `#bot-test` with the other startup self-tests. `pytest.ini` disables the cache provider so Windows cache-path noise does not pollute deploy or startup output.

## Encoding And Mojibake

- Treat mojibake as a regression. Broken text like `â€”`, `â†’`, `ðŸ`, or `âœ¨` means bytes were decoded or saved with the wrong encoding.
- Preserve UTF-8 when editing files with user-facing strings. Do not re-save source or docs in a way that corrupts existing text.
- When changing bot replies, embeds, labels, command help text, or docs, scan the edited file for garbled byte-sequence artifacts before finishing.
- Prefer plain ASCII in source strings unless a real emoji or non-ASCII character is intentional. If non-ASCII text is intentional, keep it exact.
- If a change touches user-facing text behavior, add or update a test in the matching `tests/test_<area>.py` that asserts the exact expected final string, so mojibake fails the test instead of slipping through on a loose substring match.
- If a file already contains mojibake, fix it as part of the same change rather than preserving the broken text.

## Cross-Agent Handoff

- `HANDOFF.md` is the canonical place to leave resume notes for either Claude Code or Codex.
- At the start of work, pull or otherwise sync from the real remote branch before making changes.
- After making repo changes, prefer merging locally into `main` before handing the task off, unless the user explicitly asks to keep a separate branch.
- Push merged `main` before handing the task off, unless the user explicitly says not to push yet.
- Before switching tools, update `HANDOFF.md` with the current task, next concrete step, tests run, and any active stash.
- Prefer handing work off as a commit on `main` rather than as unstaged local edits.
- If work must be stashed, use a descriptive stash message and record the stash entry in `HANDOFF.md`.
- Do not create local branches named like remote refs such as `origin/main`; that makes later fetch/rebase/push flows ambiguous.

## Normal Flow

For routine work in this repo, prefer this default order:

1. Pull or otherwise sync from the real remote branch.
2. Check `git status --short --branch`.
3. Read `HANDOFF.md`, then re-check the relevant repo instructions.
4. Inspect the smallest relevant code path and existing tests before editing.
5. Make the smallest focused change that fixes the task.
6. Run the narrowest relevant test first; run `python -m pytest` when the change is broad or shared.
7. If user-facing text, labels, or emojis changed, run the mojibake scan before finishing.
8. Update docs if commands, setup, deploy flow, or operational behavior changed.
9. Review `git diff`.
10. Commit the change and merge it locally into `main` unless the user explicitly asks to keep it on a branch.
11. Push the updated `main` branch unless the user explicitly says not to push yet.
12. Push the committed change to GitLab as part of the normal release flow when that mirror is in use on this machine.
13. Deploy the change to the bot with `.\deploy-ec2.ps1` when the user wants it live.
14. For repeated EC2 checks, prefer `.\scripts\Run-RemotePytest.ps1` and `.\scripts\Check-RemoteAwsCost.ps1`.

## Operational Rules

- Do not commit real secrets to the repo.
- Do not overwrite `/opt/apps/tinki-bot/data` during routine code deploys.
- Before risky server-side edits, back up `tinki-bot.py` and preserve data.
- Keep Minecraft/SkyFactory controls retired unless explicitly reintroduced.
- Prefer updating repo files locally and deploying via `deploy-ec2.ps1`, rather than editing directly on the EC2 instance.
- Deploy prunes backups to 3 most recent automatically - do not disable this.
- `!restart` and `!deploy` are admin-only Discord commands that control the live service.
- `!deploy` compares `/opt/apps/tinki-bot/repo/.deploy-commit` to GitHub `main` and skips the deploy when already current.

## Common Checks

Server health:

```bash
sudo systemctl status tinki-bot --no-pager
sudo journalctl -u tinki-bot -n 50 --no-pager
```

Rollback code:

```bash
sudo ls -lt /opt/apps/tinki-bot/backup/release_rollback_*.tar.gz
cd /opt/apps/tinki-bot
sudo mv repo repo.bad_$(date +%Y%m%d_%H%M%S)
sudo tar -xzf backup/release_rollback_YYYYMMDD_HHMMSS.tar.gz   # restores repo.prev.YYYYMMDD_HHMMSS
sudo mv repo.prev.YYYYMMDD_HHMMSS repo
sudo systemctl restart tinki-bot
```
