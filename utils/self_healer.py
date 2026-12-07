"""Staged AI self-healing helpers with strict path, test, and rollback guards."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from typing import Iterable, List, Optional

import aiohttp

TRACEBACK_FILE_PATTERN = re.compile(r'File "([^"]+)", line (\d+)')
CODE_CHANGE_ACTION_PATTERN = re.compile(
    r"\b(?:write|add|put|edit|modify|update|change|implement|create|remove|delete|fix)\b",
    re.IGNORECASE,
)
CODE_CHANGE_TARGET_PATTERN = re.compile(
    r"\b(?:your\s+code|the\s+code|your\s+repo|your\s+bot|(?:a|an)\s+(?:[a-z0-9_!-]+\s+){0,3}commands?|cogs/\S+|utils/\S+|config\.py|tinki-bot\.py)\b",
    re.IGNORECASE,
)
CODE_QUESTION_PREFIX_PATTERN = re.compile(
    r"^\s*(?:how\s+does|how\s+do|what\s+does|explain|why\s+does|can\s+you\s+explain)\b",
    re.IGNORECASE,
)
PROTECTED_SELF_HEAL_FILES = frozenset({
    "cogs/self_heal.py",
    "utils/self_healer.py",
    "tests/test_self_heal.py",
})
STAGE_IGNORE_NAMES = frozenset({
    ".git",
    ".venv",
    "venv",
    "data",
    "__pycache__",
    ".pytest_cache",
})


@dataclass(frozen=True)
class PatchEdit:
    path: str
    search: str
    replace: str


@dataclass(frozen=True)
class FixProposal:
    diagnosis: str
    edits: List[PatchEdit]


@dataclass(frozen=True)
class StageTestResult:
    passed: bool
    summary: str
    output_tail: str = ""


def normalize_rel_path(rel_path: str) -> str:
    return str(rel_path or "").strip().replace("\\", "/").lstrip("./")


def is_code_change_request(text: str) -> bool:
    """Return True when a pinged message explicitly asks Tinki to edit/add to her own code."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned or CODE_QUESTION_PREFIX_PATTERN.match(cleaned):
        return False
    return bool(CODE_CHANGE_ACTION_PATTERN.search(cleaned) and CODE_CHANGE_TARGET_PATTERN.search(cleaned))


def gather_code_change_context(request_text: str, repo_root: Path, max_files: int = 3, max_lines: int = 160) -> str:
    """Select the most relevant editable Python files in repo_root for a code-change prompt."""
    tokens = {tok for tok in re.findall(r"[a-z0-9_]{3,}", (request_text or "").lower())}
    candidates: List[Path] = []
    for fixed in ("tinki-bot.py", "config.py"):
        p = repo_root / fixed
        if p.is_file():
            candidates.append(p)
    for folder in ("cogs", "utils"):
        folder_path = repo_root / folder
        if folder_path.is_dir():
            candidates.extend(sorted(folder_path.glob("*.py")))

    scored: List[tuple[int, str, Path]] = []
    for path in candidates:
        rel = path.relative_to(repo_root).as_posix()
        if rel in PROTECTED_SELF_HEAL_FILES:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            continue
        lowered_content = content.lower()
        lowered_rel = rel.lower()
        score = sum(3 for tok in tokens if tok in lowered_rel) + sum(1 for tok in tokens if tok in lowered_content)
        if rel == "cogs/utility.py":
            score += 1  # Good default home for general new !commands.
        scored.append((score, rel, path))

    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = scored[:max_files]
    sections: List[str] = []
    for _, rel, path in chosen:
        lines = path.read_text(encoding="utf-8").splitlines()[:max_lines]
        numbered = [f"{idx + 1}: {line}" for idx, line in enumerate(lines)]
        sections.append(f"### {rel}\n" + "\n".join(numbered))
    readme_path = repo_root / "README.md"
    if readme_path.is_file():
        readme_lines = readme_path.read_text(encoding="utf-8").splitlines()
        tail_start = max(0, len(readme_lines) - 60)
        numbered_readme = [f"{tail_start + idx + 1}: {line}" for idx, line in enumerate(readme_lines[tail_start:])]
        sections.append("### README.md (tail)\n" + "\n".join(numbered_readme))
    return "\n\n".join(sections)


