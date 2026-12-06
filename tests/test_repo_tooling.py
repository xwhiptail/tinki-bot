import sys
import os
import stat
import shutil
import subprocess
import importlib.util
import warnings
from pathlib import Path
import pytest
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX permissions/paths (runs on the EC2 host)")
from unittest.mock import MagicMock
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from utils.runtime_bootstrap import (
    ensure_group_writable_venv,
    normalize_group_write_permissions,
    prepare_fuzzywuzzy_runtime,
    read_requirement_spec,
    venv_root_from_executable,
)
from utils.warning_filters import suppress_fuzzywuzzy_sequence_matcher_warning


class TestNoMojibake:
    def test_repo_has_no_mojibake(self):
        import importlib.util, pathlib
        spec = importlib.util.spec_from_file_location(
            "scan_mojibake",
            pathlib.Path(__file__).resolve().parent.parent / "scripts" / "scan_mojibake.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        root = str(pathlib.Path(__file__).resolve().parent.parent)
        hits = mod.scan(root)
        assert hits == [], f"Mojibake found:\n" + "\n".join(
            f"  {p}:{ln} [{lbl}]: {snip}" for p, ln, lbl, snip in hits
        )


class TestRemoteCommonScript:
    @posix_only
    def test_remote_copy_recursive_streams_tar_instead_of_scp(self, tmp_path):
        project_root = tmp_path / "project"
        scripts_dir = project_root / "scripts"
        scripts_dir.mkdir(parents=True)
        shutil.copyfile(
            Path(__file__).resolve().parent.parent / "scripts" / "remote-common.sh",
            scripts_dir / "remote-common.sh",
        )

        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        logs_dir = tmp_path / "logs"
        logs_dir.mkdir()

        def _write_tool(name: str, body: str):
            path = fakebin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)

        _write_tool(
            "scp",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'scp.log'}"
exit 0
""",
        )
        _write_tool(
            "ssh",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'ssh.log'}"
cat >/dev/null
exit 0
""",
        )
        _write_tool(
            "tar",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'tar.log'}"
cat >/dev/null
exit 0
""",
        )
        _write_tool(
            "find",
            f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / 'find.log'}"
printf './example.py\\0'
exit 0
""",
        )

        source_dir = tmp_path / "cogs"
        source_dir.mkdir()
        (source_dir / "example.py").write_text("print('ok')\n", encoding="utf-8")

        env = os.environ.copy()
        env["PATH"] = f"{fakebin}:{env['PATH']}"
        env["TINKI_EC2_HOST"] = "example-host"
        env["TINKI_EC2_USER"] = "deploy-user"
        env["TINKI_EC2_KEY_PATH"] = "/tmp/test-key.pem"

        script = f"""
set -euo pipefail
source "{scripts_dir / 'remote-common.sh'}"
remote_copy "{source_dir}" "/remote/repo/" true
"""
        subprocess.run(["bash", "-c", script], check=True, env=env, cwd=project_root)

        scp_log = (logs_dir / "scp.log")
        assert not scp_log.exists() or scp_log.read_text(encoding="utf-8").strip() == ""

        find_log = (logs_dir / "find.log").read_text(encoding="utf-8")
        assert find_log.startswith(". ")
        assert "-type f" in find_log
        assert "-type l" in find_log
        assert "__pycache__" in find_log
        assert ".pytest_cache" in find_log
        assert "._*" in find_log
        assert ".DS_Store" in find_log

        tar_log = (logs_dir / "tar.log").read_text(encoding="utf-8")
        assert f"-C {source_dir}" in tar_log
        assert "--format=ustar" in tar_log
        assert "--null -T -" in tar_log
        assert "-cf -" in tar_log

        ssh_log = (logs_dir / "ssh.log").read_text(encoding="utf-8")
        assert "deploy-user@example-host" in ssh_log
        assert "tar -xmf -" in ssh_log
        assert "--overwrite" in ssh_log
        assert "--no-same-permissions" in ssh_log
        assert "-C /remote/repo/cogs" in ssh_log

    @posix_only
    def test_remote_copy_file_replaces_destination_before_using_scp(self, tmp_path):
        project_root = tmp_path / "project"
        scripts_dir = project_root / "scripts"
        scripts_dir.mkdir(parents=True)
        shutil.copyfile(
            Path(__file__).resolve().parent.parent / "scripts" / "remote-common.sh",
            scripts_dir / "remote-common.sh",
        )

        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        logs_dir = tmp_path / "logs"
        logs_dir.mkdir()

        for name in ("scp", "ssh"):
            body = f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "{logs_dir / f'{name}.log'}"
exit 0
"""
            path = fakebin / name
            path.write_text(body, encoding="utf-8")
            path.chmod(0o755)

        source_file = tmp_path / "README.md"
        source_file.write_text("hello\n", encoding="utf-8")

        env = os.environ.copy()
        env["PATH"] = f"{fakebin}:{env['PATH']}"
        env["TINKI_EC2_HOST"] = "example-host"
        env["TINKI_EC2_USER"] = "deploy-user"
        env["TINKI_EC2_KEY_PATH"] = "/tmp/test-key.pem"

        script = f"""
