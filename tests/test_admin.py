import asyncio
import sys
import os
import signal
import shutil
from pathlib import Path
from types import SimpleNamespace
import pytest
import discord
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import config
from utils.aws_costs import (
    AWSCostSummary,
    _format_client_error,
    _month_bounds,
    _to_money,
    fetch_aws_cost_summary,
)
from utils.infra_monitoring import (
    build_budget_notification_requests,
    build_host_metric_data,
    build_low_cost_alarm_definitions,
    monthly_public_ipv4_cost,
    parse_meminfo_used_percent,
    summarize_cost_posture,
)
try:
    from botocore.exceptions import ClientError
except Exception:  # pragma: no cover - optional dependency in test env
    ClientError = None
from tinki_test_support import (
    load_tinki_bot_module,
    make_admin_cog,
    make_ctx,
    make_message,
)


class TestEntrypointEvents:
    async def test_setup_hook_loads_all_cogs(self):
        module = load_tinki_bot_module()
        bot = module.TinkiBot(command_prefix="!", intents=discord.Intents.none())
        bot.load_extension = AsyncMock()

        await bot.setup_hook()

        assert bot.load_extension.await_count == len(module.COGS)
        loaded = [call.args[0] for call in bot.load_extension.await_args_list]
        assert loaded == module.COGS

    async def test_on_ready_sets_presence_and_starts_startup_tests(self):
        module = load_tinki_bot_module()
        admin_cog = MagicMock()
        admin_cog.run_startup_tests = AsyncMock()
        module.bot.change_presence = AsyncMock()
        module.bot._BotBase__cogs = {"Admin": admin_cog}

        created = []

        def fake_create_task(coro):
            created.append(coro)
            return MagicMock()

        with patch.object(module.asyncio, "create_task", side_effect=fake_create_task):
            await module.on_ready()

        module.bot.change_presence.assert_awaited_once()
        activity = module.bot.change_presence.await_args.kwargs["activity"]
        assert activity.name == "!commands"
        assert len(created) == 1
        await created[0]
        admin_cog.run_startup_tests.assert_awaited_once()

    async def test_on_ready_schedules_startup_tests_only_once_across_reconnects(self):
        module = load_tinki_bot_module()
        admin_cog = MagicMock()
        admin_cog.run_startup_tests = AsyncMock()
        module.bot.change_presence = AsyncMock()
        module.bot._BotBase__cogs = {"Admin": admin_cog}

        created = []

        def fake_create_task(coro):
            created.append(coro)
            return MagicMock()

        with patch.object(module.asyncio, "create_task", side_effect=fake_create_task):
            await module.on_ready()
            await module.on_ready()

        assert module.bot.change_presence.await_count == 2
        assert len(created) == 1
        await created[0]
        admin_cog.run_startup_tests.assert_awaited_once()

    async def test_on_message_ignores_self_and_dollar_commands(self):
        module = load_tinki_bot_module()
        module.bot.process_commands = AsyncMock()
        module.bot._connection.user = MagicMock()

        self_message = make_message("hello")
        self_message.author = module.bot.user
        await module.on_message(self_message)

        dollar_message = make_message("$sus")
        await module.on_message(dollar_message)

        module.bot.process_commands.assert_not_awaited()

    async def test_on_message_processes_normal_messages(self):
        module = load_tinki_bot_module()
        module.bot.process_commands = AsyncMock()
        module.bot._connection.user = MagicMock()
        message = make_message("!pb")

        await module.on_message(message)

        module.bot.process_commands.assert_awaited_once_with(message)

    async def test_on_command_error_suggests_close_match(self):
        module = load_tinki_bot_module()
        ctx = make_ctx()
        ctx.invoked_with = "comands"
        module.bot.all_commands = {
            "commands": MagicMock(name="commands"),
            "github": MagicMock(name="github"),
        }

        with patch.object(module.process, "extractOne", return_value=("commands", 90)):
            await module.on_command_error(ctx, module.commands.CommandNotFound("missing"))

        ctx.send.assert_awaited_once_with(
            "`!comands` doesn't exist, genius. Did you mean `!commands`?"
        )

    async def test_on_command_error_handles_empty_command_list(self):
        module = load_tinki_bot_module()
        ctx = make_ctx()
        ctx.invoked_with = "unknown"
        module.bot.all_commands = {}

        await module.on_command_error(ctx, module.commands.CommandNotFound("missing"))

        ctx.send.assert_not_awaited()

    async def test_on_command_error_reraises_non_command_not_found(self):
        module = load_tinki_bot_module()
        ctx = make_ctx()

        with pytest.raises(RuntimeError, match="boom"):
            await module.on_command_error(ctx, RuntimeError("boom"))


