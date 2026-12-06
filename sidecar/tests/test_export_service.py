"""F6 export — KeepRange computation, output-timeline mapping, and target
geometry. Pure logic; no ffmpeg. The KeepRange inverse-of-cuts is the
foundation of every export, so it's tested hard (build spec 1b).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from sidecar.app.services.export import (
    ExportRejected,
    KeepRange,
    _crop_dimensions,
    _merge_ranges,
    _read_json,
    _target_dimensions,
    compute_keep_ranges,
    derive_write_srt,
    generate_srt,
    source_ms_to_output_ms,
    total_output_ms,
)


class TestOptionalSidecarResilience:
    """Review #1/#2: an optional sidecar (captions/edits/fillers/audio) that
    is corrupt or non-dict must fall back to its default, never abort the
    export. Required files (default=None) still raise."""

    def test_read_json_corrupt_optional_falls_back(self, tmp_path: Path) -> None:
        p = tmp_path / "captions.json"
        p.write_text("{ truncated")
        assert _read_json(p, default={"style": "default"}) == {"style": "default"}

    def test_read_json_non_dict_optional_falls_back(self, tmp_path: Path) -> None:
        for text in ("null", "[]", '"x"', "42"):
            p = tmp_path / "x.json"
            p.write_text(text)
            assert _read_json(p, default={}) == {}

    def test_read_json_required_still_raises_on_corrupt(self, tmp_path: Path) -> None:
        import json
        p = tmp_path / "manifest.json"
        p.write_text("{ truncated")
        with pytest.raises(json.JSONDecodeError):
            _read_json(p)  # no default → required file, must raise

    def test_derive_write_srt_corrupt_captions_returns_false(self, tmp_path: Path) -> None:
        (tmp_path / "captions.json").write_text("{ truncated")
        assert derive_write_srt(tmp_path) is False

    def test_derive_write_srt_non_dict_captions_returns_false(self, tmp_path: Path) -> None:
        (tmp_path / "captions.json").write_text("[]")
        assert derive_write_srt(tmp_path) is False

    def test_derive_write_srt_burn_in_false_returns_true(self, tmp_path: Path) -> None:
        (tmp_path / "captions.json").write_text('{"burn_in": false}')
        assert derive_write_srt(tmp_path) is True


def _transcript(n: int, *, word_ms: int = 500, gap_ms: int = 500) -> dict:
    """n words; word i spans [i*(word+gap), i*(word+gap)+word] ms."""
    step = word_ms + gap_ms
    words = []
    for i in range(n):
        s = i * step
        words.append({"text": f"w{i}", "start": s / 1000, "end": (s + word_ms) / 1000})
    return {"language": "en", "words": words}


def _keeps(pairs: list[tuple[int, int]]) -> list[KeepRange]:
    return [KeepRange(s, e) for s, e in pairs]


# ---------------------------------------------------------------------------
# compute_keep_ranges
# ---------------------------------------------------------------------------

class TestKeepRanges:
    def test_no_cuts_is_single_full_range(self) -> None:
        t = _transcript(10)
        keeps = compute_keep_ranges(t, {"cuts": []}, {}, 10_000)
        assert keeps == _keeps([(0, 10_000)])

    def test_single_middle_cut_splits_into_two(self) -> None:
        # word 2 spans [2000,2500], word 3 [3000,3500] → cut [2000,3500].
        t = _transcript(10)
        edits = {"cuts": [{"startIdx": 2, "endIdx": 3}]}
        keeps = compute_keep_ranges(t, edits, {}, 10_000)
        assert keeps == _keeps([(0, 2000), (3500, 10_000)])

    def test_cut_at_start(self) -> None:
        t = _transcript(10)  # word 0 [0,500]
        keeps = compute_keep_ranges(t, {"cuts": [{"startIdx": 0, "endIdx": 0}]}, {}, 10_000)
        assert keeps == _keeps([(500, 10_000)])

    def test_cut_at_end(self) -> None:
        t = _transcript(10)  # word 9 [9000,9500]; duration 10000
        keeps = compute_keep_ranges(t, {"cuts": [{"startIdx": 9, "endIdx": 9}]}, {}, 10_000)
        assert keeps == _keeps([(0, 9000), (9500, 10_000)])

    def test_overlapping_cuts_merge(self) -> None:
        t = _transcript(10)
        edits = {"cuts": [
            {"startIdx": 2, "endIdx": 4},   # [2000,4500]
            {"startIdx": 3, "endIdx": 5},   # [3000,5500] → merged [2000,5500]
        ]}
        keeps = compute_keep_ranges(t, edits, {}, 10_000)
        assert keeps == _keeps([(0, 2000), (5500, 10_000)])

    def test_multiple_disjoint_cuts(self) -> None:
        t = _transcript(10)
        edits = {"cuts": [
            {"startIdx": 1, "endIdx": 1},   # [1000,1500]
            {"startIdx": 5, "endIdx": 6},   # [5000,6500]
        ]}
        keeps = compute_keep_ranges(t, edits, {}, 10_000)
        assert keeps == _keeps([(0, 1000), (1500, 5000), (6500, 10_000)])

    def test_accepted_fillers_are_cut(self) -> None:
        t = _transcript(10)
        fillers = {"matches": [
            {"word_ids": [4], "accepted": True},    # [4000,4500]
            {"word_ids": [7, 8], "accepted": None},  # not accepted → ignored
        ]}
        keeps = compute_keep_ranges(t, {"cuts": []}, fillers, 10_000)
        assert keeps == _keeps([(0, 4000), (4500, 10_000)])

    def test_manual_and_filler_cuts_union_and_merge(self) -> None:
        t = _transcript(10)
        edits = {"cuts": [{"startIdx": 2, "endIdx": 2}]}         # [2000,2500]
        fillers = {"matches": [{"word_ids": [2], "accepted": True}]}  # same → dedup
        keeps = compute_keep_ranges(t, edits, fillers, 10_000)
        assert keeps == _keeps([(0, 2000), (2500, 10_000)])

    def test_cutting_everything_yields_no_keeps(self) -> None:
        t = _transcript(3, word_ms=1000, gap_ms=0)  # words fill [0,3000]
        edits = {"cuts": [{"startIdx": 0, "endIdx": 2}]}
        keeps = compute_keep_ranges(t, edits, {}, 3000)
        assert keeps == []

    def test_out_of_range_cut_indices_ignored(self) -> None:
        t = _transcript(5)
        edits = {"cuts": [{"startIdx": 99, "endIdx": 100}]}
        keeps = compute_keep_ranges(t, edits, {}, 5000)
        assert keeps == _keeps([(0, 5000)])


class TestMergeRanges:
    def test_adjacent_touching_ranges_merge(self) -> None:
        assert _merge_ranges([(0, 100), (100, 200)]) == [(0, 200)]

    def test_disjoint_stay_separate(self) -> None:
        assert _merge_ranges([(0, 100), (200, 300)]) == [(0, 100), (200, 300)]

    def test_unsorted_input(self) -> None:
        assert _merge_ranges([(200, 300), (0, 100), (50, 250)]) == [(0, 300)]


# ---------------------------------------------------------------------------
# Output-timeline mapping (SRT / burn-in timestamps)
# ---------------------------------------------------------------------------

class TestOutputTimeline:
    def test_maps_source_time_minus_prior_cuts(self) -> None:
        # keeps [0,2000] + [3500,10000]: a cut of 1500ms sits before 3500.
        keeps = _keeps([(0, 2000), (3500, 10_000)])
        assert source_ms_to_output_ms(1000, keeps) == 1000        # before the cut
        assert source_ms_to_output_ms(3500, keeps) == 2000        # right after cut
        assert source_ms_to_output_ms(5000, keeps) == 3500        # 5000 - 1500 cut
        assert total_output_ms(keeps) == 2000 + 6500

    def test_time_inside_a_cut_returns_none(self) -> None:
        keeps = _keeps([(0, 2000), (3500, 10_000)])
        assert source_ms_to_output_ms(2500, keeps) is None

    def test_srt_uses_output_timeline_and_1based_index(self) -> None:
        keeps = _keeps([(0, 2000), (3500, 10_000)])
        captions = {"segments": [
            {"start_ms": 4000, "end_ms": 5000, "word_ids": [8],
             "edited_text": None, "highlight_word_id": None},
        ]}
        words = [{"text": f"w{i}"} for i in range(12)]
        srt = generate_srt(captions, keeps, words, {})
        # source 4000→2500 out, 5000→3500 out.
        assert "1\n" in srt
        assert "00:00:02,500 --> 00:00:03,500" in srt
        assert "w8" in srt


# ---------------------------------------------------------------------------
# Target geometry
# ---------------------------------------------------------------------------

class TestTargetDimensions:
    @pytest.mark.parametrize("res,aspect,expected", [
        ("1080p", "16:9", (1920, 1080)),
        ("720p", "16:9", (1280, 720)),
        ("4k", "16:9", (3840, 2160)),
        ("1080p", "9:16", (1080, 1920)),
        ("1080p", "1:1", (1080, 1080)),
        ("720p", "1:1", (720, 720)),
    ])
    def test_presets(self, res, aspect, expected) -> None:
        assert _target_dimensions(res, aspect, 1920, 1080) == expected

    def test_original_preserves_source_aspect_at_target_height(self) -> None:
        # 1440x1080 (4:3) source, 720p original → 960x720.
        assert _target_dimensions("720p", "original", 1440, 1080) == (960, 720)

    def test_dimensions_are_even(self) -> None:
        w, h = _target_dimensions("1080p", "original", 1919, 1080)  # odd width source
        assert w % 2 == 0 and h % 2 == 0


class TestCropDimensions:
    def test_original_no_crop(self) -> None:
        assert _crop_dimensions("original", 1920, 1080) is None

    def test_16x9_source_to_9x16_crops_width(self) -> None:
        # crop=in_h*9/16 : in_h  = 607.5→608 x 1080 (trip-up #6).
        assert _crop_dimensions("9:16", 1920, 1080) == (608, 1080)

    def test_16x9_source_to_1x1_crops_to_height_square(self) -> None:
        assert _crop_dimensions("1:1", 1920, 1080) == (1080, 1080)

    def test_16x9_source_to_16x9_is_full_frame(self) -> None:
        assert _crop_dimensions("16:9", 1920, 1080) == (1920, 1080)
