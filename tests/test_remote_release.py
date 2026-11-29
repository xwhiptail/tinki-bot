"""Exercise scripts/remote-release.sh against a fake app root and fake systemd."""

import os
import subprocess
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="bash release script")

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "remote-release.sh"
READY = "INFO:on_ready: cogs loaded = [{}]\n"


def _entrypoint(cogs):
    body = "".join(f"    'cogs.{c}',\n" for c in cogs)
    return f"COGS = [\n{body}]\n"


def _ready_line(names):
    return READY.format(", ".join(f"'{n}'" for n in names))


def _write_tree(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _fake_bin(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    log = tmp_path / "systemctl.log"
    scripts = {
        "systemctl": f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{log}"
case "$1" in
  show) echo 0 ;;
  is-active) echo active ;;
esac
exit 0
""",
        # Journal output comes from whichever code is live, so a broken release
        # never reports ready and a rolled-back one does.
        "journalctl": """#!/usr/bin/env bash
cat "$TINKI_APP_ROOT/repo/fake_journal.txt" 2>/dev/null
exit 0
""",
        "timeout": """#!/usr/bin/env bash
shift
exec "$@"
""",
        "fake-python": """#!/usr/bin/env bash
echo "staged pytest in $(pwd) data=$TINKI_DATA_DIR"
echo "3 passed"
exit "${FAKE_PYTEST_STATUS:-0}"
""",
    }
    for name, body in scripts.items():
        path = fakebin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    return fakebin, log


@pytest.fixture
def host(tmp_path):
    app = tmp_path / "app"
    _write_tree(app / "repo", {
        "tinki-bot.py": _entrypoint(["a", "b"]),
        "cogs/a.py": "OLD = True\n",
        "fake_journal.txt": _ready_line(["A", "B"]),
        ".deploy-commit": "oldcommit\n",
        "stray-from-old-deploy.txt": "x\n",
    })
    _write_tree(app / "data", {"scores.json": "[1, 2]\n"})
    fakebin, log = _fake_bin(tmp_path)
    env = dict(
        os.environ,
        PATH=f"{fakebin}:{os.environ['PATH']}",
        TINKI_APP_ROOT=str(app),
        TINKI_PYTHON=str(fakebin / "fake-python"),
        TINKI_SUDO="",
        TINKI_READY_TIMEOUT="2",
        TINKI_STABLE_SECONDS="0",
        TINKI_POLL_SECONDS="0.2",
    )
    return app, env, log, tmp_path


def _release(tmp_path, files, name="release.tar.gz"):
    src = tmp_path / f"src-{name}"
    _write_tree(src, files)
    archive = tmp_path / name
    with tarfile.open(archive, "w:gz") as tar:
        for path in sorted(src.rglob("*")):
            tar.add(path, arcname=str(path.relative_to(src)))
    return archive


def _run(archive, env, commit="newcommit1234"):
    return subprocess.run(["bash", str(SCRIPT), str(archive), commit],
                          env=env, capture_output=True, text=True, timeout=60)


GOOD = {
    "tinki-bot.py": _entrypoint(["a", "b"]),
    "cogs/a.py": "NEW = True\n",
    "fake_journal.txt": _ready_line(["A", "B"]),
}


def test_successful_release_swaps_code_and_keeps_rollback_and_data(host):
    app, env, log, tmp_path = host
    result = _run(_release(tmp_path, GOOD), env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[release] DEPLOYED newcomm" in result.stdout
    assert (app / "repo/cogs/a.py").read_text() == "NEW = True\n"
    assert (app / "repo/.deploy-commit").read_text() == "newcommit1234\n"
    assert not (app / "repo/stray-from-old-deploy.txt").exists()
    assert (app / "data/scores.json").read_text() == "[1, 2]\n"
    assert not list(app.glob("repo.prev.*")) and not list(app.glob("release.*"))
    assert len(list((app / "backup").glob("data_backup_*.tar.gz"))) == 1
    rollback = list((app / "backup").glob("release_rollback_*.tar.gz"))
    assert len(rollback) == 1 and rollback[0].stat().st_mode & 0o777 == 0o600
    with tarfile.open(rollback[0]) as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("cogs/a.py"))
        assert tar.extractfile(member).read() == b"OLD = True\n"
    assert "restart tinki-bot" in log.read_text()


def test_failing_staged_tests_leave_live_code_untouched_and_skip_restart(host):
    app, env, log, tmp_path = host
    env["FAKE_PYTEST_STATUS"] = "1"
    result = _run(_release(tmp_path, GOOD), env)

    assert result.returncode == 1
    assert "staged tests exited 1. Live code untouched" in result.stdout
    assert (app / "repo/cogs/a.py").read_text() == "OLD = True\n"
    assert (app / "repo/.deploy-commit").read_text() == "oldcommit\n"
    assert not log.exists() or "restart" not in log.read_text()
    assert not list(app.glob("release.*"))


def test_release_that_never_becomes_ready_is_rolled_back(host):
    app, env, log, tmp_path = host
    broken = dict(GOOD, **{"fake_journal.txt": "Traceback: boom\n"})
    result = _run(_release(tmp_path, broken), env)

    assert result.returncode == 1
    assert "timed out" in result.stdout
    assert "ROLLED BACK: previous code is live again" in result.stdout
    assert (app / "repo/cogs/a.py").read_text() == "OLD = True\n"
    assert (app / "repo/.deploy-commit").read_text() == "oldcommit\n"
    assert len(list(app.glob("repo.failed.*"))) == 1
    assert log.read_text().count("restart tinki-bot") == 2


def test_release_with_a_missing_cog_is_rolled_back(host):
    app, env, log, tmp_path = host
    missing = dict(GOOD, **{
        "tinki-bot.py": _entrypoint(["a", "b", "c"]),
        "fake_journal.txt": _ready_line(["A", "B"]),
    })
    result = _run(_release(tmp_path, missing), env)

    assert result.returncode == 1
    assert "on_ready reported 2 cogs, expected 3" in result.stdout
    assert "ROLLED BACK" in result.stdout
    assert (app / "repo/cogs/a.py").read_text() == "OLD = True\n"