class TestAdminStatusFormatting:
    def setup_method(self):
        self.cog = make_admin_cog()

    def test_summary_line_uses_fail_emoji_for_incomplete_results(self):
        line = self.cog._summary_line("Pytest suite", 9, 10, "passed")
        assert line.startswith("\U0001f6a8 ")
        assert "9/10 passed" in line

    def test_summary_line_uses_pass_emoji_for_clean_results(self):
        line = self.cog._summary_line("Pytest suite", 10, 10, "passed")
        assert line.startswith("\u2705 ")
        assert "10/10 passed" in line


class TestAWSCostSummary:
    def test_as_message_formats_month_and_forecast(self):
        summary = AWSCostSummary(
            month_to_date="12.34",
            forecast_total="18.90",
            currency="USD",
            period_label="Apr 2026",
            forecast_label="Apr 30",
        )

        assert summary.as_message() == (
            "AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30."
        )

    @pytest.mark.skipif(ClientError is None, reason="botocore unavailable")
    def test_format_client_error_surfaces_access_denied_details(self):
        exc = ClientError(
            {
                "Error": {
                    "Code": "AccessDeniedException",
                    "Message": "User is not authorized to call ce:GetCostAndUsage",
                }
            },
            "GetCostAndUsage",
        )

        message = _format_client_error(exc)

        assert "missing Cost Explorer permissions" in message
        assert "AccessDeniedException" in message
        assert "not authorized" in message

    def test_month_bounds_cover_current_month_window(self):
        from datetime import date

        start, end, next_month = _month_bounds(date(2026, 4, 17))

        assert start.isoformat() == "2026-04-01"
        assert end.isoformat() == "2026-04-18"
        assert next_month.isoformat() == "2026-05-01"

    def test_to_money_normalizes_invalid_values(self):
        assert _to_money("12") == "12.00"
        assert _to_money("12.345") == "12.34"
        assert _to_money("wat") == "0.00"

    async def test_fetch_aws_cost_summary_reports_runtime_error(self):
        loop = MagicMock()
        loop.run_in_executor = AsyncMock(side_effect=RuntimeError("boto3 is not installed"))

        with patch("utils.aws_costs.asyncio.get_running_loop", return_value=loop):
            message = await fetch_aws_cost_summary()

        assert message == "AWS cost unavailable: boto3 is not installed."


class TestInfraMonitoring:
    def test_parse_meminfo_used_percent_prefers_memavailable(self):
        sample = (
            "MemTotal:        1024000 kB\n"
            "MemFree:           64000 kB\n"
            "MemAvailable:     256000 kB\n"
            "Buffers:           32000 kB\n"
        )

        assert parse_meminfo_used_percent(sample) == pytest.approx(75.0)

    def test_build_host_metric_data_uses_instance_dimension(self):
        metric_data = build_host_metric_data("i-1234567890", 81.25, 67.5)

        assert [entry["MetricName"] for entry in metric_data] == [
            "MemoryUsedPercent",
            "DiskUsedPercent",
        ]
        assert all(entry["Dimensions"] == [{"Name": "InstanceId", "Value": "i-1234567890"}] for entry in metric_data)
        assert metric_data[0]["Value"] == pytest.approx(81.25)
        assert metric_data[1]["Value"] == pytest.approx(67.5)

    def test_build_low_cost_alarm_definitions_cover_core_failure_modes(self):
        alarms = build_low_cost_alarm_definitions("i-1234567890", "arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts")

        assert len(alarms) == 4
        assert alarms[0]["MetricName"] == "StatusCheckFailed_System"
        assert alarms[0]["Namespace"] == "AWS/EC2"
        assert alarms[1]["MetricName"] == "CPUCreditBalance"
        assert alarms[2]["MetricName"] == "MemoryUsedPercent"
        assert alarms[2]["Namespace"] == "TinkiBot/Host"
        assert alarms[3]["MetricName"] == "DiskUsedPercent"
        assert all(alarm["AlarmActions"] == ["arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts"] for alarm in alarms)

    def test_build_budget_notification_requests_cover_actual_and_forecast(self):
        requests = build_budget_notification_requests(
            "arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts",
            actual_threshold=80.0,
            forecast_threshold=100.0,
        )

        assert [item["Notification"]["NotificationType"] for item in requests] == ["ACTUAL", "FORECASTED"]
        assert [item["Notification"]["Threshold"] for item in requests] == [80.0, 100.0]
        assert all(item["Subscribers"][0]["Address"] == "arn:aws:sns:us-east-1:123456789012:tinki-bot-alerts" for item in requests)

    def test_summarize_cost_posture_flags_ipv4_gp2_and_t4g_follow_up(self):
        notes = summarize_cost_posture(
            instance_type="t3a.nano",
            root_volume_type="gp2",
            root_volume_size_gib=30,
            has_public_ipv4=True,
        )

        combined = " ".join(notes)
        assert "public IPv4" in combined
        assert "gp3" in combined
        assert "T4g" in combined

    def test_monthly_public_ipv4_cost_matches_hourly_pricing(self):
        assert monthly_public_ipv4_cost() == "3.65"


