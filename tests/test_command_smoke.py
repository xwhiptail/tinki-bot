import sys
import os
import pytest
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from tinki_test_support import (
    _build_command_smoke_cases,
    _registered_command_names,
)


class TestCommandSmokeMatrix:
    @pytest.mark.asyncio
    async def test_all_registered_commands_have_smoke_cases_and_invoke_cleanly(self, tmp_path, monkeypatch):
        smoke_cases = _build_command_smoke_cases(tmp_path, monkeypatch)
        registered = _registered_command_names()
        covered = set(smoke_cases)

        missing = sorted(registered - covered)
        unexpected = sorted(covered - registered)
        assert not missing and not unexpected, (
            "Command smoke matrix drifted.\n"
            f"Missing smoke cases: {missing}\n"
            f"Unexpected smoke cases: {unexpected}"
        )

        failures = []
        for command_name in sorted(registered):
            try:
                await smoke_cases[command_name]()
            except Exception as exc:
                failures.append(f"{command_name}: {type(exc).__name__}: {exc}")

        assert not failures, "Command smoke failures:\n" + "\n".join(failures)
