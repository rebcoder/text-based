"""F6 export — compose the final MP4.

Reads a project's transcript + cuts (edits.json, accepted fillers) + audio
choice (audio.json / enhanced.wav) + captions (captions.json) and renders one
H.264/AAC MP4 to a user-chosen path.

FFmpeg approach: **single-pass filter_complex** (Option 1, see ADR 0010).
The graph is:

    [0:v] split ─ trim per KeepRange ─ concat ─► [vcat]
    [aud] asplit ─ atrim per KeepRange ─ concat ─► [acat]
    [vcat] crop (aspect) ─ scale (resolution) ─ (ass burn-in) ─► [vout]
    map [vout] + [acat]

`aud` is the source audio or enhanced.wav depending on F4's toggle. Trim uses
the SAME segment boundaries for video and audio so they stay in sync after
concat (trip-up #2). Cut removal is exact because KeepRanges are the inverse
of the merged cut ranges — the single most important computation here, tested
hard in test_export_service.py.

Burn-in captions: stock FFmpeg builds often lack libass/drawtext (Homebrew's
does), so we don't depend on them. We render each
caption to a transparent PNG (Pillow, see caption_render.py) and composite a
timed caption track with the plain `overlay` filter (ADR 0010). Timestamps are
mapped onto the CUT (output) timeline — a caption at source 5:00 with 2:00 cut
before it shows at 3:00 (trip-up #4). The SRT sidecar (burn_in off) uses the
same mapping.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Awaitable, Callable, Literal

from sidecar.app.services import reaper

logger = logging.getLogger("textbased.export")

# Quality preset → libx264 CRF (lower = better/bigger). Web/Standard/High.
CRF_BY_QUALITY: dict[str, int] = {"web": 28, "standard": 23, "high": 18}

# Resolution preset → the reference pixel count (height for 16:9/original,
# the defining side for 9:16 / 1:1). See _target_dimensions.
RES_BY_PRESET: dict[str, int] = {"720p": 720, "1080p": 1080, "4k": 2160}

# 4K output is only allowed when the source is at least this tall — otherwise
# it's fake upscaling (PRD §F6.2 / trip-up #7). 1440 per §2b's "1440p wide".
MIN_SOURCE_HEIGHT_FOR_4K = 1440

AUDIO_BITRATE = "192k"

Resolution = Literal["720p", "1080p", "4k"]
AspectRatio = Literal["original", "16:9", "9:16", "1:1"]
Quality = Literal["web", "standard", "high"]

ProgressCallback = Callable[[float, str], None]
AsyncProgressCallback = Callable[[float, str], Awaitable[None]]


@dataclass(frozen=True)
class ExportOptions:
    resolution: Resolution
    aspect_ratio: AspectRatio
    quality: Quality
    write_srt: bool   # derived from captions.json.burn_in (False → burn in)


@dataclass(frozen=True)
class ExportResult:
    output_path: Path
    srt_path: Path | None
    duration_seconds: float
    kept_seconds: float
    cut_seconds: float
    width: int
    height: int


class ExportCancelled(RuntimeError):
    pass


class ExportRejected(ValueError):
    """Bad options / inputs. Message is user-actionable."""


# ----------------------------------------------------------------------------
# KeepRange computation — the inverse of the cuts (PRD §F6, build spec 1b)
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class KeepRange:
    start_ms: int
    end_ms: int

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping/adjacent (start,end) ms ranges."""
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ls, le = merged[-1]
        if s <= le:                    # overlap or touch
            merged[-1] = (ls, max(le, e))
        else:
            merged.append((s, e))
    return merged


def _cut_word_ranges(edits: dict, fillers: dict) -> list[tuple[int, int]]:
    """Every cut, as inclusive (startIdx, endIdx) word-index ranges: manual
    cuts from edits.json plus accepted fillers from fillers.json. Accepted
    fillers are usually already manual cuts (the UI creates both), but we
    union them for defense — merging dedupes."""
    out: list[tuple[int, int]] = []
    for c in (edits.get("cuts") or []):
        try:
            s, e = int(c["startIdx"]), int(c["endIdx"])
            out.append((min(s, e), max(s, e)))
        except (KeyError, TypeError, ValueError):
            continue
    for m in (fillers.get("matches") or []):
        if m.get("accepted") is True:
            wids = m.get("word_ids") or []
            ints = [int(w) for w in wids if isinstance(w, int)]
            if ints:
                out.append((min(ints), max(ints)))
    return out


