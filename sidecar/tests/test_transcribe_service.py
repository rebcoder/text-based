"""Pure-logic tests for `sidecar.app.services.transcribe`.

Covers two surface areas that don't require WhisperX itself:
- `_validate_input` — the pre-flight validation chain (existence, format,
  size, duration) used by both the CLI and the HTTP layer.
- `is_likely_hallucination` — the phrase-list + confidence heuristic
  applied to ASR segments before they reach `transcript.json`.

`transcribe()` itself (which actually runs WhisperX) isn't tested here;
that surface is verified by `sidecar/cli/verify_whisperx.py` and the F1
demo. End-to-end ASR is too heavy for unit tests.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from sidecar.app.services.transcribe import (
    ALLOWED_EXTENSIONS,
    MAX_DURATION_SECONDS,
    MAX_SIZE_BYTES,
    TranscriptionRejected,
    _validate_input,
    is_likely_hallucination,
)


# ---------------------------------------------------------------------------
# is_likely_hallucination — heuristic for filtering Whisper's known
# failure modes (silent intro → phantom text). The contract:
#   1. The segment text appears in HALLUCINATION_PHRASES (case-insensitive,
#      stripped of trailing punctuation).
#   2. The average word confidence is < 0.5.
#   OR
#   1. The average word confidence is < 0.3.
#   2. The segment starts in the first 2 seconds of the clip.
# ---------------------------------------------------------------------------

class TestIsLikelyHallucination:
    def _segment(
        self,
        text: str,
        *,
        start: float = 10.0,
        confidences: list[float] | None = None,
        confidence_key: str = "score",
    ) -> dict:
        confidences = confidences if confidences is not None else [0.95, 0.95, 0.95]
        return {
            "text": text,
            "start": start,
            "end": start + 1.0,
            "words": [
                {"word": f"w{i}", "start": start + i * 0.1, "end": start + (i + 1) * 0.1, confidence_key: c}
                for i, c in enumerate(confidences)
            ],
        }

    def test_known_phrase_low_confidence_is_filtered(self) -> None:
        seg = self._segment(
            "Thank you for watching",
            confidences=[0.30, 0.40, 0.20, 0.35],
        )
        assert is_likely_hallucination(seg)

    def test_known_phrase_high_confidence_kept(self) -> None:
        """Real speech with these phrases shouldn't be filtered just
        because they're on the list — the confidence floor is the gate."""
        seg = self._segment(
            "Thank you for watching",
            confidences=[0.92, 0.95, 0.98, 0.94],
        )
        assert not is_likely_hallucination(seg)

    def test_known_phrase_case_insensitive(self) -> None:
        seg = self._segment(
            "THANK YOU FOR WATCHING",
            confidences=[0.30, 0.30, 0.30, 0.30],
        )
        assert is_likely_hallucination(seg)

    def test_known_phrase_with_trailing_punctuation(self) -> None:
        seg = self._segment(
            "Thank you for watching!",
            confidences=[0.30, 0.30, 0.30, 0.30],
        )
        assert is_likely_hallucination(seg)

    def test_low_confidence_at_start_is_filtered(self) -> None:
        """The other gate: random text with very low confidence in the
        first 2 seconds is suspect."""
        seg = self._segment(
            "Lorem ipsum dolor",
            start=0.5,
            confidences=[0.20, 0.18, 0.25],
        )
        assert is_likely_hallucination(seg)

    def test_low_confidence_later_is_kept(self) -> None:
        """Low confidence is only suspicious near the silent intro. Mid-
        clip low confidence might just be a hard word — leave it alone."""
        seg = self._segment(
            "Lorem ipsum dolor",
            start=30.0,
            confidences=[0.20, 0.18, 0.25],
        )
        assert not is_likely_hallucination(seg)

    def test_no_words_returns_false(self) -> None:
        seg = {"text": "Anything", "start": 0.0, "end": 1.0, "words": []}
        assert not is_likely_hallucination(seg)

    def test_confidence_under_score_key(self) -> None:
        """WhisperX's align output uses `score`. We should accept it."""
        seg = self._segment(
            "Thank you for watching",
            confidences=[0.20] * 4,
            confidence_key="score",
        )
        assert is_likely_hallucination(seg)

    def test_confidence_under_confidence_key(self) -> None:
        """Some code paths use `confidence`. Accept that too."""
        seg = self._segment(
            "Thank you for watching",
            confidences=[0.20] * 4,
            confidence_key="confidence",
        )
        assert is_likely_hallucination(seg)

    def test_unrelated_phrase_with_high_confidence_kept(self) -> None:
        seg = self._segment(
            "The quarterly revenue exceeded expectations",
            confidences=[0.90, 0.85, 0.92, 0.88, 0.91],
        )
        assert not is_likely_hallucination(seg)

    def test_borderline_confidence_at_boundary_just_above(self) -> None:
        """Confidence exactly at 0.5 should not trigger the phrase-list
        path (the threshold is strict `<` 0.5)."""
        seg = self._segment(
            "Thank you for watching",
            confidences=[0.5, 0.5, 0.5, 0.5],
        )
        assert not is_likely_hallucination(seg)


