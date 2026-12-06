"""v1.1 A3 — chapter detection heuristic + YouTube formatting + routes.

The heuristic (pause > 1.5s, ≥30s output-time spacing, first chapter
pinned to 00:00) and the output-timeline mapping are pure logic, tested
directly. Routes are spot-checked through the TestClient: GET regenerates
from current cuts preserving edited titles; PUT saves title edits;
`youtube_text` always carries the exact paste-into-description syntax
(first line MUST start "00:00 " — YouTube silently drops the whole list
otherwise).
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from sidecar.app.services.chapters import (
    format_youtube_chapters,
    generate_chapters,
)


def _words(spans: list[tuple[float, float, str]]) -> list[dict]:
    return [{"text": t, "start": s, "end": e, "confidence": 1.0} for s, e, t in spans]


def _transcript(spans: list[tuple[float, float, str]], duration: float) -> dict:
    return {"language": "en", "duration_seconds": duration, "words": _words(spans)}


def _continuous(n: int, *, start: float = 0.0, step: float = 1.0) -> list[tuple[float, float, str]]:
    """n back-to-back words, `step` seconds each, 0.1s gaps."""
    return [(start + i * step, start + i * step + (step - 0.1), f"w{i}") for i in range(n)]


class TestHeuristic:
    def test_no_pauses_single_chapter_at_zero(self) -> None:
        t = _transcript(_continuous(60), 60.0)
        chapters = generate_chapters(t, {}, {}, 60_000)
        assert len(chapters) == 1
        assert chapters[0]["output_ms"] == 0
        assert chapters[0]["title"].startswith("W0")

    def test_pause_over_threshold_creates_chapter(self) -> None:
        # 40 words to t=40s, a 2s pause, then more words.
        spans = _continuous(40) + _continuous(30, start=42.0)
        t = _transcript(spans, 75.0)
        chapters = generate_chapters(t, {}, {}, 75_000)
        assert len(chapters) == 2
        assert chapters[1]["output_ms"] == 42_000
        assert chapters[1]["word_id"] == 40

    def test_pause_under_threshold_ignored(self) -> None:
        spans = _continuous(40) + _continuous(30, start=41.0)  # 1.1s gap
        t = _transcript(spans, 75.0)
        assert len(generate_chapters(t, {}, {}, 75_000)) == 1

    def test_min_spacing_suppresses_early_chapter(self) -> None:
        # Pause at t=10s — a chapter there would be <30s from 00:00.
        spans = _continuous(10) + _continuous(30, start=12.0)
        t = _transcript(spans, 45.0)
        assert len(generate_chapters(t, {}, {}, 45_000)) == 1

    def test_first_chapter_pinned_to_zero_even_with_leading_cut(self) -> None:
        # Words 0-4 cut → first kept word starts at 5.0s source, output 0.
        spans = _continuous(60)
        t = _transcript(spans, 60.0)
        edits = {"cuts": [{"startIdx": 0, "endIdx": 4}]}
        chapters = generate_chapters(t, edits, {}, 60_000)
        assert chapters[0]["output_ms"] == 0
        assert chapters[0]["word_id"] == 5

    def test_chapter_timestamp_shifts_left_of_cut(self) -> None:
        # Pause at 40s; a 10s cut (words 10-19, spanning 10s..19.9s) before
        # it — the chapter must land on the OUTPUT timeline (≈40s − cut).
        spans = _continuous(40) + _continuous(40, start=42.0)
        t = _transcript(spans, 85.0)
        edits = {"cuts": [{"startIdx": 10, "endIdx": 19}]}
        chapters = generate_chapters(t, edits, {}, 85_000)
        assert len(chapters) == 2
        # cut spans word10.start=10.0s .. word19.end=19.9s → 9.9s removed.
        assert chapters[1]["output_ms"] == 42_000 - 9_900

    def test_cut_created_gap_counts_as_pause(self) -> None:
        # Continuous speech, but cutting words 40-49 (10s) leaves a jump
        # cut — kept neighbors w39 (ends 39.9) and w50 (starts 50.0):
        # source gap 10.1s > threshold → chapter at the resume point.
        spans = _continuous(90)
        t = _transcript(spans, 90.0)
        edits = {"cuts": [{"startIdx": 40, "endIdx": 49}]}
        chapters = generate_chapters(t, edits, {}, 90_000)
        assert len(chapters) == 2
        # Cut range is word40.start..word49.end = [40.0s, 49.9s] → 9.9s
        # removed; w50 (starts 50.0s) maps to 50.0 − 9.9 = 40.1s output.
        assert chapters[1]["output_ms"] == 40_100
        assert chapters[1]["word_id"] == 50

    def test_no_chapter_lands_inside_cut_region(self) -> None:
        # Pause 41.9→44.0 lives inside a cut (words 35-44). The chapter
        # anchor must be a KEPT word on the output timeline.
        spans = _continuous(42) + _continuous(40, start=44.0)
        t = _transcript(spans, 85.0)
        edits = {"cuts": [{"startIdx": 35, "endIdx": 44}]}
        chapters = generate_chapters(t, edits, {}, 85_000)
        for ch in chapters[1:]:
            assert ch["word_id"] not in range(35, 45)

    def test_cut_word_not_in_chapter_title(self) -> None:
        # Regression (review #5): the first word of a cut range must not leak
        # into a chapter title. Cut words 1-2; chapter 1's title window must
        # skip them, not render the removed words.
        spans = _continuous(10)
        t = _transcript(spans, 10.0)
        edits = {"cuts": [{"startIdx": 1, "endIdx": 2}]}
        chapters = generate_chapters(t, edits, {}, 10_000)
        # kept words are 0, 3, 4, 5... → title = "W0 w3 w4 w5", never w1/w2.
        assert "w1" not in chapters[0]["title"].lower()
        assert "w2" not in chapters[0]["title"].lower()
        assert chapters[0]["title"].lower().startswith("w0 w3")

    def test_cut_created_gap_not_undercounted(self) -> None:
        # Regression (review #5): a jump-cut's pause must be measured from the
        # last real kept word, not the misclassified first-cut-word. Cut a
        # long lead word (40-49, ~10s) so the true gap w39.end→w50.start is
        # ~10.1s; the chapter must still fire (the old bug undercounted it).
        spans = _continuous(90)
        t = _transcript(spans, 90.0)
        edits = {"cuts": [{"startIdx": 40, "endIdx": 49}]}
        chapters = generate_chapters(t, edits, {}, 90_000)
        assert len(chapters) == 2
        assert chapters[1]["word_id"] == 50

    def test_too_short_final_chapter_dropped(self) -> None:
        # Regression (review #4): a chapter minted <10s before the end makes
        # YouTube discard the whole list, so it must be dropped. Words 0-40
        # (→ ch1 at 00:00), pause, words to ~82s (→ ch2 ~43s), pause, a single
        # final word at 85s with total 86s → that 1s tail chapter is dropped.
        spans = _continuous(41) + _continuous(40, start=42.0) + [(85.0, 85.5, "bye")]
        t = _transcript(spans, 86.0)
        chapters = generate_chapters(t, {}, {}, 86_000)
        # ch1 (00:00) + ch2 (~43s) survive; the 1s tail chapter is dropped.
        assert all(86_000 - c["output_ms"] >= 10_000 for c in chapters)
        assert chapters[-1]["output_ms"] < 85_000

    def test_all_cut_returns_empty(self) -> None:
        spans = _continuous(10)
        t = _transcript(spans, 10.0)
        edits = {"cuts": [{"startIdx": 0, "endIdx": 9}]}
        assert generate_chapters(t, edits, {}, 10_000) == []

    def test_accepted_fillers_participate_in_cuts(self) -> None:
        # Filler-cut words create the same jump-cut chapter logic.
        spans = _continuous(90)
        t = _transcript(spans, 90.0)
        fillers = {"matches": [{"word_ids": list(range(40, 50)), "accepted": True}]}
        chapters = generate_chapters(t, {}, fillers, 90_000)
        assert len(chapters) == 2
        assert chapters[1]["word_id"] == 50


class TestTitles:
    def test_title_first_four_words_capitalized_no_trailing_punct(self) -> None:
        spans = [(0.0, 0.4, "okay"), (0.5, 0.9, "so"), (1.0, 1.4, "today,"),
                 (1.5, 1.9, "we're"), (2.0, 2.4, "talking")]
        t = _transcript(spans, 3.0)
        chapters = generate_chapters(t, {}, {}, 3_000)
        assert chapters[0]["title"] == "Okay so today, we're"

    def test_title_standalone_i_capitalized(self) -> None:
        # Audit P4: "i" reads as a typo in a title → "I".
        spans = [(0.0, 0.4, "so"), (0.5, 0.9, "i"), (1.0, 1.4, "built"),
                 (1.5, 1.9, "this")]
        t = _transcript(spans, 3.0)
        # "this" is a trailing stop word → trimmed; "i" → "I".
        assert generate_chapters(t, {}, {}, 3_000)[0]["title"] == "So I built"

    def test_title_trailing_function_word_trimmed(self) -> None:
        # Audit P4: "Should I use the" → "Should I use".
        spans = [(0.0, 0.4, "should"), (0.5, 0.9, "i"), (1.0, 1.4, "use"),
                 (1.5, 1.9, "the")]
        t = _transcript(spans, 3.0)
        assert generate_chapters(t, {}, {}, 3_000)[0]["title"] == "Should I use"

    def test_text_overrides_apply_to_titles(self) -> None:
        spans = _continuous(5)
        t = _transcript(spans, 5.0)
        edits = {"cuts": [], "textOverrides": {"0": "Claude"}}
        chapters = generate_chapters(t, edits, {}, 5_000)
        assert chapters[0]["title"].startswith("Claude")

    def test_edited_title_survives_regeneration(self) -> None:
        spans = _continuous(40) + _continuous(30, start=42.0)
        t = _transcript(spans, 75.0)
        first = generate_chapters(t, {}, {}, 75_000)
        first[1]["edited_title"] = "The Good Part"
        again = generate_chapters(t, {}, {}, 75_000, existing=first)
        assert again[1]["edited_title"] == "The Good Part"
        assert again[0]["edited_title"] is None


class TestYouTubeFormat:
    def test_first_line_is_00_00(self) -> None:
        chapters = [
            {"output_ms": 0, "title": "Intro", "edited_title": None},
            {"output_ms": 63_000, "title": "Setup", "edited_title": None},
        ]
        text = format_youtube_chapters(chapters)
        lines = text.split("\n")
        assert lines[0] == "00:00 Intro"
        assert lines[1] == "01:03 Setup"

    def test_hour_plus_uses_h_mm_ss(self) -> None:
        chapters = [{"output_ms": 3_723_000, "title": "Deep dive", "edited_title": None}]
        assert format_youtube_chapters(chapters) == "1:02:03 Deep dive"

    def test_edited_title_wins(self) -> None:
        chapters = [{"output_ms": 0, "title": "W0 w1", "edited_title": "Intro"}]
        assert format_youtube_chapters(chapters) == "00:00 Intro"

    def test_empty_list_empty_string(self) -> None:
        assert format_youtube_chapters([]) == ""


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _make_project(client: TestClient, video: Path, spans, duration: float) -> str:
    r = client.post("/projects", json={"video_path": str(video)})
    assert r.status_code == 201, r.json()
    pid = r.json()["project_id"]
    project_dir = Path(client.get(f"/projects/{pid}").json()["path"])
    (project_dir / "transcript.json").write_text(json.dumps(
        _transcript(spans, duration)
    ))
    return pid


class TestChapterRoutes:
    def test_get_regenerates_and_carries_youtube_text(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        spans = _continuous(40) + _continuous(30, start=42.0)
        pid = _make_project(client, sample_mp4, spans, 75.0)
        body = client.get(f"/projects/{pid}/chapters").json()
        assert len(body["chapters"]) == 2
        assert body["youtube_text"].startswith("00:00 ")
        assert "00:42 " in body["youtube_text"]
        assert body["generated_at"] is not None

    def test_get_untranscribed_400(self, client: TestClient, sample_mp4: Path) -> None:
        r = client.post("/projects", json={"video_path": str(sample_mp4)})
        pid = r.json()["project_id"]
        r = client.get(f"/projects/{pid}/chapters")
        assert r.status_code == 400
        assert "transcribed" in r.json()["detail"]

    def test_unknown_project_404(self, client: TestClient) -> None:
        assert client.get("/projects/deadbeefdead/chapters").status_code == 404

    def test_put_saves_edited_title_and_survives_cut_change(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        spans = _continuous(40) + _continuous(40, start=42.0)
        pid = _make_project(client, sample_mp4, spans, 85.0)
        chapters = client.get(f"/projects/{pid}/chapters").json()["chapters"]
        cid = chapters[1]["id"]

        body = client.put(f"/projects/{pid}/chapters", json={
            "chapters": [{"id": cid, "edited_title": "The Reveal"}],
        }).json()
        assert "The Reveal" in body["youtube_text"]

        # A cut EARLIER in the video shifts the chapter's output time but
        # keeps its identity (same anchor word) → edited title survives.
        client.put(f"/projects/{pid}/edits", json={
            "version": 1,
            "cuts": [{"id": "c1", "startIdx": 0, "endIdx": 4,
                      "reason": "manual", "createdAt": "2026-07-22T00:00:00Z"}],
            "textOverrides": {},
        })
        regen = client.get(f"/projects/{pid}/chapters").json()
        by_id = {c["id"]: c for c in regen["chapters"]}
        assert by_id[cid]["edited_title"] == "The Reveal"
        # Cut words 0-4 span [0.0s, 4.9s] → 4.9s removed from the timeline.
        assert by_id[cid]["output_ms"] == 42_000 - 4_900

    def test_put_blank_title_clears_override(
        self, client: TestClient, sample_mp4: Path,
    ) -> None:
        spans = _continuous(40) + _continuous(30, start=42.0)
        pid = _make_project(client, sample_mp4, spans, 75.0)
        cid = client.get(f"/projects/{pid}/chapters").json()["chapters"][1]["id"]
        client.put(f"/projects/{pid}/chapters", json={
            "chapters": [{"id": cid, "edited_title": "X"}],
        })
        body = client.put(f"/projects/{pid}/chapters", json={
            "chapters": [{"id": cid, "edited_title": "   "}],
        }).json()
        by_id = {c["id"]: c for c in body["chapters"]}
        assert by_id[cid]["edited_title"] is None