class TestAdminAWSCost:
    @pytest.fixture(autouse=True)
    def _owner_by_name(self, monkeypatch):
        # Production sets USER_WHIPTAIL_ID; these tests identify the owner by name.
        monkeypatch.setattr("cogs.admin.USER_WHIPTAIL_ID", None)

    def setup_method(self):
        self.cog = make_admin_cog()

    async def test_run_async_diagnostic_check_returns_timeout_result(self):
        task = AsyncMock()
        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError()

        with patch("cogs.admin.asyncio.wait_for", side_effect=fake_wait_for):
            result = await self.cog._run_async_diagnostic_check("commands", task(), timeout=7)

        assert result == [("commands", False, "timed out after 7s")]

    async def test_run_sync_diagnostic_check_returns_timeout_result(self):
        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError()

        with patch("cogs.admin.asyncio.wait_for", side_effect=fake_wait_for):
            result = await self.cog._run_sync_diagnostic_check("url", lambda: [("url", True, None)], timeout=6)

        assert result == [("url", False, "timed out after 6s")]

    async def test_run_status_check_with_timeout_returns_timeout_message(self):
        task = AsyncMock()
        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            raise asyncio.TimeoutError()

        with patch("cogs.admin.asyncio.wait_for", side_effect=fake_wait_for):
            result = await self.cog._run_status_check_with_timeout("AWS cost", task(), timeout=5)

        assert result == "AWS cost check timed out after 5s."

    @staticmethod
    def _fake_pytest_proc(stdout=b"", stderr=b"", returncode=0, hang=False):
        """A fake subprocess whose stdout/stderr are real StreamReaders."""
        proc = MagicMock()
        proc.stdout, proc.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        proc.stdout.feed_data(stdout)
        proc.stderr.feed_data(stderr)
        done = asyncio.Event()

        def finish():
            proc.stdout.feed_eof()
            proc.stderr.feed_eof()
            done.set()

        async def wait():
            await done.wait()
            return returncode

        proc.wait = wait
        proc.returncode = returncode
        proc.kill = MagicMock(side_effect=finish)
        if not hang:
            finish()
        return proc

    async def test_run_pytest_suite_reports_success_summary(self):
        proc = self._fake_pytest_proc(b"144 passed in 1.23s\n")
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            result = await self.cog._run_pytest_suite()
        assert result == [("pytest", True, "144 passed in 1.23s")]

    async def test_run_pytest_suite_reports_failure_summary(self):
        proc = self._fake_pytest_proc(b"FAILED tests/test_tinki_bot.py::test_nope\n", returncode=1)
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
            result = await self.cog._run_pytest_suite()
        assert result == [("pytest", False, "FAILED tests/test_tinki_bot.py::test_nope")]

    async def test_run_pytest_suite_strips_verbose_summary_decoration(self):
        proc = self._fake_pytest_proc(
            b"tests/test_a.py::test_one PASSED [100%]\n\n==== 648 passed, 70 warnings in 8.00s ====\n")
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)) as spawn:
            result = await self.cog._run_pytest_suite()
        assert result == [("pytest", True, "648 passed, 70 warnings in 8.00s")]
        assert spawn.await_args.kwargs["env"]["PYTHONUNBUFFERED"] == "1"
        assert "faulthandler_timeout=60" in spawn.await_args.args

    @pytest.mark.parametrize("partial,expected", [
        (b"tests/test_a.py::test_one PASSED [ 10%]\ntests/test_b.py::test_stuck ", "in tests/test_b.py::test_stuck"),
        (b"tests/test_a.py::test_one PASSED [ 10%]\n", "after tests/test_a.py::test_one"),
        (b"", "before the first test started"),
    ])
    async def test_run_pytest_suite_timeout_kills_and_names_hanging_test(self, partial, expected):
        proc = self._fake_pytest_proc(partial, b"Timeout (0:01:00)!\n", returncode=-9, hang=True)
        with patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)), \
             patch("cogs.admin.PYTEST_TIMEOUT_SECONDS", 0.05):
            result = await self.cog._run_pytest_suite()
        proc.kill.assert_called_once_with()
        assert result == [("pytest", False, f"timed out after 0.05s {expected}")]

    async def test_fetch_json_with_retries_retries_then_succeeds(self):
        good_response = MagicMock()
        good_response.__aenter__ = AsyncMock(return_value=good_response)
        good_response.__aexit__ = AsyncMock(return_value=None)
        good_response.raise_for_status = MagicMock()
        good_response.json = AsyncMock(return_value={"ok": True})

        session = MagicMock()
        session.get.side_effect = [RuntimeError("temporary"), good_response]

        with patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            payload = await self.cog._fetch_json_with_retries(session, "https://example.com", attempts=2)

        assert payload == {"ok": True}
        assert session.get.call_count == 2
        sleep_mock.assert_awaited_once_with(1)

    async def test_fetch_bytes_with_retries_exhausts_attempts(self):
        session = MagicMock()
        session.get.side_effect = RuntimeError("still broken")

        with patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock:
            with pytest.raises(RuntimeError, match="still broken"):
                await self.cog._fetch_bytes_with_retries(session, "https://example.com/archive.zip", attempts=3)

        assert session.get.call_count == 3
        assert sleep_mock.await_count == 2

    async def _run_startup_report(
        self,
        *,
        cmd_results=None,
        url_results=None,
        calc_results=None,
        letter_results=None,
        insight_results=None,
        pytest_results=None,
        openai_balance="$1.23 remaining",
        aws_cost_summary="AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30.",
    ):
        self.cog.bot.wait_until_ready = AsyncMock()
        test_channel = MagicMock()
        test_channel.name = config.CHANNEL_BOT_TEST
        test_channel.send = AsyncMock()
        self.cog.bot.get_all_channels = MagicMock(return_value=[test_channel])

        with patch.object(self.cog, "_run_command_selftests", new=AsyncMock(return_value=cmd_results or [("pb", True, "available")])), \
             patch("cogs.admin.run_url_selftests", return_value=url_results or [("url", True, None)]), \
             patch("cogs.admin.run_calculate_selftests", return_value=calc_results or [("calc", True, None)]), \
             patch("cogs.admin.run_letter_count_selftests", return_value=letter_results or [("letter", True, None)]), \
             patch("cogs.admin.run_bot_insight_selftests", return_value=insight_results or [("insight", True, None)]), \
             patch.object(self.cog, "_run_pytest_suite", new=AsyncMock(return_value=pytest_results or [("pytest", True, "passed")])), \
             patch("cogs.admin.fetch_openai_balance", new=AsyncMock(return_value=openai_balance)), \
             patch("cogs.admin.fetch_aws_cost_summary", new=AsyncMock(return_value=aws_cost_summary)):
            await self.cog._run_startup_tests_inner()

        kwargs = test_channel.send.await_args.kwargs
        return kwargs["content"], kwargs["file"].fp.getvalue().decode("utf-8")

    async def test_awscost_command_sends_summary(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"

        with patch("cogs.admin.fetch_aws_cost_summary", new=AsyncMock(return_value="AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30.")):
            await self.cog.aws_cost.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with(
            "AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30."
        )

    def test_deploy_dirs_excludes_repo_only_branding_assets(self):
        assert self.cog._deploy_dirs() == ["cogs", "utils", "tests", "scripts", "media"]
        assert "assets" not in self.cog._deploy_dirs()

    async def test_deploy_reports_check_without_aws_cost_message(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        fake_session = MagicMock()
        fake_session.__aenter__ = AsyncMock(return_value=fake_session)
        fake_session.__aexit__ = AsyncMock(return_value=None)
        fake_resp = MagicMock()
        fake_resp.__aenter__ = AsyncMock(return_value=fake_resp)
        fake_resp.__aexit__ = AsyncMock(return_value=None)
        fake_resp.raise_for_status = MagicMock()
        fake_resp.json = AsyncMock(return_value={"sha": "abc1234", "commit": {"message": "Deploy test"}})
        fake_session.get.return_value = fake_resp

        with patch("aiohttp.ClientSession", return_value=fake_session), \
             patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"):
            await self.cog.deploy_latest.callback(self.cog, ctx)

        assert ctx.send.await_args_list[0].args[0] == "Deploy check: current `abc1234` vs GitHub main `abc1234`"

    async def test_deploy_aborts_truncated_archive(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        commit_data = {"sha": "def5678", "commit": {"message": "Ship it"}}

        with patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"), \
             patch.object(self.cog, "_fetch_json_with_retries", new=AsyncMock(return_value=commit_data)), \
             patch.object(self.cog, "_fetch_bytes_with_retries", new=AsyncMock(return_value=b"tiny")), \
             patch("aiohttp.ClientSession") as session_cls:
            fake_session = MagicMock()
            fake_session.__aenter__ = AsyncMock(return_value=fake_session)
            fake_session.__aexit__ = AsyncMock(return_value=None)
            session_cls.return_value = fake_session

            await self.cog.deploy_latest.callback(self.cog, ctx)

        assert ctx.send.await_args_list[-1].args[0] == "Deploy aborted: download looks truncated (4 bytes)."

    async def test_deploy_fails_when_archive_extracts_no_root_directory(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        commit_data = {"sha": "def5678", "commit": {"message": "Ship it"}}
        zip_mock = MagicMock()
        zip_mock.__enter__.return_value = zip_mock
        zip_mock.__exit__.return_value = None

        with patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"), \
             patch.object(self.cog, "_fetch_json_with_retries", new=AsyncMock(return_value=commit_data)), \
             patch.object(self.cog, "_fetch_bytes_with_retries", new=AsyncMock(return_value=b"x" * 6000)), \
             patch("aiohttp.ClientSession") as session_cls, \
             patch("cogs.admin.zipfile.ZipFile", return_value=zip_mock), \
             patch("cogs.admin.Path.iterdir", return_value=[]):
            fake_session = MagicMock()
            fake_session.__aenter__ = AsyncMock(return_value=fake_session)
            fake_session.__aexit__ = AsyncMock(return_value=None)
            session_cls.return_value = fake_session

            await self.cog.deploy_latest.callback(self.cog, ctx)

        assert ctx.send.await_args_list[-1].args[0] == "Deploy failed: extracted archive was empty."

    def test_copy_deploy_file_uses_content_copy_without_metadata_preservation(self):
        source = Path("/tmp/source.py")
        target = Path("/tmp/target.py")

        with patch("cogs.admin.shutil.copyfile") as copyfile_mock, \
             patch("cogs.admin.shutil.copy2") as copy2_mock:
            self.cog._copy_deploy_file(source, target)

        copyfile_mock.assert_called_once_with(source, target)
        copy2_mock.assert_not_called()

    def test_copy_deploy_dir_copies_files_without_copystat(self, tmp_path):
        source = tmp_path / "source-dir"
        (source / "sub").mkdir(parents=True)
        (source / "a.py").write_text("a = 1\n", encoding="utf-8")
        (source / "sub" / "b.py").write_text("b = 2\n", encoding="utf-8")
        target = tmp_path / "target-dir"
        target.mkdir()

        with patch("cogs.admin.shutil.copystat") as copystat_mock, \
             patch("cogs.admin.shutil.copy2") as copy2_mock:
            self.cog._copy_deploy_dir(source, target)

        assert (target / "a.py").read_text(encoding="utf-8") == "a = 1\n"
        assert (target / "sub" / "b.py").read_text(encoding="utf-8") == "b = 2\n"
        copystat_mock.assert_not_called()
        copy2_mock.assert_not_called()

    def test_format_deploy_error_sanitizes_github_503(self):
        message = self.cog._format_deploy_error(
            RuntimeError("503 Service Unavailable: upstream connect error or disconnect/reset before headers")
        )

        assert message == "GitHub download is temporarily unavailable. Try `!deploy` again in a minute."

    async def test_awscost_command_denies_non_whiptail(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 999
        ctx.author.name = "otherperson"

        await self.cog.aws_cost.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("You do not have permission to use this command.")

    async def test_statusreport_command_denies_non_whiptail(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 999
        ctx.author.name = "otherperson"

        await self.cog.statusreport.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("You do not have permission to use this command.")

    async def test_statusreport_command_sends_summary_and_attachment(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        snapshot = {
            "hostname": "ip-172-31-65-168",
            "deploy_commit": "abc1234",
            "python_version": "3.11.14",
            "python_executable": "/opt/apps/tinki-bot/myenv/bin/python",
            "diagnostics_busy": False,
            "pytest_timeout_seconds": 35,
            "load_average": (0.42, 0.51, 0.63),
            "memory_used_percent": 61.25,
            "swap_used_percent": 12.5,
            "swap_used_mib": 128.0,
            "swap_total_mib": 1024.0,
            "disk_used_percent": 58.5,
            "disk_path": "/opt/apps/tinki-bot",
            "app_uptime": "14m",
            "host_uptime": "2d 3h",
            "instance_id": "i-1234567890",
            "instance_type": "t3a.nano",
            "availability_zone": "us-east-1a",
            "local_ipv4": "172.31.65.168",
            "public_ipv4": "98.92.242.38",
        }
        aws_cost_summary = "AWS cost (Apr 2026): USD9.00 month-to-date, projected USD11.00 by Apr 30."

        def fake_discord_file(buf, filename):
            return SimpleNamespace(buf=buf, filename=filename)

        async def fake_status_check(_label, awaitable, timeout=10):
            if hasattr(awaitable, "close"):
                awaitable.close()
            return aws_cost_summary

        with patch.object(self.cog, "_collect_status_snapshot", new=AsyncMock(return_value=snapshot)), \
             patch.object(self.cog, "_run_status_check_with_timeout", new=AsyncMock(side_effect=fake_status_check)), \
             patch("cogs.admin.discord.File", side_effect=fake_discord_file):
            await self.cog.statusreport.callback(self.cog, ctx)

        ctx.send.assert_awaited_once()
        sent_text = ctx.send.await_args.kwargs["content"]
        sent_file = ctx.send.await_args.kwargs["file"]
        attachment_text = sent_file.buf.getvalue().decode("utf-8")

        assert "Status report for `ip-172-31-65-168`" in sent_text
        assert "EC2: `i-1234567890` (`t3a.nano`, `us-east-1a`)" in sent_text
        assert "Deploy: `abc1234`, Python `3.11.14`, diagnostics `idle`, pytest timeout `35s`" in sent_text
        assert "Load: `0.42 0.51 0.63`" in sent_text
        assert "Memory: `61.2%` used, swap `12.5%` (`128/1024 MiB`)" in sent_text
        assert "Disk: `58.5%` used on `/opt/apps/tinki-bot`" in sent_text
        assert aws_cost_summary in sent_text
        assert sent_file.filename == "status_report.txt"
        assert "Public IPv4: 98.92.242.38" in attachment_text
        assert "Python executable: /opt/apps/tinki-bot/myenv/bin/python" in attachment_text

    async def test_runtests_reports_start_and_summary(self):
        ctx = make_ctx()

        with patch.object(self.cog, "_run_command_selftests", new=AsyncMock(return_value=[
            ("pb", True, None),
            ("avg", False, "boom"),
        ])):
            await self.cog.runtests.callback(self.cog, ctx)

        assert ctx.send.await_args_list[0].args[0] == "Starting command self-tests..."
        assert ctx.send.await_args_list[-1].args[0] == "🚨 Command tests complete: 1/2 passed"

    async def test_runtests_reports_busy_when_diagnostics_already_running(self):
        ctx = make_ctx()
        await self.cog._diagnostics_lock.acquire()
        try:
            await self.cog.runtests.callback(self.cog, ctx)
        finally:
            self.cog._diagnostics_lock.release()

        ctx.send.assert_awaited_once_with("Diagnostics already running. Try again in a minute.")

    async def test_testurls_reports_each_result_and_summary(self):
        ctx = make_ctx()

        with patch("cogs.admin.run_url_selftests", return_value=[
            ("twitter", True, None),
            ("twitch", False, "retry failed"),
        ]):
            await self.cog.testurls.callback(self.cog, ctx)

        assert ctx.send.await_args_list[0].args[0] == "Starting URL rewrite tests..."
        assert ctx.send.await_args_list[1].args[0] == "✅ twitter: passed"
        assert ctx.send.await_args_list[2].args[0] == "🚨 twitch: retry failed"
        assert ctx.send.await_args_list[-1].args[0] == "🚨 URL tests complete: 1/2 passed"

    async def test_run_startup_tests_skips_when_diagnostics_already_running(self):
        await self.cog._diagnostics_lock.acquire()
        try:
            with patch.object(self.cog, "_run_startup_tests_inner", new=AsyncMock()) as inner_mock:
                await self.cog.run_startup_tests()
        finally:
            self.cog._diagnostics_lock.release()

        inner_mock.assert_not_awaited()

    def test_request_service_restart_terminates_current_process(self):
        with patch("cogs.admin.os.getpid", return_value=4321), \
             patch("cogs.admin.os.kill") as kill_mock:
            self.cog._request_service_restart()

        kill_mock.assert_called_once_with(4321, signal.SIGTERM)

    async def test_restart_sends_message_and_requests_service_restart(self):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"

        with patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock, \
             patch.object(self.cog, "_request_service_restart") as restart_mock:
            await self.cog.restart_bot.callback(self.cog, ctx)

        ctx.send.assert_awaited_once_with("Restarting... brb")
        sleep_mock.assert_awaited_once_with(1)
        restart_mock.assert_called_once_with()

    @pytest.mark.parametrize("first_install_fails", [False, True])
    async def test_deploy_success_requests_service_restart(self, tmp_path, first_install_fails):
        ctx = make_ctx()
        ctx.author = MagicMock()
        ctx.author.id = 0
        ctx.author.name = "whiptail"
        commit_data = {"sha": "def5678", "commit": {"message": "Ship it"}}
        proc = MagicMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        proc.returncode = 0
        zip_mock = MagicMock()
        zip_mock.__enter__.return_value = zip_mock
        zip_mock.__exit__.return_value = None
        extracted_root = tmp_path / "repo-main"
        extracted_root.mkdir()

        with patch.object(self.cog, "_read_deployed_commit", return_value="abc1234"), \
             patch.object(self.cog, "_fetch_json_with_retries", new=AsyncMock(return_value=commit_data)), \
             patch.object(self.cog, "_fetch_bytes_with_retries", new=AsyncMock(return_value=b"x" * 6000)) as fetch_archive, \
             patch.object(self.cog, "_deploy_files", return_value=[]), \
             patch.object(self.cog, "_deploy_dirs", return_value=[]), \
             patch.object(self.cog, "_write_deployed_commit") as write_commit_mock, \
             patch.object(self.cog, "_request_service_restart") as restart_mock, \
             patch("cogs.admin.asyncio.sleep", new=AsyncMock()) as sleep_mock, \
             patch("cogs.admin.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)), \
             patch("aiohttp.ClientSession") as session_cls, \
             patch("cogs.admin.zipfile.ZipFile", return_value=zip_mock), \
             patch("cogs.admin.Path.iterdir", return_value=[extracted_root]):
            fake_session = MagicMock()
            fake_session.__aenter__ = AsyncMock(return_value=fake_session)
            fake_session.__aexit__ = AsyncMock(return_value=None)
            session_cls.return_value = fake_session

            async def finish_install():
                write_commit_mock.assert_not_called()
                return b"", b"dependency install failed"

            proc.communicate.side_effect = finish_install
            if first_install_fails:
                proc.returncode = 1
                await self.cog.deploy_latest.callback(self.cog, ctx)
                write_commit_mock.assert_not_called()
                restart_mock.assert_not_called()
                assert "Deploy failed during dependency install" in ctx.send.await_args_list[-1].args[0]
                proc.returncode = 0
            await self.cog.deploy_latest.callback(self.cog, ctx)

        write_commit_mock.assert_called_once()
        for call in fetch_archive.await_args_list:
            assert call.args[1] == "https://codeload.github.com/xwhiptail/tinki-bot/zip/def5678"
        sleep_mock.assert_awaited_once_with(1)
        restart_mock.assert_called_once_with()
        assert ctx.send.await_args_list[-1].args[0] == "Deployed `def5678` — Ship it. Restarting... brb 👾"

    async def test_startup_message_includes_aws_cost_summary(self):
        content, report_text = await self._run_startup_report(cmd_results=[("pb", True, None)])

        assert "AWS cost" in content
        assert "AWS cost" in report_text

    async def test_startup_message_places_aws_cost_under_openai_balance(self):
        content, report_text = await self._run_startup_report(cmd_results=[("pb", True, None)])

        assert "✅ OpenAI: $1.23 remaining\n✅ AWS cost: AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30." in content
        assert "✅ OpenAI: $1.23 remaining" in content
        assert "AWS cost (Apr 2026): USD12.34 month-to-date, projected USD18.90 by Apr 30." in report_text

    async def test_startup_message_reports_command_availability_not_tests(self):
        content, report_text = await self._run_startup_report(cmd_results=[("pb", True, "available")])

        assert "Command availability" in content
        assert "Command Availability" in report_text
        assert "commands loaded only; startup does not execute them" not in content
        assert "commands loaded only; startup does not execute them" in report_text

    async def test_startup_message_uses_emoji_led_summary_lines_only(self):
        content, report_text = await self._run_startup_report()

        summary_lines = content.strip().splitlines()
        assert summary_lines[0] == "Bot restarted - running startup diagnostics..."
        startup_checks_index = summary_lines.index("Startup checks:")
        for line in summary_lines[startup_checks_index + 1:]:
            if not line:
                continue
            if line == "All systems fully operational.":
                continue
            assert line.startswith("✅") or line.startswith("🚨")

        assert "URL rewrite self-tests" in report_text
        assert "Local pytest suite" in report_text

    async def test_startup_report_carries_failures_into_summary_and_report(self):
        content, report_text = await self._run_startup_report(
            url_results=[("url", False, "broken rewrite rule")],
        )

        assert "Anomalies detected" not in content
        assert "🚨 url: broken rewrite rule" in content
        assert "🚨 url - broken rewrite rule" in report_text

    async def test_startup_report_includes_detail_for_passing_checks(self):
        content, report_text = await self._run_startup_report(
            cmd_results=[("pb", True, "command loaded")],
            pytest_results=[("pytest", True, "222 passed in 3.47s")],
        )

        assert "✅ pb - command loaded" in report_text
        assert "✅ pytest - 222 passed in 3.47s" in report_text
        assert "222 passed in 3.47s" not in content

    async def test_command_selftests_skip_retired_server_placeholders(self):
        invoked = []
        self.cog.bot.get_command = MagicMock(side_effect=lambda name: name)

        class DummyCtx:
            async def invoke(self, cmd):
                invoked.append(cmd)

            send = AsyncMock()

        await self.cog._run_command_selftests(DummyCtx())

        assert "minecraftstatus" not in invoked
        assert "minecraftserver" not in invoked
        assert "skyfactorystatus" not in invoked
        assert "skyfactoryserver" not in invoked
        assert "uptime" not in invoked

    async def test_command_selftests_skip_removed_persona_commands(self):
        invoked = []
        self.cog.bot.get_command = MagicMock(side_effect=lambda name: name)

        class DummyCtx:
            async def invoke(self, cmd):
                invoked.append(cmd)

            send = AsyncMock()

        await self.cog._run_command_selftests(DummyCtx())

        assert "listpersonas" not in invoked
        assert "erasememory" not in invoked
