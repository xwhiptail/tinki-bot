import json
import sys
import os
from unittest.mock import MagicMock, patch
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


class TestPersonas:
    def test_load_personas_sets_cute_as_default_when_present(self, tmp_path):
        from cogs.personas import Personas

        persona_file = tmp_path / "personas.json"
        conversation_file = tmp_path / "conversations.json"
        persona_file.write_text(
            json.dumps({"cute": "cute but snarky gnome engineer", "mean": "be mean"}),
            encoding="utf-8",
        )
        conversation_file.write_text("{}", encoding="utf-8")

        with patch("cogs.personas.PERSONA_FILE", str(persona_file)), patch("cogs.personas.CONVERSATION_FILE", str(conversation_file)):
            cog = Personas(MagicMock())

        assert cog.current_persona == "cute"
        assert cog.personas["cute"] == "cute but snarky gnome engineer"

    def test_update_conversation_trims_history_to_last_ten_entries(self, tmp_path):
        from cogs.personas import Personas

        persona_file = tmp_path / "personas.json"
        conversation_file = tmp_path / "conversations.json"
        persona_file.write_text("{}", encoding="utf-8")
        conversation_file.write_text("{}", encoding="utf-8")

        with patch("cogs.personas.PERSONA_FILE", str(persona_file)), patch("cogs.personas.CONVERSATION_FILE", str(conversation_file)):
            cog = Personas(MagicMock())

        for index in range(6):
            cog.update_conversation("123", "cute", f"user {index}", f"bot {index}")

        history = cog.conversations["123"]["cute"]
        assert len(history) == 10
        assert history[0]["content"] == "user 1"
        assert history[-1]["content"] == "bot 5"
