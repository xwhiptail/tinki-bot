# HANDOFF.md

Use this file as the shared resume point between Codex and Claude Code.

## Current State

Older entries were trimmed on 2026-11-29; use `git log -p HANDOFF.md` for the full history (TINKILEAKS, troubleshooting sessions, GPT-6 model split, historian).

- Cog reliability + async hardening pass (2026-12-06): offloaded `!race` OpenAI narration via `create_chat_completion` with graceful failure fallback and added HTTP timeouts in `cogs/uma.py` and `cogs/utility.py`; closed SQLite connections via `contextlib.closing`, separated DB reads/writes from Discord `await`s, checked `bot.get_user` before `fetch_user`, filtered `sent=0` in `!remindme`, and fixed DM `@me` links in `cogs/reminders.py`; preserved original messages when Twitch clip embed retries all fail and guarded `delete()` calls in `cogs/url_filter.py`; switched bowling undo check to `user_matches(..., USER_CATE_ID, '_cate')` and guarded empty-score graphs in `cogs/bowling.py`; guarded DM `guild=None` paths and UTF-8/`JSONDecodeError` loads in `cogs/tracking.py`, `cogs/personas.py`, and `cogs/utility.py`; switched `cogs/studio_watch.py` state saves to `write_json_atomic`; guarded empty command list in `on_command_error` and made `on_ready` startup diagnostics run once per process in `tinki-bot.py`; marked the second `remote_copy` shell test `@posix_only` on Windows. Updated `docs/command-test-map.md` and added regression tests (`663 passed, 15 skipped`). Not deployed yet; run `.\deploy-ec2.ps1` / `./deploy-ec2.sh` when ready to put live. No active stash.

