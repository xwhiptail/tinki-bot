"""Keep the test suite away from the bot's real data.

The bot runs this suite at startup with its production environment, where
TINKI_DATA_DIR points at the live data folder. config.py reads that variable
once, at import time, so it has to be redirected here, before any test module
imports config. Without this, tests overwrote live conversations.json and
filled ai_memory.json with MagicMock users on every restart.
"""

import atexit
import os
import shutil
import tempfile

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="tinki-test-data-")
os.environ["TINKI_DATA_DIR"] = _TEST_DATA_DIR
os.environ.pop("GITHUB_TOKEN", None)
os.environ.pop("GH_TOKEN", None)
atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)

import sys

import pytest


@pytest.fixture(autouse=True)
def isolate_bowling_scores_file(tmp_path, monkeypatch):
    import config  # after TINKI_DATA_DIR is redirected above

    scores_file = tmp_path / "scores.json"
    scores_file.write_text("[]", encoding="utf-8")

    monkeypatch.setattr(config, "SCORES_FILE", str(scores_file), raising=False)

    if "cogs.bowling" in sys.modules:
        bowling_module = sys.modules["cogs.bowling"]
        monkeypatch.setattr(bowling_module, "SCORES_FILE", str(scores_file), raising=False)
        monkeypatch.setattr(bowling_module, "LEGACY_SCORES_FILES", [], raising=False)

    return scores_file


@pytest.fixture(autouse=True)
def isolate_reminders_database_file(tmp_path, monkeypatch):
    import config  # after TINKI_DATA_DIR is redirected above

    db_file = tmp_path / "reminders.db"

    monkeypatch.setattr(config, "DATABASE_FILE", str(db_file), raising=False)

    if "cogs.reminders" in sys.modules:
        reminders_module = sys.modules["cogs.reminders"]
        monkeypatch.setattr(reminders_module, "DATABASE_FILE", str(db_file), raising=False)

    return db_file


@pytest.fixture(autouse=True)
def isolate_emote_vault_files(tmp_path, monkeypatch):
    import config  # after TINKI_DATA_DIR is redirected above

    vault_file = tmp_path / "emote_vault.json"
    vault_dir = tmp_path / "emote_vault"
    gif_file = tmp_path / "gif_cache.json"
    gif_dir = tmp_path / "gif_cache"
    backfill_file = tmp_path / "media_backfill_state.json"
    grinding_file = tmp_path / "grinding_state.json"

    monkeypatch.setattr(config, "EMOTE_VAULT_FILE", str(vault_file), raising=False)
    monkeypatch.setattr(config, "EMOTE_VAULT_DIR", vault_dir, raising=False)
    monkeypatch.setattr(config, "GIF_CACHE_FILE", str(gif_file), raising=False)
    monkeypatch.setattr(config, "GIF_CACHE_DIR", gif_dir, raising=False)
    monkeypatch.setattr(config, "MEDIA_BACKFILL_FILE", str(backfill_file), raising=False)
    monkeypatch.setattr(config, "GRINDING_STATE_FILE", str(grinding_file), raising=False)

    if "cogs.emotes" in sys.modules:
        emotes_module = sys.modules["cogs.emotes"]
        monkeypatch.setattr(emotes_module, "EMOTE_VAULT_FILE", str(vault_file), raising=False)
        monkeypatch.setattr(emotes_module, "EMOTE_VAULT_DIR", vault_dir, raising=False)
        monkeypatch.setattr(emotes_module, "GIF_CACHE_FILE", str(gif_file), raising=False)
        monkeypatch.setattr(emotes_module, "GIF_CACHE_DIR", gif_dir, raising=False)
        monkeypatch.setattr(emotes_module, "MEDIA_BACKFILL_FILE", str(backfill_file), raising=False)
        monkeypatch.setattr(emotes_module, "GRINDING_STATE_FILE", str(grinding_file), raising=False)

    return vault_file, vault_dir
