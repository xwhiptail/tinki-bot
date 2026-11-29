import json
import os
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from PIL import Image

from cogs.bowling import render_distribution_graph, render_scores_graph
from cogs.tracking import Tracking
from utils.atomic_json import write_json_atomic


@pytest.fixture
def store(tmp_path):
    # A dedicated folder: conftest's autouse fixtures also write into tmp_path.
    path = tmp_path / "store"
    path.mkdir()
    return path


def test_write_json_atomic_round_trips_utf8(store):
    target = store / "nested" / "personas.json"
    write_json_atomic(target, {"name": "Tinki ✨"}, ensure_ascii=False, indent=4)
    assert target.read_text(encoding="utf-8") == '{\n    "name": "Tinki ✨"\n}'
    assert list(target.parent.iterdir()) == [target]


def test_write_json_atomic_keeps_old_file_when_serialization_fails(store):
    target = store / "pity.json"
    target.write_text('{"old": 1}', encoding="utf-8")
    with pytest.raises(TypeError):
        write_json_atomic(target, {"bad": object()})
    assert json.loads(target.read_text(encoding="utf-8")) == {"old": 1}
    assert list(store.iterdir()) == [target]


def test_write_json_atomic_keeps_old_file_when_write_fails(store):
    target = store / "scores.json"
    target.write_text("[1, 2, 3]", encoding="utf-8")
    with patch("utils.atomic_json.os.fsync", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            write_json_atomic(target, [4, 5, 6])
    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2, 3]
    assert list(store.iterdir()) == [target]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_write_json_atomic_preserves_existing_mode(store):
    target = store / "memory.json"
    target.write_text("{}", encoding="utf-8")
    os.chmod(target, 0o640)
    write_json_atomic(target, {"a": 1})
    assert target.stat().st_mode & 0o777 == 0o640


def _assert_png(path):
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size[0] > 0 and image.size[1] > 0


def test_bowling_graphs_render_png_from_worker_thread(tmp_path):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    scores = [(100 + i * 3, start + timedelta(days=i * 10)) for i in range(12)]
    errors = []

    def render():
        try:
            render_scores_graph(scores, str(tmp_path / "scores.png"))
            render_distribution_graph([s for s, _ in scores], str(tmp_path / "dist.png"))
        except Exception as exc:  # surfaced below
            errors.append(exc)

    thread = threading.Thread(target=render)
    thread.start()
    thread.join()
    assert errors == []
    _assert_png(tmp_path / "scores.png")
    _assert_png(tmp_path / "dist.png")


def test_tracking_cumulative_graph_renders_png(tmp_path, monkeypatch):
    monkeypatch.setattr("cogs.tracking.DATA_DIR", tmp_path)
    cog = Tracking.__new__(Tracking)
    data = [{"timestamp": (datetime(2024, 1, 1) + timedelta(days=i)).isoformat()} for i in range(5)]
    path = cog._build_cumulative_graph(data, "Test", "Date", datetime(2023, 12, 1), "cumulative.png")
    _assert_png(path)


@pytest.mark.parametrize("error, logged", [(TimeoutError(), False), (RuntimeError("save failed"), True)])
async def test_bowling_undo_window_logs_only_unexpected_errors(error, logged, caplog):
    from unittest.mock import AsyncMock, MagicMock
    from cogs.bowling import Bowling

    cog = Bowling.__new__(Bowling)
    cog.bot = MagicMock()
    cog.bot.wait_for = AsyncMock(side_effect=error)
    confirm_msg = MagicMock()
    confirm_msg.remove_reaction = AsyncMock()

    with caplog.at_level("ERROR"):
        await cog._undo_window(confirm_msg, (150, datetime.now(timezone.utc)))

    confirm_msg.remove_reaction.assert_awaited_once()
    assert ("Bowling undo window failed" in caplog.text) is logged
