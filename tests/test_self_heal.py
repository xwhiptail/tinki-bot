import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import config
from cogs.self_heal import SelfHeal
from tinki_test_support import _wire_cog, make_ctx
from utils.self_healer import (
    PatchEdit,
    StageTestResult,
    backup_and_apply_fix,
    extract_traceback_context,
    gather_code_change_context,
    is_allowed_patch_path,
    is_code_change_request,
    parse_fix_payload,
    restore_backup,
    traceback_signature,
)


def make_self_heal_cog(tmp_path: Path):
    bot = MagicMock()
    bot.commands = []
    bot.get_all_channels = MagicMock(return_value=[])
    cog = SelfHeal(bot)
    cog.repo_root = tmp_path / "repo"
    cog.repo_root.mkdir(parents=True, exist_ok=True)
    cog.state_file = tmp_path / "self_heal_state.json"
    cog.backup_root = tmp_path / "backups"
    cog.enabled = True
    cog._state = {}
    return _wire_cog(cog)


class TestSelfHealerHelpers:
    def test_is_allowed_patch_path_enforces_safe_boundaries(self, tmp_path):
        (tmp_path / "cogs").mkdir()
        (tmp_path / "utils").mkdir()
        (tmp_path / "scripts").mkdir()
        (tmp_path / "cogs" / "utility.py").write_text("pass\n", encoding="utf-8")
        (tmp_path / "cogs" / "self_heal.py").write_text("pass\n", encoding="utf-8")
        (tmp_path / "utils" / "self_healer.py").write_text("pass\n", encoding="utf-8")
        (tmp_path / "scripts" / "remote-release.sh").write_text("pass\n", encoding="utf-8")
        (tmp_path / ".env").write_text("TOKEN=x\n", encoding="utf-8")

        assert is_allowed_patch_path("cogs/utility.py", tmp_path)
        assert not is_allowed_patch_path("cogs/self_heal.py", tmp_path)
        assert not is_allowed_patch_path("utils/self_healer.py", tmp_path)
        assert not is_allowed_patch_path("scripts/remote-release.sh", tmp_path)
        assert not is_allowed_patch_path(".env", tmp_path)
        assert not is_allowed_patch_path("../outside.py", tmp_path)

    def test_parse_fix_payload_validates_unique_search_and_allowed_path(self, tmp_path):
        (tmp_path / "cogs").mkdir()
        target = tmp_path / "cogs" / "utility.py"
        target.write_text("def foo():\n    return 1 / 0\n", encoding="utf-8")

        valid_json = json.dumps({
            "diagnosis": "Division by zero in foo.",
            "can_fix": True,
            "edits": [{"path": "cogs/utility.py", "search": "return 1 / 0", "replace": "return 0"}],
        })
        proposal = parse_fix_payload(f"```json\n{valid_json}\n```", tmp_path)
        assert proposal is not None
        assert proposal.diagnosis == "Division by zero in foo."
        assert proposal.edits == [PatchEdit("cogs/utility.py", "return 1 / 0", "return 0")]

        bad_json = json.dumps({
            "diagnosis": "Nope",
            "can_fix": True,
            "edits": [{"path": "cogs/self_heal.py", "search": "x", "replace": "y"}],
        })
        assert parse_fix_payload(bad_json, tmp_path) is None

    def test_parse_fix_payload_additive_only_blocks_modifying_existing_code_and_commands(self, tmp_path):
        (tmp_path / "cogs").mkdir()
        (tmp_path / "cogs" / "utility.py").write_text("async def cat(ctx):\n    pass\n", encoding="utf-8")
        (tmp_path / "README.md").write_text("# Tinki\n", encoding="utf-8")

        modifying_json = json.dumps({
            "diagnosis": "Change cat",
            "can_fix": True,
            "edits": [{"path": "cogs/utility.py", "search": "    pass", "replace": "    return 1"}],
        })
        assert parse_fix_payload(modifying_json, tmp_path, additive_only=True) is None

        colliding_cmd_json = json.dumps({
            "diagnosis": "Add cat command",
            "can_fix": True,
            "edits": [{
                "path": "cogs/utility.py",
                "search": "    pass",
                "replace": "    pass\n\n@commands.command()\nasync def cat(ctx):\n    pass",
            }],
        })
        assert parse_fix_payload(
            colliding_cmd_json, tmp_path, additive_only=True, existing_commands=["cat"]
        ) is None

        additive_json = json.dumps({
            "diagnosis": "Add hello command and docs",
            "can_fix": True,
            "edits": [
                {
                    "path": "cogs/utility.py",
                    "search": "    pass",
                    "replace": "    pass\n\n@commands.command()\nasync def hello(ctx):\n    pass",
                },
                {
                    "path": "README.md",
                    "search": "# Tinki",
                    "replace": "# Tinki\n- `!hello` - say hi",
                },
            ],
        })
        proposal = parse_fix_payload(
            additive_json, tmp_path, additive_only=True, existing_commands=["cat"]
        )
        assert proposal is not None
        assert len(proposal.edits) == 2

    def test_backup_apply_and_restore_roundtrip(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / "cogs").mkdir(parents=True)
        target = repo / "cogs" / "utility.py"
        target.write_text("x = 1\n", encoding="utf-8")
        backups = tmp_path / "backups"

        backup_path = backup_and_apply_fix(
            repo,
            backups,
            [PatchEdit("cogs/utility.py", "x = 1", "x = 2")],
            max_backups=2,
        )
        assert target.read_text(encoding="utf-8") == "x = 2\n"
        restored = restore_backup(repo, backup_path)
        assert restored == ["cogs/utility.py"]
        assert target.read_text(encoding="utf-8") == "x = 1\n"

    def test_traceback_context_and_signature_extract_repo_frames(self, tmp_path):
        (tmp_path / "cogs").mkdir()
        target = tmp_path / "cogs" / "utility.py"
        target.write_text("line1\nline2\nline3\n", encoding="utf-8")
        tb = f'Traceback (most recent call last):\n  File "{target}", line 2, in cmd\nZeroDivisionError: division by zero\n'
        ctx = extract_traceback_context(tb, tmp_path)
        assert "cogs/utility.py" in ctx
        assert "2: line2" in ctx
        sig1 = traceback_signature(tb, tmp_path)
        sig2 = traceback_signature(tb, tmp_path)
        assert sig1 == sig2 and len(sig1) == 16

    def test_is_code_change_request_matches_edits_not_questions(self):
        assert is_code_change_request("can you write something into your code and deploy it?")
        assert is_code_change_request("create a test command and deploy")
        assert is_code_change_request("add a !hello command")
        assert is_code_change_request("add a new command to your bot")
        assert is_code_change_request("edit cogs/utility.py to say hi")
        assert not is_code_change_request("how does your code work?")
        assert not is_code_change_request("how does a test command work?")
        assert not is_code_change_request("can you write a funny poem?")

    def test_bot_insight_explains_self_deploy_capability(self):
        from utils.bot_insight import maybe_bot_insight_reply

        reply = maybe_bot_insight_reply("can you deploy yourself?")
        assert reply is not None
        assert "additive feature request" in reply
        assert "!deploy" in reply

    def test_gather_code_change_context_selects_matching_files(self, tmp_path):
        (tmp_path / "cogs").mkdir()
        (tmp_path / "cogs" / "utility.py").write_text("async def cat(ctx):\n    pass\n", encoding="utf-8")
        (tmp_path / "cogs" / "self_heal.py").write_text("secret = 1\n", encoding="utf-8")
        ctx = gather_code_change_context("update cat in cogs/utility.py", tmp_path)
        assert "cogs/utility.py" in ctx
        assert "cogs/self_heal.py" not in ctx


