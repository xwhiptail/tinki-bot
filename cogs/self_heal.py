"""Automatic error diagnosis, staged pytest verification, and self-deploy with rollback."""
from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
import os
from pathlib import Path
import signal
import time

import discord
from discord.ext import commands

from config import (
    CHANNEL_BOT_TEST,
    GITHUB_REPO_URL,
    OPENAI_MODEL,
    SELF_HEAL_BACKUP_DIR,
    SELF_HEAL_ENABLED,
    SELF_HEAL_STATE_FILE,
    USER_WHIPTAIL_ID,
    user_matches,
)
from utils.atomic_json import write_json_atomic
from utils.openai_helpers import create_response, get_openai_client
from utils.self_healer import (
    backup_and_apply_fix,
    extract_traceback_context,
    gather_code_change_context,
    parse_fix_payload,
    push_edits_to_github,
    restore_backup,
    stage_and_test_fix,
    traceback_signature,
)

log = logging.getLogger("discord.cogs.self_heal")

SELF_HEAL_COOLDOWN_SECONDS = 1800
SELF_HEAL_MAX_PER_HOUR = 3


class SelfHeal(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.repo_root = Path(__file__).resolve().parent.parent
        self.state_file = Path(SELF_HEAL_STATE_FILE)
        self.backup_root = Path(SELF_HEAL_BACKUP_DIR)
        self.enabled = SELF_HEAL_ENABLED
        self._heal_lock = asyncio.Lock()
        self._recent_signatures: dict[str, float] = {}
        self._attempt_timestamps: deque[float] = deque()
        self._state = self._load_state()

    def _load_state(self) -> dict:
        try:
            with self.state_file.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
                if isinstance(loaded, dict):
                    return loaded
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass
        return {}

    def _save_state(self) -> None:
        write_json_atomic(self.state_file, self._state, ensure_ascii=False, indent=2)

    async def cog_load(self):
        # If a previous self-heal restart crashed before on_ready, roll it back immediately.
        if self._state.get("pending_verify"):
            failures = int(self._state.get("consecutive_failures", 0))
            backup_path = self._state.get("backup_path")
            if failures >= 1 and backup_path:
                restored = restore_backup(self.repo_root, Path(backup_path))
                log.error(
                    "Self-heal crash-loop guard triggered; restored %s from %s",
                    restored,
                    backup_path,
                )
                self._state["pending_verify"] = False
                self._state["auto_deploy_disabled"] = True
                self._state["last_rollback"] = f"Auto-rolled back {len(restored)} file(s) after startup crash."
                self._save_state()
                return
            self._state["consecutive_failures"] = failures + 1
            self._save_state()

    @commands.Cog.listener()
    async def on_ready(self):
        if self._state.get("pending_verify"):
            summary = self._state.pop("last_fix_summary", None)
            self._state["pending_verify"] = False
            self._state["consecutive_failures"] = 0
            self._save_state()
            if summary:
                await self._notify_bot_test(f"✅ Self-heal deploy verified on startup: {summary}")

    def _host_admin_allowed(self, author) -> bool:
        return user_matches(author, USER_WHIPTAIL_ID, "whiptail")

    def _request_service_restart(self) -> None:
        os.kill(os.getpid(), signal.SIGTERM)

    async def _notify_bot_test(self, message: str) -> None:
        channel = discord.utils.get(self.bot.get_all_channels(), name=CHANNEL_BOT_TEST)
        if channel is None:
            return
        try:
            await channel.send(message[:1900])
        except Exception:
            log.warning("Failed to post self-heal update to #%s", CHANNEL_BOT_TEST)

    def _can_attempt(self, signature: str, now: float) -> bool:
        if not self.enabled or self._state.get("auto_deploy_disabled"):
            return False
        if self._heal_lock.locked():
            return False
        last_seen = self._recent_signatures.get(signature)
        if last_seen is not None and (now - last_seen) < SELF_HEAL_COOLDOWN_SECONDS:
            return False
        while self._attempt_timestamps and (now - self._attempt_timestamps[0]) > 3600:
            self._attempt_timestamps.popleft()
        return len(self._attempt_timestamps) < SELF_HEAL_MAX_PER_HOUR

    def handle_exception(self, source: str, exc: BaseException, tb_text: str) -> bool:
        """Schedule an async self-heal attempt if rate limits and state allow it."""
        now = time.monotonic()
        signature = traceback_signature(tb_text, self.repo_root)
        if not self._can_attempt(signature, now):
            return False
        self._recent_signatures[signature] = now
        self._attempt_timestamps.append(now)
        asyncio.create_task(self._attempt_self_heal(source, type(exc).__name__, tb_text, signature))
        return True

    async def _propose_fix(self, source: str, exc_name: str, tb_text: str, code_context: str):
        prompt = (
            f"A live Discord bot error occurred in `{source}` ({exc_name}).\n\n"
            f"Traceback:\n```\n{tb_text[-2500:]}\n```\n\n"
            f"Relevant source files:\n{code_context}\n\n"
            "Return ONLY valid JSON with this exact schema:\n"
            '{"diagnosis": "1-2 sentence root cause", "can_fix": true/false, '
            '"edits": [{"path": "relative/path.py", "search": "exact existing text", "replace": "new text"}]}\n'
            "Rules:\n"
            "- Only set can_fix=true if this is a clear code bug you can fix minimally.\n"
            "- Every `search` string must match an exact unique snippet in the file.\n"
            "- Never touch secrets, env files, data files, or self_heal files.\n"
            "- Add or update a focused pytest test in `tests/` when appropriate."
        )
        client = get_openai_client()
        response = await create_response(
            client,
            model=OPENAI_MODEL,
            instructions="You are a careful senior Python engineer fixing a live Discord bot bug.",
            input=prompt,
        )
        raw = (getattr(response, "output_text", "") or "").strip()
        return parse_fix_payload(raw, self.repo_root)

    async def _stage_apply_and_restart(self, label: str, proposal, reply_channel=None) -> bool:
        stage_result = await stage_and_test_fix(self.repo_root, proposal.edits)
        if not stage_result.passed:
            msg = (
                f"⚠️ Proposed change for {label} failed staged pytest (`{stage_result.summary}`). "
                f"Live code untouched.\nSummary: {proposal.diagnosis}"
            )
            if reply_channel is not None and getattr(reply_channel, "name", None) != CHANNEL_BOT_TEST:
                try:
                    await reply_channel.send(msg[:1900])
                except Exception:
                    pass
            await self._notify_bot_test(msg)
            return False

        gh_ok, gh_note = await push_edits_to_github(
            self.repo_root,
            proposal.edits,
            f"Tinki self-update: {proposal.diagnosis[:72]}",
            GITHUB_REPO_URL,
        )
        if not gh_ok and gh_note != "GITHUB_TOKEN not set":
            msg = (
                f"⚠️ Staged pytest passed (`{stage_result.summary}`), but GitHub sync failed (`{gh_note}`). "
                "Aborting deploy so GitHub stays in sync."
            )
            if reply_channel is not None and getattr(reply_channel, "name", None) != CHANNEL_BOT_TEST:
                try:
                    await reply_channel.send(msg[:1900])
                except Exception:
                    pass
            await self._notify_bot_test(msg)
            return False

        backup_path = await asyncio.to_thread(
            backup_and_apply_fix,
            self.repo_root,
            self.backup_root,
            proposal.edits,
        )
        edited_files = ", ".join(sorted({edit.path for edit in proposal.edits}))
        self._state.update({
            "pending_verify": True,
            "consecutive_failures": 0,
            "applied_at": time.time(),
            "backup_path": str(backup_path),
            "last_fix_summary": f"{proposal.diagnosis} ({edited_files}; {stage_result.summary})",
        })
        self._save_state()

        notice = (
            f"🔧 Verified ({stage_result.summary}) for {label}:\n"
            f"Summary: {proposal.diagnosis}\n"
            f"Files: `{edited_files}`\n"
            f"GitHub: {gh_note}\n"
            "Restarting service to deploy... (>w<)"
        )
        if reply_channel is not None and getattr(reply_channel, "name", None) != CHANNEL_BOT_TEST:
            try:
                await reply_channel.send(notice[:1900])
            except Exception:
                pass
        await self._notify_bot_test(notice)
        self._request_service_restart()
        return True

    async def _attempt_self_heal(self, source: str, exc_name: str, tb_text: str, signature: str) -> None:
        async with self._heal_lock:
            code_context = extract_traceback_context(tb_text, self.repo_root)
            if not code_context:
                return
            try:
                proposal = await self._propose_fix(source, exc_name, tb_text, code_context)
            except Exception as exc:
                log.warning("Self-heal OpenAI proposal failed: %s: %s", type(exc).__name__, exc)
                return
            if proposal is None:
                return
            self._state["last_signature"] = signature
            await self._stage_apply_and_restart(f"`{source}` (`{exc_name}`)", proposal)

    async def _propose_code_change(self, request_text: str, code_context: str):
        prompt = (
            f"A Discord user asked Tinki to add this new feature/command:\n{request_text}\n\n"
            f"Relevant source files & README.md:\n{code_context}\n\n"
            "Return ONLY valid JSON with this exact schema:\n"
            '{"diagnosis": "1-2 sentence summary of the addition", "can_fix": true/false, '
            '"edits": [{"path": "relative/path.py", "search": "exact existing text", "replace": "new text"}]}\n'
            "Rules:\n"
            "- ADDITIVE ONLY: never modify or delete existing code or existing commands. "
            "Every `replace` on an existing file MUST keep `search` verbatim and only insert/append new code.\n"
            "- If the user asks to modify or remove existing code/commands, set can_fix=false.\n"
            "- Always include an additive edit to `README.md` documenting the new feature/command.\n"
            "- If you add a new !command, remember tests/test_command_smoke.py checks all registered commands: "
            "either keep existing smoke coverage happy or add a smoke/unit test in `tests/`.\n"
            "- Never touch secrets, env files, data files, or self_heal files."
        )
        client = get_openai_client()
        response = await create_response(
            client,
            model=OPENAI_MODEL,
            instructions="You are a careful senior Python engineer adding a new additive-only feature to Tinki-bot.",
            input=prompt,
        )
        raw = (getattr(response, "output_text", "") or "").strip()
        existing_commands = [cmd.name for cmd in getattr(self.bot, "commands", [])]
        return parse_fix_payload(
            raw,
            self.repo_root,
            additive_only=True,
            existing_commands=existing_commands,
        )

    async def handle_code_change_request(self, message, request_text: str) -> None:
        """Handle an addressed Discord request to edit Tinki's code, stage-test it, and deploy."""
        if not self.enabled or self._state.get("auto_deploy_disabled"):
            await message.channel.send(
                f"{message.author.mention} Self-deploy is currently paused (`!selfhealstatus` / `!rollbackfix`)."
            )
            return
        if self._heal_lock.locked():
            await message.channel.send(
                f"{message.author.mention} I'm already working on a code change right now—try again in a moment! (>w<)"
            )
            return
        now = time.monotonic()
        while self._attempt_timestamps and (now - self._attempt_timestamps[0]) > 3600:
            self._attempt_timestamps.popleft()
        if len(self._attempt_timestamps) >= SELF_HEAL_MAX_PER_HOUR:
            await message.channel.send(
                f"{message.author.mention} Rate limit reached ({SELF_HEAL_MAX_PER_HOUR} self-deploys/hour). Try again later!"
            )
            return

        self._attempt_timestamps.append(now)
        await message.channel.send(
            f"{message.author.mention} Ooh, on it! Checking my files, writing the change, and running staged tests first~ (>w<)"
        )
        async with self._heal_lock:
            code_context = gather_code_change_context(request_text, self.repo_root)
            try:
                proposal = await self._propose_code_change(request_text, code_context)
            except Exception as exc:
                log.warning("Code change OpenAI proposal failed: %s: %s", type(exc).__name__, exc)
                await message.channel.send(f"{message.author.mention} OpenAI failed while planning that change.")
                return
            if proposal is None:
                await message.channel.send(
                    f"{message.author.mention} I couldn't turn that into a clean, safe patch—try naming the file or exact behavior you want!"
                )
                return
            await self._stage_apply_and_restart(f"@{message.author.display_name}'s request", proposal, reply_channel=message.channel)

    @commands.command(name="selfhealstatus")
    async def self_heal_status(self, ctx):
        if not self._host_admin_allowed(ctx.author):
            return await ctx.send("Only whiptail can check self-heal status.")
        disabled = bool(self._state.get("auto_deploy_disabled"))
        pending = bool(self._state.get("pending_verify"))
        last_fix = self._state.get("last_fix_summary") or "none"
        last_rollback = self._state.get("last_rollback") or "none"
        await ctx.send(
            f"Self-heal enabled: `{self.enabled}` | auto-deploy paused: `{disabled}` | "
            f"pending verify: `{pending}`\nLast fix: {last_fix}\nLast rollback: {last_rollback}"
        )

    @commands.command(name="rollbackfix")
    async def rollback_fix(self, ctx):
        if not self._host_admin_allowed(ctx.author):
            return await ctx.send("Only whiptail can roll back a self-heal fix.")
        backup_path = self._state.get("backup_path")
        if not backup_path or not Path(backup_path).is_dir():
            return await ctx.send("No self-heal backup available to restore.")
        restored = restore_backup(self.repo_root, Path(backup_path))
        self._state["pending_verify"] = False
        self._state["auto_deploy_disabled"] = False
        self._state["consecutive_failures"] = 0
        self._state["last_rollback"] = f"Manual rollback of {', '.join(restored)}"
        self._save_state()
        await ctx.send(f"Restored `{', '.join(restored)}` from backup. Restarting...")
        self._request_service_restart()


async def setup(bot):
    await bot.add_cog(SelfHeal(bot))