def compute_keep_ranges(
    transcript: dict,
    edits: dict,
    fillers: dict,
    duration_ms: int,
) -> list[KeepRange]:
    """Compute the KeepRanges (what stays in the output) as the inverse of the
    merged cut ranges over [0, duration_ms].

    Cut word-index ranges are mapped to time via the transcript: cutting words
    [i..j] removes source time [words[i].start, words[j].end]. With no cuts,
    the result is a single KeepRange covering the whole source.
    """
    words = transcript.get("words") or []
    cut_times: list[tuple[int, int]] = []
    for i, j in _cut_word_ranges(edits, fillers):
        if 0 <= i < len(words) and 0 <= j < len(words):
            s = int(round(float(words[i].get("start", 0.0)) * 1000))
            e = int(round(float(words[j].get("end", 0.0)) * 1000))
            s = max(0, min(s, duration_ms))
            e = max(0, min(e, duration_ms))
            if e > s:
                cut_times.append((s, e))

    merged = _merge_ranges(cut_times)

    keeps: list[KeepRange] = []
    cursor = 0
    for s, e in merged:
        if s > cursor:
            keeps.append(KeepRange(cursor, s))
        cursor = max(cursor, e)
    if cursor < duration_ms:
        keeps.append(KeepRange(cursor, duration_ms))

    return [k for k in keeps if k.duration_ms > 0]


def source_ms_to_output_ms(t_ms: int, keeps: list[KeepRange]) -> int | None:
    """Map a source-timeline ms onto the cut (output) timeline. Returns None if
    t falls inside a cut (no keep contains it) — caption times never should,
    since F5 breaks segments at cuts."""
    offset = 0
    for k in keeps:
        if k.start_ms <= t_ms <= k.end_ms:
            return offset + (t_ms - k.start_ms)
        offset += k.duration_ms
    return None


def total_output_ms(keeps: list[KeepRange]) -> int:
    return sum(k.duration_ms for k in keeps)


# ----------------------------------------------------------------------------
# Source probing + target geometry
# ----------------------------------------------------------------------------

@dataclass(frozen=True)
class SourceInfo:
    width: int
    height: int
    duration_ms: int
    has_audio: bool


def probe_source(video_path: Path) -> SourceInfo:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,width,height",
        "-show_entries", "format=duration",
        "-of", "json", str(video_path),
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        raise ExportRejected(
            f"Couldn't read {video_path.name}: {(e.stderr or str(e)).strip()[:200]}"
        ) from e
    data = json.loads(out.stdout or "{}")
    width = height = 0
    has_audio = False
    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and not width:
            width, height = int(st.get("width") or 0), int(st.get("height") or 0)
        if st.get("codec_type") == "audio":
            has_audio = True
    if width == 0 or height == 0:
        raise ExportRejected(
            f"{video_path.name} has no video track — nothing to export."
        )
    dur = float(data.get("format", {}).get("duration") or 0.0)
    return SourceInfo(width, height, int(round(dur * 1000)), has_audio)


def _even(n: int) -> int:
    """H.264 (yuv420p) needs even dimensions."""
    n = int(round(n))
    return n if n % 2 == 0 else n + 1


def _target_dimensions(
    resolution: Resolution, aspect: AspectRatio, src_w: int, src_h: int
) -> tuple[int, int]:
    r = RES_BY_PRESET[resolution]
    if aspect == "16:9":
        return _even(r * 16 / 9), _even(r)
    if aspect == "9:16":
        return _even(r), _even(r * 16 / 9)
    if aspect == "1:1":
        return _even(r), _even(r)
    # original: scale to height r, preserve source aspect.
    return _even(src_w * r / src_h), _even(r)


def _crop_dimensions(
    aspect: AspectRatio, src_w: int, src_h: int
) -> tuple[int, int] | None:
    """Center-crop (w,h) to reach the target aspect, or None for 'original'.
    Computed numerically (no ffmpeg expressions) to dodge escaping issues."""
    if aspect == "original":
        return None
    aw, ah = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}[aspect]
    target = aw / ah
    src = src_w / src_h
    if src > target:                    # too wide → crop width
        return _even(src_h * target), _even(src_h)
    return _even(src_w), _even(src_w / target)  # too tall → crop height


