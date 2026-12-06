"""DNSMOS audio-quality eval (no-reference perceptual MOS).

These are `integration` tests — DNSMOS pulls a real ONNX model (cached after
first run) and needs librosa + real audio. They skip cleanly when those
aren't available, so a bare `pytest` run (no eval deps) stays green.

The headline test proves the automated "listener" earns its place: it takes
a genuinely noisy speech clip, denoises it with F4's shipped afftdn filter,
and asserts DNSMOS reports LESS audible background noise (BAK up). That turns
the F4 / afftdn-vs-DeepFilterNet "only ears can judge" gap into a measurable
regression guard (see services/audio_quality.py, ADR 0009/0012).
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from sidecar.app.services.audio_enhance import enhance_audio
from sidecar.app.services.audio_quality import (
    AudioQualityUnavailable,
    DnsmosScore,
    compare,
    dnsmos_score,
)

pytestmark = pytest.mark.integration

FFMPEG = shutil.which("ffmpeg")
SAY = shutil.which("say")  # macOS TTS — gives us real speech to score


def _require(cond: bool, reason: str) -> None:
    if not cond:
        pytest.skip(reason)


def _speech_clip(dest: Path, text: str) -> None:
    """A short real-speech WAV via macOS `say` → 48 kHz mono."""
    aiff = dest.with_suffix(".aiff")
    subprocess.run(["say", "-v", "Albert", "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(aiff),
                    "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)],
                   check=True)


def _add_noise(src: Path, dest: Path) -> None:
    """Mix loud broadband noise into a clip (the thing a denoiser removes)."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src),
         "-f", "lavfi", "-i", "anoisesrc=amplitude=0.06:sample_rate=48000",
         "-filter_complex", "[0][1]amix=inputs=2:duration=first:weights=1 1",
         "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)],
        check=True,
    )


def _afftdn(src: Path, dest: Path) -> None:
    """Denoise with F4's shipped filter (DEFAULT_AFFTDN_FILTER)."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src),
         "-af", "afftdn=nr=12:nf=-25",
         "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)],
        check=True,
    )


def _mux_to_mp4(audio_wav: Path, dest_mp4: Path) -> None:
    """Wrap a WAV as a real .mp4 (black video track) so the F4 service — which
    takes a video and extracts its audio — accepts it."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error",
         "-f", "lavfi", "-i", "color=c=black:s=320x240:r=24:d=30",
         "-i", str(audio_wav), "-shortest",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
         str(dest_mp4)],
        check=True,
    )


def _extract_audio(src: Path, dest: Path) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src),
         "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(dest)],
        check=True,
    )


def _duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out)


def _dnsmos_or_skip(path: Path) -> DnsmosScore:
    try:
        return dnsmos_score(path)
    except AudioQualityUnavailable as e:
        pytest.skip(f"DNSMOS unavailable: {e}")


class TestDnsmosScoring:
    def test_missing_file_raises_unavailable(self, tmp_path: Path) -> None:
        with pytest.raises(AudioQualityUnavailable):
            dnsmos_score(tmp_path / "nope.wav")

    def test_scores_are_in_mos_range(self, tmp_path: Path) -> None:
        _require(bool(FFMPEG and SAY), "needs ffmpeg + macOS `say`")
        clip = tmp_path / "speech.wav"
        _speech_clip(clip, "This is a short clean speech sample for scoring.")
        s = _dnsmos_or_skip(clip)
        for name, v in s.as_dict().items():
            assert 1.0 <= v <= 5.0, f"{name}={v} outside MOS range"


class TestDenoiseImprovesBak:
    def test_afftdn_reduces_perceived_noise(self, tmp_path: Path) -> None:
        # The money test: DNSMOS must SEE the denoise. Noisy speech → afftdn →
        # BAK (background-noise quality) should rise.
        _require(bool(FFMPEG and SAY), "needs ffmpeg + macOS `say`")
        clean = tmp_path / "clean.wav"
        noisy = tmp_path / "noisy.wav"
        denoised = tmp_path / "denoised.wav"
        _speech_clip(clean, "The quick brown fox jumps over the lazy dog, "
                            "again and again, while the system runs a test.")
        _add_noise(clean, noisy)
        _afftdn(noisy, denoised)

        try:
            cmp = compare(noisy, denoised)
        except AudioQualityUnavailable as e:
            pytest.skip(f"DNSMOS unavailable: {e}")

        # Background-noise quality must improve, and the denoiser must not
        # gut the speech (SIG shouldn't collapse — a generous floor since
        # afftdn does soften voice slightly).
        assert cmp.bak_delta > 0.05, (
            f"afftdn didn't raise BAK: {cmp.original.bak}→{cmp.enhanced.bak}"
        )
        assert cmp.reduced_noise is True
        assert cmp.enhanced.sig > cmp.original.sig - 0.6, (
            f"SIG collapsed: {cmp.original.sig}→{cmp.enhanced.sig}"
        )


class TestFullF4PipelineScored:
    """The real end-to-end check: run the ACTUAL shipped F4 service
    (`enhance_audio`: extract audio → afftdn → apad/atrim length-correct →
    enhanced.wav) on a noisy-speech video, then let DNSMOS confirm the output
    is genuinely quieter. This exercises the service code path — not a
    stand-in ffmpeg call — with the automated listener as the judge."""

    async def test_enhance_audio_service_output_scores_quieter(
        self, tmp_home: Path, tmp_path: Path,
    ) -> None:
        _require(bool(FFMPEG and SAY), "needs ffmpeg + macOS `say`")
        clean = tmp_path / "clean.wav"
        noisy = tmp_path / "noisy.wav"
        video = tmp_path / "noisy.mp4"
        _speech_clip(clean, "Testing the full noise reduction pipeline end to "
                            "end, with the automated listener as the judge.")
        _add_noise(clean, noisy)
        _mux_to_mp4(noisy, video)

        out_dir = tmp_path / "proj"
        out_dir.mkdir()
        # The real shipped service, exactly as the F4 job route calls it.
        result = await enhance_audio(
            video_path=video,
            output_dir=out_dir,
            progress_callback=lambda p, m: None,
            cancel_token=asyncio.Event(),
        )
        assert result.enhanced_path.is_file()

        # DNSMOS the audio the service actually saw vs what it produced.
        source_audio = tmp_path / "source.wav"
        _extract_audio(video, source_audio)
        try:
            cmp = compare(source_audio, result.enhanced_path)
        except AudioQualityUnavailable as e:
            pytest.skip(f"DNSMOS unavailable: {e}")

        # The real pipeline must reduce perceived noise...
        assert cmp.reduced_noise is True, (
            f"F4 service didn't lower noise: BAK "
            f"{cmp.original.bak}→{cmp.enhanced.bak}"
        )
        # ...and honor F4's length-preservation contract (apad/atrim).
        assert abs(_duration(result.enhanced_path) - _duration(source_audio)) < 0.15
