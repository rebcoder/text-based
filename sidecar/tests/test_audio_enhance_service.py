"""Tests for `sidecar.app.services.audio_enhance` (F4).

Two surfaces:
- `_validate_source` — the pre-flight chain (reused from transcription),
  here only checking that it translates the rejection type to
  AudioEnhanceRejected so F4 callers catch one thing.
- `enhance_audio` end-to-end — marked `integration` because it runs a real
  ffmpeg afftdn pass. Fast (afftdn is ~realtime-or-better) but needs the
  sample video + ffmpeg, so it skips when the sample is absent. This is the
  real-footage validation (CONTRIBUTING.md gate) in executable form.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sidecar.app.services.audio_enhance import (
    DEFAULT_AFFTDN_FILTER,
    ENHANCED_FILENAME,
    AudioEnhanceRejected,
    EnhancementResult,
    _validate_source,
    enhance_audio,
    result_to_dict,
)


# ---------------------------------------------------------------------------
# _validate_source
# ---------------------------------------------------------------------------

class TestValidateSource:
    def test_missing_file_raises_audio_enhance_rejected(self, tmp_path: Path) -> None:
        # Must be AudioEnhanceRejected, not the underlying TranscriptionRejected,
        # so F4 callers only catch their own type.
        with pytest.raises(AudioEnhanceRejected):
            _validate_source(tmp_path / "nope.mp4")

    def test_wrong_extension_raises(self, tmp_path: Path) -> None:
        bad = tmp_path / "audio.wav"
        bad.write_bytes(b"\x00")
        with pytest.raises(AudioEnhanceRejected):
            _validate_source(bad)

    def test_valid_sample_returns_duration(self, tmp_home: Path, sample_mp4: Path) -> None:
        duration = _validate_source(sample_mp4)
        assert duration > 0


# ---------------------------------------------------------------------------
# enhance_audio — real ffmpeg pass (integration)
# ---------------------------------------------------------------------------

@pytest.mark.integration
class TestEnhanceAudio:
    async def test_produces_enhanced_wav_with_no_length_drift(
        self, tmp_home: Path, sample_mp4: Path, tmp_path: Path
    ) -> None:
        out_dir = tmp_path / "enh"
        progress: list[tuple[float, str]] = []
        result = await enhance_audio(
            video_path=sample_mp4,
            output_dir=out_dir,
            progress_callback=lambda p, m: progress.append((p, m)),
            cancel_token=asyncio.Event(),
        )

        assert isinstance(result, EnhancementResult)
        # enhanced.wav exists, is non-empty, and lives in the output dir.
        assert result.enhanced_path == out_dir / ENHANCED_FILENAME
        assert result.enhanced_path.is_file()
        assert result.enhanced_path.stat().st_size > 0
        # afftdn is zero-latency: output length matches source (no desync
        # against the video/transcript). Allow a one-frame rounding wobble.
        assert abs(result.output_duration_seconds - result.source_duration_seconds) < 0.05
        # The shipped filter is recorded (so audio.json/UI can show it).
        assert result.filter_used == DEFAULT_AFFTDN_FILTER
        # Progress ran start→finish and ended at 1.0.
        assert progress[0][0] == 0.0
        assert progress[-1] == (1.0, "Done")

    async def test_cancel_before_start_yields_no_output(
        self, tmp_home: Path, sample_mp4: Path, tmp_path: Path
    ) -> None:
        out_dir = tmp_path / "enh"
        cancel = asyncio.Event()
        cancel.set()  # already cancelled when the job reaches the read loop
        from sidecar.app.services.audio_enhance import AudioEnhanceCancelled

        with pytest.raises(AudioEnhanceCancelled):
            await enhance_audio(
                video_path=sample_mp4,
                output_dir=out_dir,
                progress_callback=lambda p, m: None,
                cancel_token=cancel,
            )
        # No partial artifact left behind.
        assert not (out_dir / ENHANCED_FILENAME).exists()

    async def test_result_to_dict_is_json_friendly(
        self, tmp_home: Path, sample_mp4: Path, tmp_path: Path
    ) -> None:
        result = await enhance_audio(
            video_path=sample_mp4,
            output_dir=tmp_path / "enh",
            progress_callback=lambda p, m: None,
            cancel_token=asyncio.Event(),
        )
        d = result_to_dict(result)
        assert isinstance(d["enhanced_path"], str)
        assert d["filter_used"] == DEFAULT_AFFTDN_FILTER