# ----------------------------------------------------------------------------
# Caption rendering — effective text, PNG overlay (burn-in), SRT (sidecar)
# ----------------------------------------------------------------------------

def _text_overrides(edits: dict) -> dict[int, str]:
    out: dict[int, str] = {}
    for k, v in (edits.get("textOverrides") or {}).items():
        try:
            out[int(k)] = str(v)
        except (TypeError, ValueError):
            continue
    return out


def _word_text(idx: int, words: list, overrides: dict[int, str]) -> str:
    if idx in overrides:
        return overrides[idx]
    if 0 <= idx < len(words):
        return (words[idx].get("text") or "").strip()
    return ""


def _segment_plain_text(seg: dict, words: list, overrides: dict[int, str]) -> str:
    """Effective caption text (edited wins, else words with F2 overrides
    folded), transcribed case — for the SRT sidecar."""
    edited = seg.get("edited_text")
    if edited is not None:
        return str(edited)
    return " ".join(
        _word_text(int(w), words, overrides) for w in (seg.get("word_ids") or [])
    ).strip()


def _srt_time(ms: int) -> str:
    ms = max(0, ms)
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, msec = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{msec:03d}"


def _caption_words(
    seg: dict, words: list, overrides: dict[int, str], style_id: str,
) -> list[tuple[str, bool]]:
    """(word, is_accent) pairs for the renderer. Accent only on the Highlight
    style's highlight word; an edited caption is freeform (no accent)."""
    if seg.get("edited_text") is not None:
        return [(str(seg["edited_text"]), False)]
    hi = seg.get("highlight_word_id")
    is_hl = style_id == "highlight"
    out: list[tuple[str, bool]] = []
    for w in (seg.get("word_ids") or []):
        wi = int(w)
        out.append((_word_text(wi, words, overrides),
                    is_hl and hi is not None and wi == int(hi)))
    return out