class TestSelfHealCog:
    async def test_attempt_self_heal_aborts_when_staged_pytest_fails(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        (cog.repo_root / "cogs").mkdir()
        target = cog.repo_root / "cogs" / "utility.py"
        target.write_text("return 1 / 0\n", encoding="utf-8")
        bot_test = SimpleNamespace(name=config.CHANNEL_BOT_TEST, send=AsyncMock())
        cog.bot.get_all_channels.return_value = [bot_test]
        cog._request_service_restart = MagicMock()

        proposal_json = json.dumps({
            "diagnosis": "Divide by zero",
            "can_fix": True,
            "edits": [{"path": "cogs/utility.py", "search": "return 1 / 0", "replace": "return 0"}],
        })
        tb = f'  File "{target}", line 1, in cmd\nZeroDivisionError: division by zero\n'
        with patch("cogs.self_heal.get_openai_client", return_value=MagicMock()), \
             patch("cogs.self_heal.create_response", new=AsyncMock(return_value=SimpleNamespace(output_text=proposal_json))), \
             patch("cogs.self_heal.stage_and_test_fix", new=AsyncMock(return_value=StageTestResult(False, "1 failed"))):
            await cog._attempt_self_heal("!boom", "ZeroDivisionError", tb, "sig1")

        assert target.read_text(encoding="utf-8") == "return 1 / 0\n"
        cog._request_service_restart.assert_not_called()
        assert "failed staged pytest" in bot_test.send.await_args.args[0]

    async def test_attempt_self_heal_applies_fix_and_restarts_when_staged_pytest_passes(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        (cog.repo_root / "cogs").mkdir()
        target = cog.repo_root / "cogs" / "utility.py"
        target.write_text("return 1 / 0\n", encoding="utf-8")
        bot_test = SimpleNamespace(name=config.CHANNEL_BOT_TEST, send=AsyncMock())
        cog.bot.get_all_channels.return_value = [bot_test]
        cog._request_service_restart = MagicMock()

        proposal_json = json.dumps({
            "diagnosis": "Divide by zero",
            "can_fix": True,
            "edits": [{"path": "cogs/utility.py", "search": "return 1 / 0", "replace": "return 0"}],
        })
        tb = f'  File "{target}", line 1, in cmd\nZeroDivisionError: division by zero\n'
        with patch("cogs.self_heal.get_openai_client", return_value=MagicMock()), \
             patch("cogs.self_heal.create_response", new=AsyncMock(return_value=SimpleNamespace(output_text=proposal_json))), \
             patch("cogs.self_heal.stage_and_test_fix", new=AsyncMock(return_value=StageTestResult(True, "712 passed"))), \
             patch("cogs.self_heal.push_edits_to_github", new=AsyncMock(return_value=(False, "GITHUB_TOKEN not set"))):
            await cog._attempt_self_heal("!boom", "ZeroDivisionError", tb, "sig1")

        assert target.read_text(encoding="utf-8") == "return 0\n"
        assert cog._state["pending_verify"] is True
        cog._request_service_restart.assert_called_once()
        assert "Verified (712 passed)" in bot_test.send.await_args.args[0]

    async def test_cog_load_rolls_back_on_repeated_startup_crash(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        (cog.repo_root / "cogs").mkdir()
        target = cog.repo_root / "cogs" / "utility.py"
        target.write_text("broken syntax\n", encoding="utf-8")
        backup_dir = cog.backup_root / "20261207_000000"
        (backup_dir / "cogs").mkdir(parents=True)
        (backup_dir / "cogs" / "utility.py").write_text("working code\n", encoding="utf-8")
        cog._state = {
            "pending_verify": True,
            "consecutive_failures": 1,
            "backup_path": str(backup_dir),
        }

        await cog.cog_load()

        assert target.read_text(encoding="utf-8") == "working code\n"
        assert cog._state["pending_verify"] is False
        assert cog._state["auto_deploy_disabled"] is True

    async def test_on_ready_clears_pending_verify_and_notifies(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        bot_test = SimpleNamespace(name=config.CHANNEL_BOT_TEST, send=AsyncMock())
        cog.bot.get_all_channels.return_value = [bot_test]
        cog._state = {
            "pending_verify": True,
            "consecutive_failures": 1,
            "last_fix_summary": "Fixed bug (cogs/utility.py; 712 passed)",
        }

        await cog.on_ready()

        assert cog._state["pending_verify"] is False
        assert cog._state["consecutive_failures"] == 0
        bot_test.send.assert_awaited_once()

    async def test_self_heal_admin_commands_require_whiptail(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        ctx = make_ctx()
        ctx.author.id = 999
        ctx.author.name = "someone"
        await cog.self_heal_status.callback(cog, ctx)
        ctx.send.assert_awaited_once_with("Only whiptail can check self-heal status.")

    async def test_handle_code_change_request_stages_applies_and_restarts(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        (cog.repo_root / "cogs").mkdir()
        target = cog.repo_root / "cogs" / "utility.py"
        target.write_text("GREETING = 'hi'\n", encoding="utf-8")
        channel = SimpleNamespace(name="general", send=AsyncMock())
        bot_test = SimpleNamespace(name=config.CHANNEL_BOT_TEST, send=AsyncMock())
        cog.bot.get_all_channels.return_value = [bot_test]
        cog._request_service_restart = MagicMock()
        message = SimpleNamespace(
            author=SimpleNamespace(mention="<@123>", display_name="Whippy"),
            channel=channel,
        )
        proposal_json = json.dumps({
            "diagnosis": "Added hiya constant",
            "can_fix": True,
            "edits": [{"path": "cogs/utility.py", "search": "GREETING = 'hi'", "replace": "GREETING = 'hi'\nHIYA = 'hiya (>w<)'"}],
        })

        with patch("cogs.self_heal.get_openai_client", return_value=MagicMock()), \
             patch("cogs.self_heal.create_response", new=AsyncMock(return_value=SimpleNamespace(output_text=proposal_json))), \
             patch("cogs.self_heal.stage_and_test_fix", new=AsyncMock(return_value=StageTestResult(True, "723 passed"))), \
             patch("cogs.self_heal.push_edits_to_github", new=AsyncMock(return_value=(True, "pushed 1 file(s) to GitHub main"))):
            await cog.handle_code_change_request(message, "write hiya in your code")

        assert "HIYA = 'hiya (>w<)'" in target.read_text(encoding="utf-8")
        assert "GREETING = 'hi'" in target.read_text(encoding="utf-8")
        cog._request_service_restart.assert_called_once()
        assert any("Verified (723 passed)" in c.args[0] for c in channel.send.await_args_list)

    async def test_stage_apply_aborts_if_github_sync_fails_with_token(self, tmp_path):
        cog = make_self_heal_cog(tmp_path)
        (cog.repo_root / "cogs").mkdir()
        target = cog.repo_root / "cogs" / "utility.py"
        target.write_text("GREETING = 'hi'\n", encoding="utf-8")
        channel = SimpleNamespace(name="general", send=AsyncMock())
        cog._request_service_restart = MagicMock()
        from utils.self_healer import FixProposal
        proposal = FixProposal(
            "Added hiya",
            [PatchEdit("cogs/utility.py", "GREETING = 'hi'", "GREETING = 'hi'\nHIYA = 'hiya'")],
        )

        with patch("cogs.self_heal.stage_and_test_fix", new=AsyncMock(return_value=StageTestResult(True, "723 passed"))), \
             patch("cogs.self_heal.push_edits_to_github", new=AsyncMock(return_value=(False, "GitHub PUT cogs/utility.py HTTP 403"))):
            applied = await cog._stage_apply_and_restart("@Whippy's request", proposal, reply_channel=channel)

        assert applied is False
        assert target.read_text(encoding="utf-8") == "GREETING = 'hi'\n"
        cog._request_service_restart.assert_not_called()
        assert any("GitHub sync failed" in c.args[0] for c in channel.send.await_args_list)