def is_allowed_patch_path(
    rel_path: str,
    repo_root: Path,
    *,
    allow_new: bool = False,
    allow_docs: bool = False,
) -> bool:
    """Allow edits only to bot Python modules/tests (and docs when enabled), never self-heal or secrets."""
    norm = normalize_rel_path(rel_path)
    if not norm or norm.startswith("/") or ".." in Path(norm).parts:
        return False
    if norm in PROTECTED_SELF_HEAL_FILES:
        return False
    allowed_exact = {"tinki-bot.py", "config.py"}
    if allow_docs:
        allowed_exact |= {"README.md", "docs/internals.md"}
    if norm not in allowed_exact and not (
        norm.startswith(("cogs/", "utils/", "tests/")) and norm.endswith(".py")
    ):
        return False
    candidate = (repo_root / norm).resolve()
    try:
        candidate.relative_to(repo_root.resolve())
    except ValueError:
        return False
    if candidate.is_file():
        return True
    return allow_new and norm.startswith(("cogs/", "utils/", "tests/")) and norm.endswith(".py")


def traceback_signature(tb_text: str, repo_root: Path) -> str:
    """Return a short stable hash for the exception type and last repo frame."""
    lines = [line.strip() for line in (tb_text or "").splitlines() if line.strip()]
    exc_line = lines[-1] if lines else "unknown"
    repo_resolved = repo_root.resolve()
    last_frame = ""
    for match in TRACEBACK_FILE_PATTERN.finditer(tb_text or ""):
        file_path, line_no = match.group(1), match.group(2)
        try:
            rel = Path(file_path).resolve().relative_to(repo_resolved).as_posix()
        except ValueError:
            continue
        last_frame = f"{rel}:{line_no}"
    raw = f"{exc_line}|{last_frame}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def extract_traceback_context(tb_text: str, repo_root: Path, radius: int = 30) -> str:
    """Collect numbered source snippets for repo frames mentioned in tb_text."""
    repo_resolved = repo_root.resolve()
    seen: set[str] = set()
    sections: List[str] = []
    for match in TRACEBACK_FILE_PATTERN.finditer(tb_text or ""):
        file_path, line_str = match.group(1), match.group(2)
        try:
            resolved = Path(file_path).resolve()
            rel = resolved.relative_to(repo_resolved).as_posix()
        except ValueError:
            continue
        if rel in seen or not resolved.is_file():
            continue
        seen.add(rel)
        try:
            all_lines = resolved.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        center = max(1, int(line_str))
        start = max(1, center - radius)
        end = min(len(all_lines), center + radius)
        numbered = [f"{idx}: {all_lines[idx - 1]}" for idx in range(start, end + 1)]
        sections.append(f"### {rel} (lines {start}-{end})\n" + "\n".join(numbered))
        if len(sections) >= 4:
            break
    return "\n\n".join(sections)


def _added_command_names(added_text: str) -> set[str]:
    names: set[str] = set()
    for match in re.finditer(r"@commands\.command\(([^)]*)\)", added_text):
        name_match = re.search(r"name\s*=\s*['\"]([A-Za-z0-9_]+)['\"]", match.group(1))
        if name_match:
            names.add(name_match.group(1).lower())
    for match in re.finditer(r"@commands\.command(?:\([^)]*\))?\s*\n\s*async\s+def\s+([A-Za-z0-9_]+)\s*\(", added_text):
        names.add(match.group(1).lower())
    return names