def _build_caption_track(
    captions: dict, keeps: list[KeepRange], words: list, overrides: dict[int, str],
    target_wh: tuple[int, int], tmp_dir: Path, out_ms: int,
) -> bool:
    """Render each caption to a transparent PNG and write a concat-demuxer
    playlist (`captions.txt`) that shows each PNG for its output-timeline
    span with fully-transparent gaps between. ffmpeg reads this as one video
    input and we overlay it (ADR 0010). Returns False if nothing to burn."""
    from PIL import Image
    from sidecar.app.services.caption_render import render_caption

    w_px, h_px = target_wh
    style_id = captions.get("style") or "default"
    Image.new("RGBA", (w_px, h_px), (0, 0, 0, 0)).save(tmp_dir / "gap.png")

    entries: list[tuple[int, int, str]] = []
    segs = sorted((captions.get("segments") or []),
                  key=lambda s: int(s.get("start_ms", 0)))
    for i, seg in enumerate(segs):
        s = source_ms_to_output_ms(int(seg.get("start_ms", 0)), keeps)
        e = source_ms_to_output_ms(int(seg.get("end_ms", 0)), keeps)
        if s is None or e is None or e <= s:
            continue
        img = render_caption(_caption_words(seg, words, overrides, style_id),
                             style_id, w_px, h_px)
        fn = f"cap{i}.png"
        img.save(tmp_dir / fn)
        entries.append((s, e, fn))
    if not entries:
        return False

    lines = ["ffconcat version 1.0"]
    cursor = 0
    for s, e, fn in entries:
        if s > cursor:
            lines += ["file 'gap.png'", f"duration {(s - cursor) / 1000:.3f}"]
        lines += [f"file '{fn}'", f"duration {(e - s) / 1000:.3f}"]
        cursor = e
    if cursor < out_ms:
        lines += ["file 'gap.png'", f"duration {(out_ms - cursor) / 1000:.3f}"]
    lines.append("file 'gap.png'")   # concat quirk: repeat last file to hold it
    (tmp_dir / "captions.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def generate_srt(
    captions: dict, keeps: list[KeepRange], words: list, overrides: dict[int, str],
) -> str:
    """Plain SRT sidecar on the output timeline (F6.10 / Phase 4a). Escapes
    the angle brackets that would break SRT/HTML rendering (trip-up 4c)."""
    out: list[str] = []
    idx = 1
    for seg in (captions.get("segments") or []):
        start = source_ms_to_output_ms(int(seg.get("start_ms", 0)), keeps)
        end = source_ms_to_output_ms(int(seg.get("end_ms", 0)), keeps)
        if start is None or end is None or end <= start:
            continue
        text = _segment_plain_text(seg, words, overrides).replace(
            "<", "&lt;").replace(">", "&gt;")
        out.append(f"{idx}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
        idx += 1
    return "\n".join(out)


# ----------------------------------------------------------------------------
# FFmpeg command construction + run
# ----------------------------------------------------------------------------

def _build_filter_complex(
    keeps: list[KeepRange],
    audio_label: str,
    crop_wh: tuple[int, int] | None,
    target_wh: tuple[int, int],
    caption_label: str | None,
) -> str:
    n = len(keeps)
    parts: list[str] = []

    # --- video: split → trim per keep → concat ---
    v_in = [f"vs{i}" for i in range(n)]
    parts.append(f"[0:v]split={n}" + "".join(f"[{l}]" for l in v_in))
    for i, k in enumerate(keeps):
        parts.append(
            f"[{v_in[i]}]trim=start={k.start_ms / 1000:.3f}:end={k.end_ms / 1000:.3f},"
            f"setpts=PTS-STARTPTS[v{i}]"
        )
    parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vcat]")

    # --- video post: crop (aspect) → scale (resolution) → burn-in overlay ---
    post = []
    if crop_wh:
        post.append(f"crop={crop_wh[0]}:{crop_wh[1]}")
    post.append(f"scale={target_wh[0]}:{target_wh[1]}")
    if caption_label:
        # Burn in by compositing the pre-rendered caption track (a timed
        # sequence of transparent PNGs — see _build_caption_track / ADR 0010).
        parts.append("[vcat]" + ",".join(post) + "[vpre]")
        parts.append(f"[{caption_label}]format=rgba[capf]")
        parts.append("[vpre][capf]overlay=0:0:format=auto[vout]")
    else:
        parts.append("[vcat]" + ",".join(post) + "[vout]")

    # --- audio: asplit → atrim per keep → concat (same boundaries → in sync) ---
    a_in = [f"as{i}" for i in range(n)]
    parts.append(f"[{audio_label}]asplit={n}" + "".join(f"[{l}]" for l in a_in))
    for i, k in enumerate(keeps):
        parts.append(
            f"[{a_in[i]}]atrim=start={k.start_ms / 1000:.3f}:end={k.end_ms / 1000:.3f},"
            f"asetpts=PTS-STARTPTS[a{i}]"
        )
    parts.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[acat]")

    return ";".join(parts)


def _pick_audio(
    project_path: Path, audio_json: dict, source: SourceInfo
) -> tuple[Path | None, str]:
    """Return (extra_input_path or None, audio_label). Uses enhanced.wav when
    Studio Sound is on and the file exists (F4 → F6, acceptance #9); else the
    source's own audio."""
    enhanced = project_path / "enhanced.wav"
    if audio_json.get("studio_sound_enabled") and enhanced.is_file():
        # Sanity: enhanced.wav must match source length or cuts misalign
        # (trip-up #5). F4's afftdn preserves length; warn if it drifted.
        try:
            enh = probe_source_audio_ms(enhanced)
            if abs(enh - source.duration_ms) > 500:
                logger.warning(
                    "enhanced.wav length %dms vs source %dms — using it anyway",
                    enh, source.duration_ms,
                )
        except Exception:  # noqa: BLE001
            pass
        return enhanced, "1:a"
    return None, "0:a"


def probe_source_audio_ms(path: Path) -> int:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=30, check=True,
    )
    return int(round(float(out.stdout.strip() or 0.0) * 1000))


