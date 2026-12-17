import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import meet_notes

SEGMENTS = [
    {
        "speaker": "Daniel",
        "start": 0,
        "end": 30,
        "text": "Wir muessen das Deploy fixen.",
    },
    {
        "speaker": "Jonas",
        "start": 30,
        "end": 50,
        "text": "Ich uebernehme den Fix bis Freitag.",
    },
    {
        "speaker": "Daniel",
        "start": 50,
        "end": 60,
        "text": "Beschlossen: wir nehmen Postgres.",
    },
    {"speaker": "Jonas", "start": 60, "end": 70, "text": "Wer schreibt die Doku?"},
]


def test_notes_extraction():
    n = meet_notes.notes({"title": "Sync", "segments": SEGMENTS})
    assert n["duration_s"] == 70
    assert len(n["action_items"]) == 2
    assert len(n["decisions"]) == 1
    assert len(n["open_questions"]) == 1
    assert n["action_items"][1]["speaker"] == "Jonas"


def test_speaker_talk_share():
    n = meet_notes.notes({"segments": SEGMENTS})
    daniel = [s for s in n["speakers"] if s["speaker"] == "Daniel"][0]
    assert daniel["talk_s"] == 40 and daniel["share_percent"] == 57.1


def test_segments_sorted_by_start():
    shuffled = list(reversed(SEGMENTS))
    n = meet_notes.notes({"segments": shuffled})
    assert n["action_items"][0]["at_s"] == 0


def test_invalid_input():
    for payload in ({"segments": []}, {"segments": [{"start": 5, "end": 1}]}, {}):
        try:
            meet_notes.notes(payload)
            raise AssertionError(payload)
        except ValueError:
            pass


def test_render_compose():
    out = meet_notes.render_compose({})
    assert "whisper" in out["compose"] and "ollama" in out["compose"]
    assert "large-v3" in out["compose"]


def test_status_shape():
    assert "action_items" in meet_notes.status()["extracts"]