def parse_fix_payload(
    raw_text: str,
    repo_root: Path,
    *,
    additive_only: bool = False,
    existing_commands: Iterable[str] = (),
) -> Optional[FixProposal]:
    """Parse and validate a JSON fix/feature proposal against repo_root."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not data.get("can_fix"):
        return None
    diagnosis = str(data.get("diagnosis") or "").strip()
    raw_edits = data.get("edits")
    if not diagnosis or not isinstance(raw_edits, list) or not raw_edits or len(raw_edits) > 6:
        return None

    existing_cmd_set = {str(cmd).lower() for cmd in existing_commands}
    edits: List[PatchEdit] = []
    for item in raw_edits:
        if not isinstance(item, dict):
            return None
        norm_path = normalize_rel_path(str(item.get("path") or ""))
        search = item.get("search")
        replace = item.get("replace")
        if (
            not is_allowed_patch_path(
                norm_path,
                repo_root,
                allow_new=additive_only,
                allow_docs=additive_only,
            )
            or not isinstance(search, str)
            or not isinstance(replace, str)
        ):
            return None
        target_path = repo_root / norm_path
        if not target_path.exists():
            if not additive_only or search != "" or not replace.strip():
                return None
            added_text = replace
        else:
            if not search:
                return None
            target_text = target_path.read_text(encoding="utf-8")
            if target_text.count(search) != 1:
                return None
            if additive_only and (search not in replace or replace == search):
                return None
            added_text = replace.replace(search, "", 1)

        if additive_only and existing_cmd_set:
            if _added_command_names(added_text) & existing_cmd_set:
                return None
        edits.append(PatchEdit(path=norm_path, search=search, replace=replace))
    return FixProposal(diagnosis=diagnosis[:400], edits=edits)


def apply_edits_to_tree(root: Path, edits: Iterable[PatchEdit]) -> List[Path]:
    """Apply validated search/replace edits (or new files) under root."""
    modified: List[Path] = []
    for edit in edits:
        target = root / edit.path
        if edit.search == "" and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(edit.replace, encoding="utf-8")
            modified.append(target)
            continue
        content = target.read_text(encoding="utf-8")
        if content.count(edit.search) != 1:
            raise ValueError(f"Edit target not unique in {edit.path}")
        updated = content.replace(edit.search, edit.replace, 1)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(updated)
            os.chmod(tmp_name, target.stat().st_mode & 0o777)
            os.replace(tmp_name, target)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        modified.append(target)
    return modified


def _copy_stage_tree(repo_root: Path, stage_root: Path) -> None:
    def _ignore(_dir: str, names: List[str]) -> set[str]:
        return {name for name in names if name in STAGE_IGNORE_NAMES}

    shutil.copytree(repo_root, stage_root, ignore=_ignore, dirs_exist_ok=True)


async def stage_and_test_fix(
    repo_root: Path,
    edits: List[PatchEdit],
    timeout_seconds: int = 120,
) -> StageTestResult:
    """Copy repo to a temp directory, apply edits, and run pytest -q."""
    with tempfile.TemporaryDirectory(prefix="tinki-selfheal-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        stage_repo = tmp_path / "repo"
        stage_data = tmp_path / "data"
        stage_data.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(_copy_stage_tree, repo_root, stage_repo)
        await asyncio.to_thread(apply_edits_to_tree, stage_repo, edits)

        env = os.environ.copy()
        env["TINKI_DATA_DIR"] = str(stage_data)
        env["PYTHONUNBUFFERED"] = "1"
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "pytest",
                "-q",
                cwd=str(stage_repo),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return StageTestResult(False, f"staged pytest timed out after {timeout_seconds}s")
        except Exception as exc:
            return StageTestResult(False, f"unable to run staged pytest: {type(exc).__name__}: {exc}")

        out_text = stdout.decode("utf-8", errors="replace").strip()
        err_text = stderr.decode("utf-8", errors="replace").strip()
        lines = [line for line in (out_text.splitlines() + err_text.splitlines()) if line.strip()]
        tail = "\n".join(lines[-25:])
        summary = lines[-1] if lines else f"exit code {proc.returncode}"
        return StageTestResult(proc.returncode == 0, summary[:200], tail)


def backup_and_apply_fix(
    repo_root: Path,
    backup_root: Path,
    edits: List[PatchEdit],
    max_backups: int = 5,
) -> Path:
    """Back up edited live files under backup_root/<timestamp>, apply edits, and prune old backups."""
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    backup_path = backup_root / stamp
    backup_path.mkdir(parents=True, exist_ok=True)

    seen: set[str] = set()
    for edit in edits:
        if edit.path in seen:
            continue
        seen.add(edit.path)
        src = repo_root / edit.path
        if src.is_file():
            dst = backup_path / edit.path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    apply_edits_to_tree(repo_root, edits)

    backups = sorted(
        (entry for entry in backup_root.iterdir() if entry.is_dir()),
        key=lambda p: p.name,
        reverse=True,
    )
    for stale in backups[max_backups:]:
        shutil.rmtree(stale, ignore_errors=True)
    return backup_path


def restore_backup(repo_root: Path, backup_path: Path) -> List[str]:
    """Restore backed-up files from backup_path into repo_root."""
    if not backup_path.is_dir():
        return []
    restored: List[str] = []
    for item in backup_path.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(backup_path).as_posix()
        if not is_allowed_patch_path(rel, repo_root):
            continue
        target = repo_root / rel
        shutil.copy2(item, target)
        restored.append(rel)
    return restored


def _github_owner_repo(repo_url: str) -> Optional[str]:
    match = re.search(r"github\.com[:/]([^/]+/[^/.\s]+?)(?:\.git)?/?$", (repo_url or "").strip())
    return match.group(1) if match else None


async def push_edits_to_github(
    repo_root: Path,
    edits: List[PatchEdit],
    commit_message: str,
    repo_url: str,
    branch: str = "main",
) -> tuple[bool, str]:
    """Push modified/new files to GitHub main via Contents API before deploying."""
    token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    if not token:
        return False, "GITHUB_TOKEN not set"
    owner_repo = _github_owner_repo(repo_url)
    if not owner_repo:
        return False, "invalid GITHUB_REPO_URL"

    with tempfile.TemporaryDirectory(prefix="tinki-gh-") as tmp_dir:
        stage_repo = Path(tmp_dir) / "repo"
        await asyncio.to_thread(_copy_stage_tree, repo_root, stage_repo)
        await asyncio.to_thread(apply_edits_to_tree, stage_repo, edits)

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "tinki-bot-self-heal",
        }
        unique_paths = sorted({edit.path for edit in edits})
        try:
            async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as session:
                for rel_path in unique_paths:
                    api_url = f"https://api.github.com/repos/{owner_repo}/contents/{rel_path}"
                    sha = None
                    async with session.get(api_url, params={"ref": branch}) as get_resp:
                        if get_resp.status == 200:
                            payload = await get_resp.json()
                            sha = payload.get("sha")
                        elif get_resp.status != 404:
                            return False, f"GitHub GET {rel_path} HTTP {get_resp.status}"

                    content_bytes = (stage_repo / rel_path).read_bytes()
                    body = {
                        "message": f"{commit_message} ({rel_path})",
                        "content": base64.b64encode(content_bytes).decode("ascii"),
                        "branch": branch,
                    }
                    if sha:
                        body["sha"] = sha
                    async with session.put(api_url, json=body) as put_resp:
                        if put_resp.status not in (200, 201):
                            return False, f"GitHub PUT {rel_path} HTTP {put_resp.status}"
        except Exception as exc:
            return False, f"GitHub sync error: {type(exc).__name__}"
    return True, f"pushed {len(unique_paths)} file(s) to GitHub {branch}"