async def export_video(
    project_path: Path,
    output_path: Path,
    options: ExportOptions,
    progress_callback: ProgressCallback,
    cancel_token: asyncio.Event,
) -> ExportResult:
    """Compose transcript + cuts + audio choice + captions into output_path.mp4.

    Owns the scratch directory and the `.part` file: whatever happens inside
    (rejection, ffmpeg failure, cancellation, a bug), neither is left behind.
    """
    project_path = project_path.resolve()
    output_path = output_path.resolve()
    tmp_dir = Path(tempfile.mkdtemp(prefix="textbased-export-"))
    try:
        return await _export_video(
            project_path, output_path, options, progress_callback, cancel_token, tmp_dir
        )
    except BaseException:
        _cleanup(None, output_path.with_name(output_path.name + ".part"))
        raise
    finally:
        _cleanup(tmp_dir, None)


async def _export_video(
    project_path: Path,
    output_path: Path,
    options: ExportOptions,
    progress_callback: ProgressCallback,
    cancel_token: asyncio.Event,
    tmp_dir: Path,
) -> ExportResult:

    progress_callback(0.0, "Preparing...")
    manifest = _read_json(project_path / "manifest.json")
    transcript = _read_json(project_path / "transcript.json")
    edits = _read_json(project_path / "edits.json", default={})
    fillers = _read_json(project_path / "fillers.json", default={})
    audio_json = _read_json(project_path / "audio.json", default={})
    captions = _read_json(project_path / "captions.json", default={})

    video_path = Path(manifest["video_path"])
    if not video_path.is_file():
        raise ExportRejected(
            f"Source video not found: {video_path}. It may have moved since "
            "the project was created."
        )
    # ffprobe and the caption renderer below are blocking; keep them off the
    # event loop so job polls and cancel requests stay responsive.
    source = await asyncio.to_thread(probe_source, video_path)

    # The HTTP route checks this before creating the job; repeated here so
    # the CLI (and any future caller) can't burn empty boxes into a video.
    unsupported = burn_in_unsupported_reason(project_path, options.write_srt)
    if unsupported:
        raise ExportRejected(unsupported)

    if options.resolution == "4k" and source.height < MIN_SOURCE_HEIGHT_FOR_4K:
        raise ExportRejected(
            f"4K export needs a source at least {MIN_SOURCE_HEIGHT_FOR_4K}p tall "
            f"(this one is {source.height}p) — upscaling to 4K isn't real quality."
        )

    keeps = compute_keep_ranges(transcript, edits, fillers, source.duration_ms)
    if not keeps:
        raise ExportRejected("Every word is cut — there's nothing to export.")
    out_ms = total_output_ms(keeps)
    cut_ms = source.duration_ms - out_ms

    crop_wh = _crop_dimensions(options.aspect_ratio, source.width, source.height)
    target_wh = _target_dimensions(
        options.resolution, options.aspect_ratio, source.width, source.height
    )
    aud_path, aud_label = await asyncio.to_thread(
        _pick_audio, project_path, audio_json, source
    )

    # Burn-in caption track (unless the user chose the SRT sidecar). Rendered
    # to PNGs + a concat playlist in a temp dir; ffmpeg runs with cwd=tmp_dir
    # so it references bare filenames (no path escaping — trip-up #1).
    words = transcript.get("words") or []
    overrides = _text_overrides(edits)
    burn_in = (not options.write_srt) and bool(captions.get("segments"))
    caption_label: str | None = None
    if burn_in and await asyncio.to_thread(
        _build_caption_track, captions, keeps, words, overrides, target_wh, tmp_dir, out_ms
    ):
        # Inputs order: 0=source, [1=enhanced], then the caption concat.
        caption_label = f"{2 if aud_path is not None else 1}:v"

    filtergraph = _build_filter_complex(keeps, aud_label, crop_wh, target_wh, caption_label)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = output_path.with_name(output_path.name + ".part")
    if part_path.exists():
        part_path.unlink()

    title = manifest.get("name") or output_path.stem
    cmd = ["ffmpeg", "-y", "-nostdin"]
    cmd += ["-i", str(video_path)]
    if aud_path is not None:
        cmd += ["-i", str(aud_path)]
    if caption_label is not None:
        # The caption track (concat playlist) — relative to cwd=tmp_dir.
        cmd += ["-f", "concat", "-safe", "0", "-i", "captions.txt"]
    cmd += [
        "-filter_complex", filtergraph,
        "-map", "[vout]", "-map", "[acat]",
        "-c:v", "libx264", "-crf", str(CRF_BY_QUALITY[options.quality]),
        "-preset", "medium", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", AUDIO_BITRATE,
        "-movflags", "+faststart",           # QuickTime / web streaming (trip-up #9)
        "-map_metadata", "-1",
        # Spec 4c wanted encoder="TextBased", but libavformat's MP4 muxer
        # unconditionally stamps the container encoder tag with its own
        # Lavf version (verified; -metadata encoder= and use_metadata_tags
        # both lose). The app identity rides in `comment` instead.
        "-metadata", f"title={title}",
        "-metadata", "comment=Exported with TextBased",
        "-progress", "pipe:1", "-loglevel", "error",
        "-f", "mp4",                          # temp name ends in .part, so be explicit
        str(part_path),
    ]
    logger.info("export ffmpeg: %s keeps, %dx%d, crf %d",
                len(keeps), target_wh[0], target_wh[1], CRF_BY_QUALITY[options.quality])

    total_us = max(out_ms * 1000, 1)
    if cancel_token.is_set():
        _cleanup(tmp_dir, part_path)
        raise ExportCancelled("Export was cancelled.")

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        cwd=str(tmp_dir),  # so the caption concat/PNGs resolve by bare filename
    )
    # If the sidecar is killed mid-encode, the reaper stops ffmpeg and removes
    # the partial output (see reaper.py).
    reaper.watch(proc.pid, [part_path, tmp_dir])
    cancelled = False

    async def _watch_cancel() -> None:
        nonlocal cancelled
        while not cancel_token.is_set():
            await asyncio.sleep(0.1)
        cancelled = True
        await _terminate(proc)

    watcher = asyncio.create_task(_watch_cancel())
    assert proc.stdout is not None

    # Drain stderr CONCURRENTLY, not after wait(). ffmpeg writes progress to
    # stdout (pipe:1) and diagnostics to stderr; if a noisy input fills
    # stderr's ~64KB OS pipe buffer while we're still reading stdout, ffmpeg
    # blocks on the stderr write, stops emitting stdout, and the stdout loop
    # below deadlocks. A dedicated reader keeps both pipes flowing.
    stderr_chunks: list[bytes] = []

    async def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        async for chunk in proc.stderr:
            stderr_chunks.append(chunk)

    stderr_task = asyncio.create_task(_drain_stderr())
    try:
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                frac = min(us / total_us, 1.0)
                progress_callback(round(0.02 + frac * 0.96, 4), "Encoding video...")
        await proc.wait()
    finally:
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
        if proc.returncode is None:
            await _terminate(proc)
        try:
            await stderr_task
        except asyncio.CancelledError:
            pass
        reaper.release(proc.pid)

    if cancelled or cancel_token.is_set():
        _cleanup(tmp_dir, part_path)
        raise ExportCancelled("Export was cancelled.")
    if proc.returncode != 0:
        stderr = b"".join(stderr_chunks).decode(errors="replace").strip()
        _cleanup(tmp_dir, part_path)
        raise RuntimeError(
            f"ffmpeg failed (exit {proc.returncode}). Details: {stderr[:400] or '<no stderr>'}"
        )
    if not part_path.exists() or part_path.stat().st_size == 0:
        _cleanup(tmp_dir, part_path)
        raise RuntimeError("ffmpeg produced no output.")

    # Atomic-ish finalize: rename temp → final only on success.
    replacing = output_path.exists()
    os.replace(part_path, output_path)

    # SRT sidecar (burn_in off) — written next to the MP4 (Phase 4a / F6.10).
    srt_path: Path | None = None
    sidecar_path = output_path.with_suffix(".srt")
    if options.write_srt and captions.get("segments"):
        srt_path = sidecar_path
        srt_path.write_text(
            generate_srt(captions, keeps, words, overrides), encoding="utf-8"
        )
    elif replacing and sidecar_path.exists():
        # Burn-in (or no captions): a re-export over a name that previously
        # got an SRT sidecar would otherwise leave a stale, now-mismatched
        # .srt next to the fresh MP4. Remove it so the pair never disagrees.
        # Only when we replaced an existing MP4 (which the user confirmed):
        # an .srt sitting next to a brand-new output name is not ours.
        try:
            sidecar_path.unlink()
        except OSError:
            pass

    _cleanup(tmp_dir, None)
    progress_callback(1.0, "Done")
    logger.info("export complete: %s (%.1fs kept, %.1fs cut)",
                output_path.name, out_ms / 1000, cut_ms / 1000)
    return ExportResult(
        output_path=output_path, srt_path=srt_path,
        duration_seconds=round(out_ms / 1000, 3),
        kept_seconds=round(out_ms / 1000, 3),
        cut_seconds=round(cut_ms / 1000, 3),
        width=target_wh[0], height=target_wh[1],
    )


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        try:
            proc.terminate()
        except ProcessLookupError:
            return
    try:
        await asyncio.wait_for(proc.wait(), timeout=5.0)
    except asyncio.TimeoutError:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()


