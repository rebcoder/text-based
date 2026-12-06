"""No-reference perceptual audio-quality scoring (DNSMOS).

The problem this solves: F4's noise reduction and the afftdn-vs-DeepFilterNet
comparison (ADR 0009, ADR 0012) were "only ears can judge it" — no automated
signal. Reference metrics (PESQ / STOI / SI-SDR) don't help here because
TextBased works on *real recordings* with no clean reference to compare
against.

DNSMOS (ITU-T P.835, Microsoft) is a **no-reference** metric: a small ONNX
model predicts the human Mean Opinion Score from the signal alone, on three
axes —
  - SIG:  speech-signal quality (higher = clearer voice)
  - BAK:  background-noise quality (higher = less audible noise)
  - OVRL: overall quality
plus P808_MOS (a single-axis MOS). So "did the denoiser reduce noise without
wrecking the voice?" becomes a measurable check: BAK should go UP and SIG
should stay roughly flat. It runs on CPU in a few seconds per clip.

This is an EVAL/TEST tool, not part of the shipped pipeline. Its deps
(librosa, soundfile) live in requirements-dev.txt and are NOT bundled by the
PyInstaller build; torchmetrics/onnxruntime are already in the venv. The
DNSMOS ONNX model is fetched once by torchmetrics and cached under
~/.torchmetrics. Callers must handle AudioQualityUnavailable (missing deps or
model download failure) so this never becomes a hard runtime dependency.

Caveats worth stating plainly (the completion-gate discipline applies here
too): DNSMOS *predicts* human MOS, it is not ground truth. A ~0.3 BAK gain is
a strong directional signal that noise fell; a 0.02 OVRL delta is noise.
Absolute values are only comparable within the same DNSMOS version. Treat it
as an objective tie-breaker and regression guard, not a verdict that replaces
a real listen.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DNSMOS_FS = 16000  # DNSMOS models operate at 16 kHz; inputs are resampled.


class AudioQualityUnavailable(RuntimeError):
    """DNSMOS couldn't run — librosa/soundfile missing, or the ONNX model
    couldn't be fetched/loaded. Callers should skip rather than fail."""


@dataclass(frozen=True)
class DnsmosScore:
    """One clip's DNSMOS scores (all ~1..5, higher is better)."""
    sig: float          # speech quality
    bak: float          # background-noise quality (↑ = less audible noise)
    ovrl: float         # overall
    p808_mos: float     # single-axis P.808 MOS

    def as_dict(self) -> dict[str, float]:
        return {"sig": self.sig, "bak": self.bak, "ovrl": self.ovrl,
                "p808_mos": self.p808_mos}


def dnsmos_score(audio_path: Path, num_threads: int = 4) -> DnsmosScore:
    """Score a single audio file with DNSMOS (no reference needed).

    Raises AudioQualityUnavailable if librosa is missing or the model can't
    load — never a bare ImportError, so tests can skip cleanly.
    """
    try:
        import librosa  # noqa: PLC0415 — optional eval dep
        import torch  # noqa: PLC0415
        from torchmetrics.functional.audio.dnsmos import (  # noqa: PLC0415
            deep_noise_suppression_mean_opinion_score as _dnsmos,
        )
    except ImportError as e:
        raise AudioQualityUnavailable(
            f"DNSMOS needs librosa + torch/torchmetrics: {e}. "
            "Install sidecar/requirements-dev.txt."
        ) from e

    if not audio_path.is_file():
        raise AudioQualityUnavailable(f"audio not found: {audio_path}")

    try:
        signal, _ = librosa.load(str(audio_path), sr=DNSMOS_FS, mono=True)
        # returns [p808_mos, SIG, BAK, OVRL]
        out = _dnsmos(torch.tensor(signal), DNSMOS_FS, False,
                      device="cpu", num_threads=num_threads)
    except Exception as e:  # noqa: BLE001 — model download/inference failure
        raise AudioQualityUnavailable(f"DNSMOS failed: {e}") from e

    p808, sig, bak, ovrl = (round(float(x), 3) for x in out)
    return DnsmosScore(sig=sig, bak=bak, ovrl=ovrl, p808_mos=p808)


@dataclass(frozen=True)
class DnsmosComparison:
    """Before/after DNSMOS deltas for an enhancement (or an A/B of engines)."""
    original: DnsmosScore
    enhanced: DnsmosScore

    @property
    def bak_delta(self) -> float:
        return round(self.enhanced.bak - self.original.bak, 3)

    @property
    def sig_delta(self) -> float:
        return round(self.enhanced.sig - self.original.sig, 3)

    @property
    def ovrl_delta(self) -> float:
        return round(self.enhanced.ovrl - self.original.ovrl, 3)

    @property
    def reduced_noise(self) -> bool:
        """The core claim a denoiser must satisfy: perceived background noise
        went down (BAK up). We use a small margin so DNSMOS jitter near zero
        doesn't read as a win."""
        return self.bak_delta > 0.05


def compare(original_path: Path, enhanced_path: Path,
            num_threads: int = 4) -> DnsmosComparison:
    """DNSMOS before/after. Use for F4 regression (enhanced should raise BAK)
    or to A/B two engines (pass each engine's output as `enhanced`)."""
    return DnsmosComparison(
        original=dnsmos_score(original_path, num_threads),
        enhanced=dnsmos_score(enhanced_path, num_threads),
    )