set -euo pipefail
source "{scripts_dir / 'remote-common.sh'}"
remote_copy "{source_file}" "/remote/repo/"
"""
        subprocess.run(["bash", "-c", script], check=True, env=env, cwd=project_root)

        scp_log = (logs_dir / "scp.log").read_text(encoding="utf-8")
        assert str(source_file) in scp_log
        assert "deploy-user@example-host:/remote/repo/" in scp_log

        ssh_log = (logs_dir / "ssh.log").read_text(encoding="utf-8")
        assert "deploy-user@example-host" in ssh_log
        assert "rm -f /remote/repo/README.md" in ssh_log


class TestDeployScripts:
    ROOT = Path(__file__).resolve().parent.parent

    def _read(self, name):
        return (self.ROOT / name).read_text(encoding="utf-8")

    @pytest.mark.parametrize("name", ["deploy-ec2.sh", "deploy-ec2.ps1"])
    def test_deploy_ships_the_committed_release_including_deploy_helpers(self, name):
        script = self._read(name)

        assert '"deploy-ec2.sh"' in script
        assert '"deploy-ec2.ps1"' in script
        assert "archive --format=tar.gz" in script
        assert ":scripts/remote-release.sh" in script
        assert "remote-release.sh' '" in script or 'remote-release.sh") $(printf' in script
        # Live code is only replaced by the release script, never copied over in place.
        assert "systemctl restart" not in script

    def test_windows_deploy_preserves_lf_line_endings_in_release_archive(self):
        ps1 = self._read("deploy-ec2.ps1")
        gitattributes = self._read(".gitattributes")

        assert "core.autocrlf=false" in ps1
        assert "*.sh text eol=lf" in gitattributes

    def test_release_script_normalizes_permissions_for_service_user(self):
        script = self._read("scripts/remote-release.sh")

        assert "chmod 2775" in script
        assert "chmod g+rws" in script
        assert "chmod g+rw" in script
        assert ".deploy-commit" in script

    def test_release_script_data_snapshot_reads_service_only_files_and_stays_private(self):
        # data/ holds 0600 files owned by the service user (e.g. ai_spend.sqlite3);
        # a plain tar as the deploy user aborts the whole deploy.
        script = self._read("scripts/remote-release.sh")

        assert 'priv tar -czf "$BACKUP/data_backup_$ts.tar.gz"' in script
        assert 'priv chmod 600 "$BACKUP/data_backup_$ts.tar.gz"' in script
        assert 'keep_newest "$BACKUP"/data_backup_*.tar.gz' in script


class TestWarningConfig:
    def test_requirements_include_fuzzywuzzy_speedup(self):
        requirements = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text(encoding="utf-8")

        assert "python-Levenshtein" in requirements

    def test_pytest_ini_filters_known_third_party_warning_noise(self):
        pytest_ini = (Path(__file__).resolve().parent.parent / "pytest.ini").read_text(encoding="utf-8")

        assert "filterwarnings" in pytest_ini
        assert "matplotlib\\._fontconfig_pattern" in pytest_ini
        assert "Using slow pure-python SequenceMatcher" in pytest_ini
        assert "audioop" in pytest_ini

    def test_runtime_filter_suppresses_fuzzywuzzy_speedup_warning(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            suppress_fuzzywuzzy_sequence_matcher_warning()
            exec(
                'warnings.warn("Using slow pure-python SequenceMatcher. Install python-Levenshtein to remove this warning", UserWarning)',
                {"__name__": "fuzzywuzzy.fuzz", "warnings": warnings},
            )

        assert not any(
            item.category is UserWarning and "Using slow pure-python SequenceMatcher" in str(item.message)
            for item in caught
        )

    def test_runtime_filter_keeps_other_user_warnings_visible(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            suppress_fuzzywuzzy_sequence_matcher_warning()
            exec(
                'warnings.warn("different warning", UserWarning)',
                {"__name__": "fuzzywuzzy.fuzz", "warnings": warnings},
            )

        assert len(caught) == 1
        assert str(caught[0].message) == "different warning"


class TestRuntimeBootstrap:
    @posix_only
    def test_venv_root_from_executable_preserves_virtualenv_path(self, tmp_path):
        venv_python = tmp_path / "myenv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True)
        os.symlink("/usr/bin/python3", venv_python)

        assert venv_root_from_executable(str(venv_python)) == tmp_path / "myenv"

    def test_read_requirement_spec_returns_pinned_package(self, tmp_path):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text("fuzzywuzzy==0.18.0\npython-Levenshtein==0.26.1\n", encoding="utf-8")

        assert read_requirement_spec(requirements) == "python-Levenshtein==0.26.1"

    @posix_only
    def test_normalize_group_write_permissions_updates_tree(self, tmp_path):
        venv_root = tmp_path / "myenv"
        bin_dir = venv_root / "bin"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        package_file = site_packages / "pkg.py"
        script_file = bin_dir / "tool"

        site_packages.mkdir(parents=True)
        bin_dir.mkdir(parents=True)
        package_file.write_text("value = 1\n", encoding="utf-8")
        script_file.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

        os.chmod(venv_root, 0o755)
        os.chmod(bin_dir, 0o755)
        os.chmod(site_packages, 0o755)
        os.chmod(package_file, 0o644)
        os.chmod(script_file, 0o755)

        changed = normalize_group_write_permissions(venv_root)

        assert changed >= 4
        assert stat.S_IWGRP & venv_root.stat().st_mode
        assert stat.S_ISGID & venv_root.stat().st_mode
        assert stat.S_IWGRP & site_packages.stat().st_mode
        assert stat.S_IWGRP & package_file.stat().st_mode
        assert stat.S_IXGRP & script_file.stat().st_mode

    @posix_only
    def test_ensure_group_writable_venv_skips_when_already_writable(self, tmp_path):
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True)
        os.chmod(venv_root, 0o2775)
        os.chmod(venv_root / "lib", 0o2775)
        os.chmod(venv_root / "lib" / "python3.11", 0o2775)
        os.chmod(site_packages, 0o2775)

        assert ensure_group_writable_venv(venv_root, site_packages) == 0

    @posix_only
    def test_prepare_fuzzywuzzy_runtime_normalizes_repo_permissions(self, tmp_path, monkeypatch):
        repo_root = tmp_path / "repo"
        utils_dir = repo_root / "utils"
        requirements = repo_root / "requirements.txt"
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        utils_dir.mkdir(parents=True)
        site_packages.mkdir(parents=True)
        requirements.write_text("python-Levenshtein==0.26.1\n", encoding="utf-8")
        os.chmod(repo_root, 0o755)
        os.chmod(utils_dir, 0o755)
        os.chmod(venv_root, 0o2775)
        os.chmod(venv_root / "lib", 0o2775)
        os.chmod(venv_root / "lib" / "python3.11", 0o2775)
        os.chmod(site_packages, 0o2775)

        monkeypatch.setattr("utils.runtime_bootstrap._BOOTSTRAP_COMPLETED", False)
        monkeypatch.setattr("utils.runtime_bootstrap.optional_speedup_installed", lambda: True)

        prepare_fuzzywuzzy_runtime(
            requirements_path=requirements,
            repo_root=repo_root,
            venv_root=venv_root,
            site_packages_dir=site_packages,
        )

        assert stat.S_IWGRP & repo_root.stat().st_mode
        assert stat.S_ISGID & repo_root.stat().st_mode
        assert stat.S_IWGRP & utils_dir.stat().st_mode
        assert stat.S_ISGID & utils_dir.stat().st_mode

    def test_prepare_fuzzywuzzy_runtime_installs_missing_speedup(self, tmp_path, monkeypatch):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text("python-Levenshtein==0.26.1\n", encoding="utf-8")
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True)
        os.chmod(venv_root, 0o755)
        os.chmod(venv_root / "lib", 0o755)
        os.chmod(venv_root / "lib" / "python3.11", 0o755)
        os.chmod(site_packages, 0o755)

        install_calls = []

        monkeypatch.setattr("utils.runtime_bootstrap._BOOTSTRAP_COMPLETED", False)
        monkeypatch.setattr("utils.runtime_bootstrap.optional_speedup_installed", lambda: False)

        def fake_install(package_spec, *, repo_root, timeout):
            install_calls.append((package_spec, repo_root, timeout))
            return True, "installed"

        monkeypatch.setattr("utils.runtime_bootstrap.install_optional_speedup", fake_install)

        prepare_fuzzywuzzy_runtime(
            requirements_path=requirements,
            venv_root=venv_root,
            site_packages_dir=site_packages,
            timeout=5,
        )

        assert install_calls
        assert install_calls[0][0] == "python-Levenshtein==0.26.1"
        assert stat.S_IWGRP & site_packages.stat().st_mode

    def test_prepare_fuzzywuzzy_runtime_skips_install_when_speedup_exists(self, tmp_path, monkeypatch):
        requirements = tmp_path / "requirements.txt"
        requirements.write_text("python-Levenshtein==0.26.1\n", encoding="utf-8")
        venv_root = tmp_path / "myenv"
        site_packages = venv_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True)
        os.chmod(venv_root, 0o2775)
        os.chmod(venv_root / "lib", 0o2775)
        os.chmod(venv_root / "lib" / "python3.11", 0o2775)
        os.chmod(site_packages, 0o2775)

        monkeypatch.setattr("utils.runtime_bootstrap._BOOTSTRAP_COMPLETED", False)
        monkeypatch.setattr("utils.runtime_bootstrap.optional_speedup_installed", lambda: True)
        install_mock = MagicMock()
        monkeypatch.setattr("utils.runtime_bootstrap.install_optional_speedup", install_mock)

        prepare_fuzzywuzzy_runtime(
            requirements_path=requirements,
            venv_root=venv_root,
            site_packages_dir=site_packages,
        )

        install_mock.assert_not_called()