def _cleanup(tmp_dir: Path | None, part_path: Path | None) -> None:
    if part_path is not None and part_path.exists():
        try:
            part_path.unlink()
        except OSError:
            pass
    if tmp_dir is not None and tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _read_json(path: Path, default: dict | None = None) -> dict:
    # With a default given, the file is an OPTIONAL sidecar (edits, fillers,
    # audio, captions): a missing OR corrupt/non-dict file falls back to the
    # default rather than aborting the export — matching read_captions /
    # read_edits in projects.py. An optional sidecar must never take down the
    # app's headline deliverable. Required files (manifest, transcript;
    # default=None) still raise loudly.
    if default is not None:
        if not path.is_file():
            return dict(default)
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            return dict(default)
        return data if isinstance(data, dict) else dict(default)
    return json.loads(path.read_text())


def result_to_dict(r: ExportResult) -> dict:
    d = asdict(r)
    d["output_path"] = str(r.output_path)
    d["srt_path"] = str(r.srt_path) if r.srt_path else None
    return d


def _renderable(ch: str) -> bool:
    """Can the burn-in renderer draw this letter? Its fonts cover Latin, Greek
    and Cyrillic, drawn left to right with no shaping. Everything else
    (Devanagari and the other Indic scripts, Arabic, CJK…) either has no
    glyph or needs shaping Pillow isn't doing here."""
    return not ch.isalpha() or ord(ch) <= 0x052F or 0x1E00 <= ord(ch) <= 0x1FFF


