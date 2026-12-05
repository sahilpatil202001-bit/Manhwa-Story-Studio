"""Unit tests for Gemini Web Auto-Agent JSON repair and CLI exit behavior."""

from __future__ import annotations

from unittest.mock import patch

from typer.testing import CliRunner

from manhwa_studio.cli import app
from manhwa_studio.story.gemini_web_agent import _repair_and_parse_gemini_json


def test_repair_json_unescaped_inner_quotes():
    broken = """```json
    {
      "title": "Nano Machine: "Test"",
      "hindi_hook": "क्या होगा आगे?",
      "scenes": [
        {
          "suggested_panel": "panel_001.webp",
          "speaker": "Cheon Yeo Woon",
          "speaker_gender": "male",
          "scene_purpose": "dialogue",
          "hindi_text": "उसने कहा "तुम कौन हो?" और आगे बढ़ा।",
          "motion_preset": "slow_zoom_in"
        }
      ]
    }
    ```"""
    parsed = _repair_and_parse_gemini_json(broken)
    assert parsed["title"] == 'Nano Machine: "Test"'
    assert len(parsed["scenes"]) == 1
    assert 'तुम कौन हो?' in parsed["scenes"][0]["hindi_text"]


def test_repair_json_missing_comma_and_trailing_comma():
    broken = """{
      "title": "Ch 67",
      "scenes": [
        {
          "suggested_panel": "panel_001.webp",
          "speaker": "Narrator"
          "hindi_text": "पहला सीन।",
        }
        {
          "suggested_panel": "panel_002.webp",
          "speaker": "Narrator",
          "hindi_text": "दूसरा सीन।",
        },
      ]
    }"""
    parsed = _repair_and_parse_gemini_json(broken)
    assert len(parsed["scenes"]) == 2
    assert parsed["scenes"][0]["suggested_panel"] == "panel_001.webp"
    assert parsed["scenes"][1]["suggested_panel"] == "panel_002.webp"


def test_repair_json_salvages_truncated_tail():
    truncated = """{
      "title": "Truncated Chapter",
      "scenes": [
        {
          "suggested_panel": "panel_001.webp",
          "speaker": "Narrator",
          "hindi_text": "सीन एक।"
        },
        {
          "suggested_panel": "panel_002.webp",
          "speaker": "Narrator",
          "hindi_text": "सीन दो अधूरा"""
    parsed = _repair_and_parse_gemini_json(truncated)
    assert parsed["title"] == "Truncated Chapter"
    assert len(parsed["scenes"]) == 1
    assert parsed["scenes"][0]["suggested_panel"] == "panel_001.webp"


def test_cli_exits_nonzero_on_partial_failure():
    runner = CliRunner()
    fake_results = [
        {"chapter": 65, "status": "failed", "error": "timeout"},
        {"chapter": 69, "status": "succeeded", "scene_count": 90, "title": "Ch 69"},
    ]
    with patch("manhwa_studio.story.gemini_web_agent.run_gemini_web_agent_for_chapters", return_value=fake_results):
        res = runner.invoke(
            app,
            ["gemini-web-agent", "--series", "Nano Machine", "--chapter-start", "65", "--chapter-end", "69"],
        )
    assert res.exit_code == 1
    assert "Failed chapters (1): Ch.65" in res.output


def test_cli_exits_zero_when_all_succeed_or_skip():
    runner = CliRunner()
    fake_results = [
        {"chapter": 69, "status": "succeeded", "scene_count": 90, "title": "Ch 69"},
        {"chapter": 70, "status": "skipped", "reason": "already_exists"},
    ]
    with patch("manhwa_studio.story.gemini_web_agent.run_gemini_web_agent_for_chapters", return_value=fake_results):
        res = runner.invoke(
            app,
            ["gemini-web-agent", "--series", "Nano Machine", "--chapter-start", "69", "--chapter-end", "70"],
        )
    assert res.exit_code == 0