# ---------------------------------------------------------------------------
# _validate_input — pre-flight check. Returns duration on success, raises
# TranscriptionRejected with a user-actionable message on failure.
# ---------------------------------------------------------------------------

class TestValidateInput:
    def test_constants_match_prd(self) -> None:
        # PRD §F1.2 / F1.3 limits — guard against silent reductions.
        assert MAX_SIZE_BYTES == 5 * 1024 * 1024 * 1024  # 5GB
        assert MAX_DURATION_SECONDS == 2 * 60 * 60         # 2hr
        assert ALLOWED_EXTENSIONS == {".mp4", ".mov"}

    def test_missing_file_rejected_with_actionable_message(self, tmp_path: Path) -> None:
        with pytest.raises(TranscriptionRejected) as ei:
            _validate_input(tmp_path / "does-not-exist.mp4")
        assert "not found" in str(ei.value).lower()

    def test_wrong_extension_rejected(self, tmp_path: Path) -> None:
        wav = tmp_path / "audio.wav"
        wav.write_bytes(b"fake")
        with pytest.raises(TranscriptionRejected) as ei:
            _validate_input(wav)
        assert "MP4 and MOV" in str(ei.value)

    def test_no_extension_rejected(self, tmp_path: Path) -> None:
        f = tmp_path / "noext"
        f.write_bytes(b"fake")
        with pytest.raises(TranscriptionRejected) as ei:
            _validate_input(f)
        assert "no extension" in str(ei.value).lower()

    def test_oversized_file_rejected(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Use a sparse file so we can fake a 6GB size without actually
        writing that many bytes to disk."""
        big = tmp_path / "huge.mp4"
        with open(big, "wb") as f:
            f.seek(MAX_SIZE_BYTES + 1)
            f.write(b"\0")
        # Stub the duration probe so we don't shell out to ffprobe on a
        # sparse non-video; the size check fires before the duration
        # check anyway, but defensive in case the order ever changes.
        monkeypatch.setattr(
            "sidecar.app.services.transcribe._probe_duration_seconds",
            lambda p: 60.0,
        )
        with pytest.raises(TranscriptionRejected) as ei:
            _validate_input(big)
        assert "5 GB" in str(ei.value)

    def test_oversized_duration_rejected(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        f = tmp_path / "long.mp4"
        f.write_bytes(b"fake")
        monkeypatch.setattr(
            "sidecar.app.services.transcribe._probe_duration_seconds",
            lambda p: MAX_DURATION_SECONDS + 1,
        )
        with pytest.raises(TranscriptionRejected) as ei:
            _validate_input(f)
        assert "2 hours" in str(ei.value)

    def test_zero_duration_rejected_as_corrupt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        f = tmp_path / "corrupt.mp4"
        f.write_bytes(b"fake")
        monkeypatch.setattr(
            "sidecar.app.services.transcribe._probe_duration_seconds",
            lambda p: 0.0,
        )
        with pytest.raises(TranscriptionRejected) as ei:
            _validate_input(f)
        assert "corrupted" in str(ei.value) or "no audio" in str(ei.value)

    def test_valid_file_returns_duration(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        f = tmp_path / "ok.mp4"
        f.write_bytes(b"fake")
        monkeypatch.setattr(
            "sidecar.app.services.transcribe._probe_duration_seconds",
            lambda p: 42.5,
        )
        assert _validate_input(f) == 42.5


class TestTerminateProcessGroup:
    """Cancelling in the first moments, before the worker has called
    setsid(), must not signal the sidecar's own process group."""

    def test_worker_still_in_our_group_is_signalled_alone(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import os
        import signal

        from sidecar.app.services import transcribe as mod

        class FakeProc:
            pid = 4242
            def is_alive(self) -> bool:
                return False

        killed: list[tuple[int, int]] = []
        monkeypatch.setattr(mod.os, "getpgid", lambda pid: os.getpgrp())
        monkeypatch.setattr(mod.os, "kill", lambda pid, sig: killed.append((pid, sig)))
        monkeypatch.setattr(
            mod.os, "killpg",
            lambda pgid, sig: pytest.fail("killpg on the sidecar's own group"),
        )
        mod._terminate_process_group(FakeProc())  # type: ignore[arg-type]
        assert killed == [(4242, signal.SIGTERM)]

    def test_group_leader_worker_gets_killpg(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import signal

        from sidecar.app.services import transcribe as mod

        class FakeProc:
            pid = 4242
            def is_alive(self) -> bool:
                return False

        killed: list[tuple[int, int]] = []
        monkeypatch.setattr(mod.os, "getpgid", lambda pid: 4242)
        monkeypatch.setattr(mod.os, "killpg", lambda pgid, sig: killed.append((pgid, sig)))
        mod._terminate_process_group(FakeProc())  # type: ignore[arg-type]
        assert killed == [(4242, signal.SIGTERM)]