def burn_in_unsupported_reason(project_path: Path, write_srt: bool) -> str | None:
    """Why burned-in captions can't be rendered for this project, or None.

    Refuse up front with a way out instead of burning empty boxes into
    someone's video. SRT export is unaffected: players render it themselves.
    """
    if write_srt:
        return None
    captions = _read_json(project_path / "captions.json", default={})
    if not captions.get("segments"):
        return None
    transcript = _read_json(project_path / "transcript.json", default={})
    edits = _read_json(project_path / "edits.json", default={})
    # Everything that can end up as caption text: transcript words, text
    # overrides from find-and-replace, and per-segment caption edits.
    blob = json.dumps(
        [transcript.get("words"), edits.get("textOverrides"), captions.get("segments")],
        ensure_ascii=False, default=str,
    )
    if not all(_renderable(ch) for ch in blob):
        return (
            "Burned-in captions can only render Latin script for now, and this "
            "transcript has text in another script (Hindi in Devanagari, for "
            "example). Turn off \"Burn-in captions\" in the Captions panel to "
            "export an .srt file next to the video instead, then export again."
        )
    return None


def project_has_captions(project_path: Path) -> bool:
    """True when captions.json holds at least one segment, i.e. when an export
    in SRT mode will actually write an .srt file."""
    return bool(_read_json(project_path / "captions.json", default={}).get("segments"))


def derive_write_srt(project_path: Path) -> bool:
    """Single source of truth for burn-in vs SRT sidecar (build spec Phase 2:
    "write_srt derives from captions.json.burn_in — don't duplicate state").
    The captions panel (F5) owns the burn_in toggle; both the CLI and the HTTP
    route call this instead of taking write_srt as input.

    burn_in defaults to True, so a missing or unreadable captions.json means
    burn-in (write_srt=False) — matching what the F5 overlay shows on screen.
    """
    captions_path = project_path / "captions.json"
    if captions_path.is_file():
        try:
            data = json.loads(captions_path.read_text())
        except (json.JSONDecodeError, OSError):
            return False
        # A valid-but-non-dict captions.json (null, [], "x") is "unreadable"
        # too — .get would otherwise AttributeError past the except above.
        if isinstance(data, dict):
            return not data.get("burn_in", True)
    return False