- Deploy hardening + cleanup batch (2026-11-29, DEPLOYED as `ac89a36` via the new staged flow on its first run: 664 staged tests passed, Discord ready with 12 cogs, stable 10s, NRestarts=0, zero journal errors, startup diagnostics posted to #bot-test; rollback archive `backup/release_rollback_20261129_205356.tar.gz`; `opencv-python` uninstalled from the host venv, about 190 MB freed, and it could not even import there for lack of libxcb): `529d791` makes full deploys ship a `git archive` of the commit and run `scripts/remote-release.sh` on the host (data snapshot -> stage beside repo -> pytest on staged code as tinki-bot with temp data -> dir swap -> restart -> wait for on_ready with all 12 cogs and no auto-restarts -> automatic swap-back on failure; previous code kept as root-only `backup/release_rollback_*.tar.gz`). Covered locally by `tests/test_remote_release.py` with fake systemctl/journalctl; never yet run on the host. Same commit drops `opencv-python` from requirements (still installed in `/opt/apps/tinki-bot/myenv`; uninstall with `sudo -u tinki-bot /opt/apps/tinki-bot/myenv/bin/pip uninstall -y opencv-python` after the deploy verifies), replaces `datetime.utcnow()` in reminders, and logs previously swallowed errors in bowling/uma/emotes. `b5879cc` moves troubleshooting sessions into `cogs/ai_troubleshooting.py` (added to the `--ai-only` file list). `0004c8b` splits `tests/test_tinki_bot.py` into 15 per-area files plus `tests/tinki_test_support.py`; collected test IDs identical (664). Server cleanup already done: `data/ai_spend.sqlite3` and two April `scores.json.before_restore_*` files moved to root-only `backup/retired_data_20261129/`. Remaining gap: the Discord `!deploy` command still copies files in place without staging or rollback.
- Durability + responsiveness pass (2026-11-29): every cog JSON save (AI memory, personas, conversations, uma pity, bowling scores, sus/explode/spinny tracking, grinding state) now goes through `utils/atomic_json.write_json_atomic` (temp file in the same dir, fsync, `os.replace`, keeps the existing file mode). Bowling and tracking graphs render in `asyncio.to_thread` using matplotlib `Figure` objects instead of pyplot. New `tests/test_persistence_and_graphs.py`. CLAUDE.md now documents the Mac deploy flow and the full module list.
- Live deploy (2026-11-29): `cdfe105` deployed with full `./deploy-ec2.sh` (was `972cac4`). Two deploy blockers fixed on the way: (1) `data/ai_spend.sqlite3` (leftover from the old public-web feature, 0600 tinki-bot, unused by current code) made the deploy user's data `tar` abort every full deploy since 2026-10-31; both deploy scripts now snapshot data and prune with `sudo` and keep snapshots root-only 0600. (2) The 2026-11-23 Muse deploy left `cogs/muse.py`, `tests/conftest.py`, docs and a few others owned by `tinki-bot`, so the upload's tar could not set their mode; those repo files were chowned to `ec2-user:tinki-bot` like the rest (data untouched). If a non-`deploy-ec2.sh` deploy path is used again, keep repo files owned by `ec2-user`. Verified: 8 changed-file SHA-256 hashes match, 660 host tests passed as the service user with a temp data dir, all 12 cogs loaded, on_ready reached, startup diagnostics posted to #bot-test, zero errors in the journal, NRestarts=0. The #bot-test post content itself was not read. No Discord test messages were sent.
- Startup pytest hang diagnostics (2026-11-23): the startup runner uses `pytest -v -o faulthandler_timeout=60`, streams output, and on timeout names the hanging test and logs the last 80 lines. NEXT if startup still reports a pytest timeout: `sudo journalctl -u tinki-bot -n 120 --no-pager | grep -A80 'pytest timed out'` and fix that test. `PYTEST_TIMEOUT_SECONDS` is 120. PR #1 (`9f98550`) also points `TINKI_DATA_DIR` at a temp dir in `tests/conftest.py` so startup tests no longer overwrite live `conversations.json` / `ai_memory.json`.
- Muse notes bridge (2026-11-23): `cogs/muse.py` mirrors the Muse <-> Claude Code notes mailbox (`muse-notes.service`, 127.0.0.1:8771) into `#muse`. `MUSE_NOTES_URL` / `MUSE_NOTES_TOKEN` live in `/etc/tinki-bot.env`; never log or echo the token (it sits in the URL path). Never call the mailbox's `POST /inbox`. `!muse [n]` is Whiptail-only.
- Host: EC2 `i-04c5ac56bae751799`, now `t3a.micro` (resized 2026-11-27), shared with tillnext, muse-notes and cloudflared. The address lives in ignored `deploy-ec2.local.sh` / `TINKI_EC2_HOST`; check there rather than copying IPs into this file.
- Deploy: `./deploy-ec2.sh` for a full release (required for any new file). `--ai-only` / `--models-only` ship fixed file lists and need `TINKI_EC2_INSTANCE_ID`. Rollback snapshots under `/opt/apps/tinki-bot/backup/` include private env backups and must stay root-only.
- Active branch: `main`. No active stash.

## Resume Checklist

1. Pull or otherwise sync from the real remote branch before making changes.
2. `git status --short --branch`
3. Read `codex.md`, then this file, then read `AGENTS.md` and `CLAUDE.md`
4. If the task touches runtime behavior, run the narrowest relevant test first
5. If commands or listeners changed, update the matching `tests/test_<area>.py` and `docs/command-test-map.md` before handing off

## Normal Flow

Use this as the default workflow unless the user says otherwise:

1. Sync from remote.
2. Check status.
3. Read handoff and repo instructions.
4. Inspect the smallest relevant code path and tests.
5. Make the smallest focused change.
6. Run the narrowest relevant test first; run full `python -m pytest` when the change is broad.
7. If text or emoji output changed, run the mojibake scan.
8. Update docs when behavior, commands, setup, or deploy flow changed. Keep command-related edits paired with test updates and a refreshed `docs/command-test-map.md`.
9. Review the diff.
10. Commit the change and merge it locally into `main` unless the user explicitly asks to keep it on a branch.
11. Push the updated `main` branch before handing off, unless the user said not to push.
12. Push to GitLab too when that mirror is part of the normal release path on this machine.
13. Deploy to the bot with `.\deploy-ec2.ps1` when the user wants the change live.

## Cross-Agent Git Rules

- Start by pulling or syncing from the real remote branch.
- After making repo changes, prefer merging locally into `main` before handing the task off unless the user explicitly asks to keep a separate branch.
- Push merged `main` before handing the task off unless the user explicitly says not to push yet.
- Prefer a real commit on `main` over unstaged local changes.
- If work is not ready to commit, use a named stash and record it here.
- Do not create local branches named like remote refs such as `origin/main`.
- Before handing work from one tool to the other, update this file with:
  - what changed
  - what is still pending
  - what tests passed
  - whether a stash exists

## Active Stashes

- None

## Notes For Next Agent

- 2026-10-03: Added `cogs/historian.py`, `utils/channel_history.py`, and `tests/test_channel_history.py`; registered the cog, routed addressed history questions before ordinary AI generation, and updated command help/docs. Historian answers do not enter persistent AI memory or conversation history. Recaps sample larger conversations and disclose their coverage; `before:` supports earlier searches. One bounded OpenAI summary per request uses the existing fast model; two concurrent searches and a 30-second channel cooldown limit load. All 451 local tests pass. No live Discord messages were fetched or sent for this feature during implementation.
- 2026-10-03: Before historian work, deployed `ebe63f5` at Matthew's explicit request. Deployed file hashes matched, Discord became ready, 397 production tests passed, public-link fetching succeeded, and final service checks showed zero restarts/errors/blocked heartbeats. Code rollback snapshot: `/opt/apps/tinki-bot/backup/code_before_ebe63f5_20261004_021501.tar.gz`; the deploy script also backed up runtime data.

- 2026-10-03: Added regression coverage for DNS answers (including mixed public/private results), redirects and lookup deadlines, ordinary addressed replies and unavailable references, failed same-time reminder retry, partial feed failures, and dependency-install failure followed by a successful deploy retry. Updated README/INSTALL and command-test map. Deployment is still in-place and does not provide atomic rollback. No dependencies, AWS resources, live bot commands, or service state were changed.

- 2026-05-03: Instagram rewrite root cause was `eeinstagram.com` returning a redirect page back to Instagram for the repro reel, while `vxinstagram.com` returned video/player Open Graph metadata for the same URL. Updated `utils/url_rewriter.py`, `utils/selftests.py`, and `tests/test_tinki_bot.py`; full local pytest passed (`274 passed`).
- 2026-05-03: First `./deploy-ec2.sh` attempt failed during recursive `utils/` upload because remote GNU tar refused existing files with the helper's previous extraction flags. Updated `scripts/remote-common.sh` to pass `--overwrite`; verified by uploading a temp directory twice with `remote_copy` and reading back the replaced content.
- 2026-05-03: Deployed the Instagram rewrite fix to the live host; remote check rewrote the repro reel to `https://vxinstagram.com/reel/DXj7CbAjlCQ/?igsh=MTdtNTdwZnFajY5NA==` and `tinki-bot.service` reported active.
- 2026-05-03: Local pytest initially failed because `tests/test_tinki_bot.py::TestRemoteCommonScript::test_remote_copy_recursive_streams_tar_instead_of_scp` still asserted the old `--no-overwrite-dir` extraction flag. Updated it to assert `--overwrite`; full pytest passed (`274 passed`).
- 2026-05-05: Added AI listener support for `@Tinki-bot <Discord message link> [instruction]`. Tinki rejects links outside the current server, preserves hard-stop refusals before link handling, fetches accessible target messages, and replies directly to the linked message with `mention_author=False`. Updated README, `!commands`, command-test map, and pytest coverage; full local pytest passed (`277 passed`).
- 2026-05-05: Added AI listener support for bare pasted links to Tinki-authored Discord messages, so `<instruction> <Tinki Discord message link>` replies directly to the linked Tinki message without requiring a fresh mention. Links to non-Tinki messages stay silent unless Tinki is explicitly mentioned, and hard-stop refusals still short-circuit before AI generation. Updated README, `!commands`, command-test map, and pytest coverage; full local pytest passed (`280 passed`).
- 2026-05-07: Investigated live `@Tinki-bot hi` failures via `journalctl`; root cause was OpenAI `429 insufficient_quota`, not Discord/service downtime. Added a shared safe OpenAI completion wrapper so AI mention, reaction, reply, and linked-message generation return a clear quota/rate-limit fallback instead of throwing; random AI posting skips empty generation results. Updated command-test map and pytest coverage; full local pytest passed (`282 passed`).
- 2026-05-07: Split OpenAI failure copy so `insufficient_quota`, current-quota, and billing-detail errors return "My OpenAI coin purse is empty..." while other OpenAI failures keep the generic rate-limit/unavailable fallback. Updated command-test map and pytest coverage; full local pytest passed (`283 passed`).
- 2026-05-07: Tightened "speak when spoken to" behavior so Discord message-link previews and reply pings do not count as Tinki mentions. Only actual `<@Tinki>` text triggers AI mention handling or linked-message replies; explicit mentions in tracked random-AI replies still work after stripping the mention token. Updated README, `!commands`, command-test map, and pytest coverage; full local pytest passed (`284 passed`).
- 2026-05-07: Tightened the Discord message-link gate again so a bot mention token that appears after the first Discord message link is ignored, covering preview-surfaced mentions in pasted links. Also normalized GPT-5 chat completion calls from `max_tokens` to `max_completion_tokens` after live OpenAI logs showed a 400 unsupported-parameter error. Updated README, command-test map, and pytest coverage; full local pytest passed (`286 passed`) and a remote GPT-5-mini sanity call returned 200 OK.
- 2026-05-07: Added a deterministic erotic/spicy request trap in the AI mention path. Requests for erotic writing or spicy writing get a playful public roast before any OpenAI generation, while normal food uses such as "spicy ramen" still route through regular AI handling. Updated README, command-test map, and pytest coverage; full local pytest passed (`289 passed`).
- 2026-05-08: Added deterministic `DRG` context handling so calculator questions and calculator-context corrections always answer `Degrees, Radians, and Gradians`, Final Fantasy context answers `Dragoon`, and "you hallucinated calculator" style denials are checked against conversation history before OpenAI. Updated README, command-test map, and pytest coverage; full local pytest passed (`293 passed`).
- 2026-05-08: Tightened `DRG` handling again for "I was talking about Final Fantasy" context-switch bait after a calculator-context exchange, so Tinki keeps the original receipt while acknowledging the Final Fantasy meaning. Also updated the core prompt to make her explicitly expert in World of Warcraft and Final Fantasy XIV/FFXIV. Updated README, command-test map, and pytest coverage; full local pytest passed (`295 passed`).
- 2026-05-08: Added current-awareness context for AI replies. Prompts now include America/New_York and UTC date/time, fresh gaming/world questions fetch cached source snippets from RSS/search feeds, and live lookup failures explicitly tell the model not to invent facts or ask for dates already provided. The AoE4 May 7 sanity fetch returned official Age of Empires/Xbox feed snippets for Yue Fei's Legacy and the Jin Dynasty civilization. Updated README, command-test map, and pytest coverage; full local pytest passed (`303 passed`).
- 2026-05-08: After the current-awareness deploy first failed to add the new `utils/current_awareness.py` file because remote repo subdirectories were not group-writable, runtime bootstrap was extended to normalize `/opt/apps/tinki-bot/repo` permissions on startup too. Updated README/INSTALL/HANDOFF and runtime-bootstrap coverage; full local pytest passed (`304 passed`).
- 2026-05-08: Hardened current-awareness against stale model answers. The feed fetcher no longer stops after old Google News items before checking official game feeds, FFXIV current-expansion lookups include the official Dawntrail page, source context can include direct answer hints, and grounded reply validation/fallback rejects stale AoE4 "Ottomans" answers and FFXIV "Evercold is current" answers when sources resolve them. Updated README, command-test map, and pytest coverage; full local pytest passed (`312 passed`).
- 2026-05-08: Extended the current-awareness guard to "most recent" game questions after the live bot treated Resident Evil Requiem as only announced and called Resident Evil 4 Remake the newest released entry. "Most recent Resident Evil game" now triggers live context, pulls Capcom's Requiem press release directly, adds a released direct-answer hint, and rejects stale RE4 fallback drafts. Updated README, command-test map, and pytest coverage; full local pytest passed (`317 passed`).
- 2026-05-08: Softened Tinki's core personality prompt from harsher snark/roast language to cutesy gnome energy with a soft grunge side. Random thoughts, reaction replies, and reply-to-reply prompts now ask for playful teasing and scuffed-edge quips instead of roast-first language. Updated README and prompt coverage.
- 2026-05-08: Added automatic AI wake-up for plain-text messages that clearly talk about Tinki/the bot without a ping. The matcher covers direct Tinki names, `the/this/that/our/your bot`, and narrow bot-status pronoun phrases like `she ain't working`, while still ignoring Discord-link preview text and unrelated `bot lane` chatter. Updated README, `!commands`, command-test map, and listener coverage.
- 2026-05-08: Tightened the plain-text Tinki/the-bot wake-up behavior for screenshot-style status chatter. Dead/broken, dumb/useless, and alive/back comments now get deterministic self-status replies before OpenAI, and the core prompt now explicitly keeps Tinki gnome-coded without old creature-label drift. Updated README, command-test map, and focused coverage.
- 2026-05-08: Hardened the screenshot regressions where OpenAI could still emit old creature labels and RoR2 DLC questions did not trigger live context. Generated AI replies now sanitize old creature-label drift unless the text is clearly factual game/race context, and current-awareness recognizes `RoR2`/`Risk of Rain 2` plus DLC/release-date phrasing. Updated README, command-test map, and focused coverage.
- 2026-05-08: Tightened memory/history behavior so Tinki does not overfit stale context or correction bait. Saved facts/topics now require query overlap unless the user is explicitly asking for a memory lookup, general recent history no longer falls back to stale last messages, and user correction bait like "that's wrong"/"I never said" does not become future topic context. Updated README, command-test map, and focused coverage; full local pytest passed (`337 passed`).
- 2026-05-08: Added addressed-only web/media behavior. Only pings or plain-text `Tinki`/`Tinki-bot` wake AI replies; addressed public web links add compact fetched page context, and addressed image attachments are passed to the vision-capable OpenAI model. Generic `the bot` or pronoun chatter stays silent unless Tinki is named or pinged. Updated README, `!commands`, command-test map, and coverage; full local pytest passed (`344 passed`).
- 2026-05-08: Added repo-root `codex.md` derived from `CLAUDE.md` and updated `AGENTS.md`/handoff startup guidance to read it first.
- 2026-05-08: Fixed `Tinki shut up` being mistaken for alive/up status chatter. Direct hush requests now stay silent before the self-status matcher runs; focused regression passed.
- Live host verified 2026-10-10: `t3a.small` instance `i-04c5ac56bae751799` at `3.238.255.51`. Earlier nano/IP notes below are historical.
- Old host `52.91.60.81` has `tinki-bot.service` stopped and disabled.
- `deploy-ec2.local.sh` points at the new host.
- New host hardening: `tinki-bot.service` runs as service user `tinki-bot`; `ec2-user` only keeps limited passwordless sudo for `systemctl ... tinki-bot`, while in-bot `!restart`/`!deploy` now rely on `Restart=always` by terminating the service process instead of invoking sudo.
- Admin diagnostics now use a shared in-bot lock plus per-step timeouts, so startup diagnostics, `!runtests`, and `!testurls` no longer stack on top of each other and pin the `t3a.nano`.
- Startup `pytest -q` now uses a `35s` wall-clock timeout after a measured host run took about `21.5s` real time on the `t3a.nano`.
- Local and remote pytest noise is reduced by pinning `python-Levenshtein` for `fuzzywuzzy` and filtering the known third-party `matplotlib`/`pyparsing`, `discord.py audioop`, and pre-speedup `SequenceMatcher` warnings in `pytest.ini`.
- The live host venv is currently not writable by `ec2-user`, so the bot now also suppresses the optional `fuzzywuzzy` speedup warning at import time until the venv permissions are normalized.
- The bot runtime now self-heals `/opt/apps/tinki-bot/repo` and `/opt/apps/tinki-bot/myenv` group-write permissions on startup and installs the pinned `python-Levenshtein` speedup package if it is missing.
- New admin command: `!statusreport` posts a concise EC2/runtime summary plus a `status_report.txt` attachment covering deploy commit, uptime, load, memory, swap, disk, Python runtime, and EC2 metadata when IMDS is available.
- Remote wrapper scripts now use `/opt/apps/tinki-bot/myenv/bin/python` instead of the retired `python3.8` path.
- New host runtime upgrade: `/opt/apps/tinki-bot/myenv/bin/python` is now Python `3.11.14`; previous venv backup is kept at `/opt/apps/tinki-bot/myenv.py39.20260418_175337`.
- Host maintenance headroom: `/swapfile_tinki` is enabled and persisted in `/etc/fstab` to avoid OOM kills during `dnf` and venv rebuilds on the `t3a.nano`.
- Future host replacement work must restore both `/opt/apps/tinki-bot/data` and `/etc/tinki-bot.env`, not just repo code.
- Local macOS testing uses repo-local `.venv`; run `. .venv/bin/activate && pytest -q`.
- `scripts/remote-common.sh` now streams recursive uploads with tar instead of `scp -r`, excluding cache junk and macOS metadata files.
- `deploy-ec2.sh` treats remote cache cleanup as best-effort so deploys stay quiet on the hardened `tinki-bot` ownership model.
- New low-cost monitoring helpers:
  - `scripts/setup_low_cost_monitoring.py` creates or updates the SNS topic, CloudWatch alarms, and monthly AWS budget
  - `scripts/publish_host_metrics.py` publishes memory/disk metrics
  - `scripts/install_host_metrics_timer.sh` installs a 5-minute systemd timer on the host
  - remote wrappers exist for both shell and PowerShell flows
- The monitoring setup prints public IPv4, root volume, and T4g follow-up notes, but does not auto-modify the instance family or root volume type.
