import {
  AfterViewInit,
  Component,
  computed,
  DestroyRef,
  ElementRef,
  inject,
  input,
  OnDestroy,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { convertFileSrc } from '@tauri-apps/api/core';

import { CaptionRow, CaptionsPanelComponent } from '../captions-panel/captions-panel.component';
import { ExportModalComponent } from '../export-modal/export-modal.component';
import { IconComponent } from '../icon/icon.component';
import { FillerReviewModalComponent } from '../filler-review-modal/filler-review-modal.component';
import { ProjectService } from '../project.service';
import {
  AudioPayload,
  CaptionSegment,
  CaptionStyleId,
  CaptionsPayload,
  EditsPayload,
  FillerMatch,
  FillersPayload,
  Transcript,
  Word,
} from '../sidecar.types';

/** How often (max) we update the .playing word class — see F2 trip-up
 * about timeupdate firing 4-50Hz on different browsers. 50ms = 20Hz, the
 * F2 prompt's target. */
const PLAYBACK_TICK_MS = 50;

/** When the user scrolls manually we pause auto-scroll for this long
 * (per F2 trip-up #5). Resumes once they're idle. */
const USER_SCROLL_YIELD_MS = 3000;

/** Pixel-distance threshold for click vs drag (F2 trip-up #2). Anything
 * below this is a click. */
const DRAG_THRESHOLD_PX = 3;

/** Epsilon added when seeking past a cut, so the next timeupdate doesn't
 * land back inside the same cut and re-trigger the skip. F2 trip-up #4
 * documents the tradeoff. */
const CUT_SKIP_EPSILON_MS = 10;

/** Lead time on cut-entry detection. We pause+seek this many ms BEFORE
 * the cut's start. Has to be long enough to cover (a) the rAF detection
 * granularity (~16ms), (b) the OS-level speaker buffer that keeps playing
 * after `pause()` (~30-50ms on WebKit/macOS), and (c) any extra browser
 * latency. 80ms gives plenty of margin. The cost is that we clip up to
 * 80ms of the *previous* word's trailing audio — usually imperceptible
 * because word tails fade rather than terminate sharply, and the
 * alternative (audible cut content) is worse. */
const CUT_LEAD_TIME_MS = 80;

interface WordIndexEntry {
  word: Word;
  index: number;       // position in transcript.words[]
  startMs: number;     // pre-multiplied so we don't redo it in the search loop
  endMs: number;
}

/** F2 Phase 2 selection — a range of word indices. Direction (anchor
 * before/after focus) doesn't matter for display; we always derive
 * `[lo, hi]` from the pair. */
interface Selection {
  anchorIdx: number;
  focusIdx: number;
}

/** F2 Phase 2 cut — same shape we'll persist to edits.json in Phase 4. */
interface CutRange {
  id: string;
  startIdx: number;     // inclusive
  endIdx: number;       // inclusive
  reason: 'manual' | 'filler' | 'silence';
  createdAt: string;    // ISO timestamp
}

/** Transient state during a mousedown→mouseup gesture on a word. */
interface DragGesture {
  startIdx: number;
  startX: number;
  startY: number;
  pastThreshold: boolean;
}

/** F2 Phase 3 edit operations. Stored on the undo stack; each op knows
 * how to apply and reverse itself. The `batch` variant lets a single
 * user action (e.g. cut-with-merge, replace-all, F3 filler removal)
 * be undone in one step rather than one micro-op per slot.
 *
 * `replaceText.before` is `null` when there was no override before this
 * op fired — on reverse we DELETE the entry rather than set it to the
 * original text. That keeps `textOverrides` minimal (no entries equal
 * to the underlying transcript) and lets persistence tests assert an
 * empty map after an undo.
 *
 * `updateFillerAcceptance` was added for F3 Phase 3e: the bulk "Remove
 * fillers" action flips an `accepted` flag on each filler AND creates
 * cuts. Undoing the whole batch must revert BOTH state changes — the
 * cuts go away and the filler counts come back. */
type EditOperation =
  | { kind: 'addCut'; cut: CutRange }
  | { kind: 'removeCut'; cut: CutRange }
  | { kind: 'replaceText'; wordIdx: number; before: string | null; after: string }
  | {
      kind: 'updateFillerAcceptance';
      fillerId: string;
      before: boolean | null;
      after: boolean | null;
    }
  | { kind: 'batch'; ops: EditOperation[] };

/** Per F2 Phase 3b: cap the undo stack to bound memory. The PRD's
 * minimum is 100; we give 2x headroom. */
const UNDO_STACK_CAP = 200;

/** Debounce window for auto-save (F2 Phase 4a). 500ms feels instant on
 * the user side and batches rapid undo/redo bursts into a single PUT. */
const AUTOSAVE_DEBOUNCE_MS = 500;

/** F4: how often to poll a running enhance job. afftdn is fast (~240x
 * realtime, so a 2hr clip is ~30s); 1s keeps the bar lively without
 * hammering the sidecar. */
const ENHANCE_POLL_INTERVAL_MS = 1000;

/** F4: max tolerated drift between the enhanced <audio> and the <video>
 * before we resync currentTime. 150ms is inaudible for an A/B noise
 * comparison and avoids constant micro-seeks that themselves cause glitches. */
const ENHANCED_SYNC_TOLERANCE_S = 0.15;

@Component({
  selector: 'app-transcript-editor',
  standalone: true,
  imports: [DecimalPipe, FillerReviewModalComponent, CaptionsPanelComponent, ExportModalComponent, IconComponent],
  templateUrl: './transcript-editor.component.html',
  styleUrl: './transcript-editor.component.css',
})
export class TranscriptEditorComponent implements AfterViewInit, OnDestroy {
  private readonly destroyRef = inject(DestroyRef);
  private readonly host = inject(ElementRef<HTMLElement>);
  private readonly projects = inject(ProjectService);

  readonly transcript = input.required<Transcript>();
  readonly videoName = input<string>('Untitled');
  /** Absolute filesystem path to the source video — passed by AppComponent
   * from project.video_path. We convert via convertFileSrc() so the
   * WebView's asset protocol can stream it. */
  readonly videoPath = input.required<string>();
  /** Project ID — needed to auto-save edits.json (F2 Phase 4). */
  readonly projectId = input.required<string>();
  /** Absolute path to the .ccproj dir — used to build the enhanced.wav
   * src for F4's A/B compare. */
  readonly projectPath = input<string>('');
  /** Edits loaded from disk on project open. Populates cuts +
   * textOverrides on first paint. Subsequent edits go through `commit()`
   * which auto-saves via the debounced writer. */
  readonly initialEdits = input<EditsPayload | null>(null);
  /** F3: Detected fillers loaded from fillers.json on project open. */
  readonly initialFillers = input<FillersPayload | null>(null);
  /** F4: Studio Sound state loaded from audio.json on project open. */
  readonly initialAudio = input<AudioPayload | null>(null);

  /** F1 affordance — header back-arrow. F2 will replace with a project menu. */
  readonly back = output<void>();

  // ---- view children ----
  private readonly videoEl = viewChild.required<ElementRef<HTMLVideoElement>>('videoEl');
  private readonly transcriptScroller = viewChild.required<ElementRef<HTMLElement>>('transcriptScroller');
  /** F4: hidden <audio> carrying enhanced.wav, kept in sync with the video
   * for the A/B compare. Optional — only meaningful once enhanced audio
   * exists; guard every use with `?.`. */
  private readonly enhancedAudioEl = viewChild<ElementRef<HTMLAudioElement>>('enhancedAudioEl');

  // ---- derived ----
  readonly durationLabel = computed(() => this.formatClock(this.transcript().duration_seconds));
  readonly wordCount = computed(() => this.transcript().words.length);
  readonly videoSrc = computed(() => {
    const p = this.videoPath();
    if (!p) return '';
    try {
      return convertFileSrc(p);
    } catch {
      // `convertFileSrc` reads Tauri-injected globals; in E2E / browser
      // dev mode they're absent and the call throws synchronously, which
      // would otherwise abort template rendering for the entire editor.
      // Returning an empty src means the <video> won't load — fine for
      // tests that don't exercise playback.
      return '';
    }
  });
  /** F4: asset-protocol URL for enhanced.wav, empty until it exists.
   * Same convertFileSrc guard as videoSrc (throws in browser/E2E mode). */
  readonly enhancedAudioSrc = computed(() => {
    if (!this.enhancedAvailable()) return '';
    const dir = this.projectPath();
    if (!dir) return '';
    try {
      return convertFileSrc(`${dir}/enhanced.wav`);
    } catch {
      return '';
    }
  });
  /** Precomputed index — built once when the transcript input is read. Word
   * IDs are the array indices (stable for the lifetime of a project, per F1
   * data model). */
  readonly wordIndex = computed<WordIndexEntry[]>(() => this.transcript().words.map((w, index) => ({
    word: w,
    index,
    startMs: w.start * 1000,
    endMs: w.end * 1000,
  })));

  // ---- playback state ----
  readonly playingWordIndex = signal<number>(-1);
  readonly currentTimeMs = signal<number>(0);
  readonly durationMs = signal<number>(0);
  /** Duration for the transport UI: the video's own once metadata loads,
   * else the transcript's known length so it never reads "0:00" while the
   * <video> has no source (browser/E2E) or is still loading (audit P8). */
  readonly transportDurationMs = computed<number>(
    () => this.durationMs() || Math.round(this.transcript().duration_seconds * 1000),
  );
  readonly isPlaying = signal<boolean>(false);
  readonly volume = signal<number>(1);
  readonly muted = signal<boolean>(false);

  // ---- F2 Phase 2: selection + cuts ----
  readonly selection = signal<Selection | null>(null);

  /** True when the current selection was made with the keyboard. Lets a
   * single-word selection show its highlight (the caret position) without
   * making every mouse click light up a word. */
  readonly keyboardSelection = signal<boolean>(false);
  readonly cuts = signal<CutRange[]>([]);

  // ---- F2 Phase 3: undo/redo + text overrides ----
  /** Per-word text overrides applied via Find & Replace (Phase 5). Keyed
   * by word index. An entry maps wordIdx → newText. The original text is
   * still in transcript.words[idx].text and is what we revert to on
   * undo. Rendering uses `displayText(idx)` to fold the override in. */
  readonly textOverrides = signal<Record<number, string>>({});

  readonly canUndo = signal<boolean>(false);
  readonly canRedo = signal<boolean>(false);

  private undoStack: EditOperation[] = [];
  private redoStack: EditOperation[] = [];

  // ---- F3 Phase 3: fillers ----
  /** Full filler list from the most recent detection. The whole array
   * persists; `accepted` is the per-match decision state. */
  readonly fillers = signal<FillerMatch[]>([]);
  /** Mirrors the rest of the fillers.json envelope so we can PUT it
   * back unchanged. */
  private fillersMeta = signal<Omit<FillersPayload, 'matches'>>({
    version: 1, detected_at: null, filler_list_used: [],
  });

  /** Word indices touched by ANY filler (regardless of accepted state).
   * Rejected fillers stay visually marked per F3 Phase 3f. */
  readonly fillerWordSet = computed<Set<number>>(() => {
    const set = new Set<number>();
    for (const f of this.fillers()) {
      for (const wid of f.word_ids) set.add(wid);
    }
    return set;
  });

  /** Count of fillers awaiting a decision (accepted === null). Drives
   * the "Remove fillers (N)" toolbar button. */
  readonly pendingFillerCount = computed<number>(
    () => this.fillers().filter((f) => f.accepted === null).length
  );

  /** Pre-filtered list the modal binds to so we don't recompute on
   * every checkbox toggle inside the modal. */
  readonly pendingFillersForModal = computed<FillerMatch[]>(
    () => this.fillers().filter((f) => f.accepted === null)
  );

  readonly fillerModalOpen = signal<boolean>(false);

  // ---- F6: export ----
  readonly exportModalOpen = signal<boolean>(false);
  /** Source video pixel height (from loadedmetadata) — 0 until known.
   * Gates the 4K preset in the export modal. */
  readonly sourceVideoHeight = signal<number>(0);
  /** What the export will do with captions — mirrors the sidecar's
   * derivation (burn_in from captions.json; no segments → nothing). */
  readonly exportCaptionMode = computed<'burn-in' | 'srt' | 'none'>(() => {
    if (this.captionSegments().length === 0) return 'none';
    return this.captionBurnIn() ? 'burn-in' : 'srt';
  });

  // ---- F4: Studio Sound (noise reduction) ----
  /** User's toggle (F4.7/F4.8). Drives whether export uses enhanced audio. */
  readonly studioSoundEnabled = signal<boolean>(false);
  /** enhanced.wav exists on disk (audio.enhanced_at !== null). Gates the
   * A/B control and the "re-run vs just toggle" branch. */
  readonly enhancedAvailable = signal<boolean>(false);
  /** A background enhance job is running (F4.3) — drives the inline
   * progress indicator; the editor stays usable meanwhile. */
  readonly enhancing = signal<boolean>(false);
  readonly enhanceProgress = signal<number>(0);   // 0..1
  readonly enhanceEtaSeconds = signal<number | null>(null);
  readonly enhanceError = signal<string | null>(null);
  /** A/B audio selection (F4.5). 'enhanced' routes enhanced.wav as the
   * audible track; 'original' uses the video's own audio. Only meaningful
   * when enhancedAvailable(). */
  readonly audioMode = signal<'original' | 'enhanced'>('original');

  private enhanceJobId: string | null = null;
  private enhancePollTimer: ReturnType<typeof setTimeout> | null = null;
  private enhanceStartedAt = 0;

  // ---- F5: captions ----
  /** Which control tab is showing in the right column. */
  readonly rightTab = signal<'audio' | 'captions'>('audio');

  /** Raw segments from the sidecar (text is the as-transcribed base). */
  readonly captionSegments = signal<CaptionSegment[]>([]);
  readonly captionStyle = signal<CaptionStyleId>('default');
  readonly captionBurnIn = signal<boolean>(true);

  private captionSaveTimer: ReturnType<typeof setTimeout> | null = null;
  private captionRegenTimer: ReturnType<typeof setTimeout> | null = null;
  /** Signature of the cut set at last caption (re)generation — lets us
   * regenerate only when cuts actually change the grouping, not on every
   * text edit (those are folded client-side; see captionRows). */
  private lastCutSig = '';

  /** Effective text for a segment: the user's caption edit wins; otherwise
   * the segment's words rendered through F2's `displayText` so a Replace-All
   * in the transcript folds in instantly (F5.5) with no round-trip. Always
   * transcribed case — CSS handles the visual uppercase in the overlay. */
  private captionText(seg: CaptionSegment): string {
    if (seg.edited_text !== null) return seg.edited_text;
    return seg.word_ids.map((wid) => this.displayText(wid)).join(' ');
  }

  /** Flattened rows for the captions panel list. Recomputes when segments OR
   * textOverrides change (displayText reads the overrides signal). */
  readonly captionRows = computed<CaptionRow[]>(() =>
    this.captionSegments().map((s) => ({
      id: s.id,
      startMs: s.start_ms,
      text: this.captionText(s),
      isEdited: s.edited_text !== null,
    })),
  );

  /** First few non-cut words — sample text for the style preview cards (F5 4e). */
  readonly captionSampleText = computed<string>(() => {
    const cutSet = this.cutIndexSet();
    const out: string[] = [];
    const words = this.transcript().words;
    for (let i = 0; i < words.length && out.length < 4; i++) {
      if (!cutSet.has(i)) out.push(this.displayText(i));
    }
    return out.join(' ');
  });

  /** Segment under the playhead (drives the overlay). Computed from
   * currentTimeMs, which is updated at ~20Hz by onTimeUpdate (same throttle
   * as the word highlight) and on every seek. */
  readonly activeCaptionId = computed<string | null>(() => {
    const ms = this.currentTimeMs();
    for (const s of this.captionSegments()) {
      if (s.start_ms <= ms && ms < s.end_ms) return s.id;
    }
    return null;  // gaps / cut spans → no caption (F5 Phase 3e)
  });

  /** The overlay's word list for the active caption, with the Highlight
   * accent flag per word. Empty when nothing should show. */
  readonly activeOverlayWords = computed<{ text: string; accent: boolean }[]>(() => {
    const id = this.activeCaptionId();
    if (id === null) return [];
    const seg = this.captionSegments().find((s) => s.id === id);
    if (!seg) return [];
    if (seg.edited_text !== null) {
      // A hand-edited caption is freeform text — no per-word accent mapping.
      return [{ text: seg.edited_text, accent: false }];
    }
    const isHighlight = this.captionStyle() === 'highlight';
    return seg.word_ids.map((wid) => ({
      text: this.displayText(wid),
      accent: isHighlight && wid === seg.highlight_word_id,
    }));
  });

  /** Active caption as one plain string — used for every style except
   * Highlight (which needs per-word spans for the accent). A single text run
   * wraps naturally at spaces. */
  readonly activeCaptionPlainText = computed<string>(() =>
    this.activeOverlayWords().map((w) => w.text).join(' '),
  );

  // ---- F2 Phase 5: search + replace ----
  readonly searchOpen = signal<boolean>(false);
  readonly searchShowReplace = signal<boolean>(false);
  readonly searchQuery = signal<string>('');
  readonly replaceQuery = signal<string>('');
  readonly activeMatchIdx = signal<number>(0);

  /** Word indices that match the current search query, case-insensitive
   * substring. Cut words are skipped — searching them feels broken
   * because the user expects search to operate on the edited transcript
   * (F2 Phase 5a). */
  readonly searchMatches = computed<number[]>(() => {
    const q = this.searchQuery().trim().toLowerCase();
    if (!q) return [];
    const words = this.transcript().words;
    const cutSet = this.cutIndexSet();
    const overrides = this.textOverrides();
    const matches: number[] = [];
    for (let i = 0; i < words.length; i++) {
      if (cutSet.has(i)) continue;
      const txt = (overrides[i] ?? words[i].text).toLowerCase();
      if (txt.includes(q)) matches.push(i);
    }
    return matches;
  });

  readonly searchMatchSet = computed<Set<number>>(() => new Set(this.searchMatches()));

  readonly activeMatchWordIdx = computed<number>(() => {
    const matches = this.searchMatches();
    if (matches.length === 0) return -1;
    return matches[this.activeMatchIdx() % matches.length];
  });

  /** Membership lookups used in the template — recomputed only when the
   * source signals change. */
  readonly selectionRange = computed<[number, number] | null>(() => {
    const s = this.selection();
    if (!s) return null;
    return s.anchorIdx <= s.focusIdx
      ? [s.anchorIdx, s.focusIdx]
      : [s.focusIdx, s.anchorIdx];
  });

  /** A Set so .has() in the template is O(1). For 321 words it'd be fine
   * either way; for a 2hr transcript (~30k words) this matters. */
  readonly cutIndexSet = computed<Set<number>>(() => {
    const set = new Set<number>();
    for (const c of this.cuts()) {
      for (let i = c.startIdx; i <= c.endIdx; i++) set.add(i);
    }
    return set;
  });

  /** Cut duration in seconds — sum of (word.end - word.start) for cut
   * words. Recomputed on every cuts() change. */
  readonly cutDurationSec = computed<number>(() => {
    const words = this.transcript().words;
    let total = 0;
    for (const c of this.cuts()) {
      for (let i = c.startIdx; i <= c.endIdx; i++) {
        const w = words[i];
        if (w) total += w.end - w.start;
      }
    }
    return total;
  });

  readonly outputDurationSec = computed<number>(
    () => Math.max(0, this.transcript().duration_seconds - this.cutDurationSec())
  );

  // ---- internal: throttle + user-scroll yield + drag gesture + rAF ----
  private lastTickAt = 0;
  private userScrollUntil = 0;
  private suppressOurNextScroll = false;
  private drag: DragGesture | null = null;
  /** Animation-frame ID for the cut-skip loop. Only runs while playing. */
  private skipLoopId: number | null = null;
  /** Latest-only debounce timer for the edits.json autosave (Phase 4a).
   * New edits cancel the pending save and restart the timer so we never
   * have two in-flight PUTs racing (F2 trip-up #8). */
  private saveTimerId: ReturnType<typeof setTimeout> | null = null;

  // Web Audio graph for sample-precise muting across cut boundaries.
  // HTML5 video's `muted` / `volume` flags don't reach the pre-decode
  // buffer on WebKit/macOS, but a GainNode in the audio graph is applied
  // at output and silences buffered samples immediately. Set up lazily on
  // first play (AudioContext can't be created without a user gesture in
  // some webview configurations).
  private audioCtx: AudioContext | null = null;
  private audioGain: GainNode | null = null;
  private audioSrc: MediaElementAudioSourceNode | null = null;

  ngAfterViewInit(): void {
    // Phase 4b: hydrate cuts + text overrides from the edits payload that
    // came in on the project-load response. Doing this in afterViewInit
    // (not the constructor) means the cuts signal is set after the
    // template's first paint, but that's fine — the rAF skip loop only
    // runs while playing, and the user hasn't pressed play yet.
    const e = this.initialEdits();
    if (e) {
      if (Array.isArray(e.cuts) && e.cuts.length > 0) this.cuts.set(e.cuts);
      if (e.textOverrides && Object.keys(e.textOverrides).length > 0) {
        // Persisted keys are strings ("47"); we use numeric indices in
        // the rest of the component.
        const numeric: Record<number, string> = {};
        for (const [k, v] of Object.entries(e.textOverrides)) numeric[Number(k)] = v;
        this.textOverrides.set(numeric);
      }
    }

    // F3: hydrate fillers from the project-load response.
    const f = this.initialFillers();
    if (f) {
      this.fillersMeta.set({
        version: f.version,
        detected_at: f.detected_at,
        filler_list_used: f.filler_list_used ?? [],
      });
      this.fillers.set(Array.isArray(f.matches) ? f.matches : []);
    }

    // F4: hydrate Studio Sound state from audio.json. If it was enabled
    // and enhanced.wav exists, default the A/B to Enhanced so playback
    // matches the persisted choice (F4.8). applyAudioRouting waits until
    // metadata loads (the <audio> element may not be ready to seek yet).
    const a = this.initialAudio();
    if (a) {
      this.enhancedAvailable.set(a.enhanced_at !== null);
      this.studioSoundEnabled.set(a.studio_sound_enabled);
      this.audioMode.set(
        a.studio_sound_enabled && a.enhanced_at !== null ? 'enhanced' : 'original',
      );
      this.applyAudioMuteVolume();
    }

    // F5: load captions (the GET auto-generates from the transcript on first
    // read). Baseline the cut signature so the first user cut — not this
    // hydration — is what triggers a regeneration.
    this.lastCutSig = this.cutSignature();
    void this.loadCaptions();

    // Editor-wide keyboard handler. Covers:
    //   Space          play/pause toggle
    //   Delete/⌫       toggle cut on current selection (Phase 2)
    //   Escape         clear selection (Phase 2)
    // All bail out when focus is in an input/textarea (Phase 5 adds a
    // find input — F2 trip-up #7 — so this guard ships before it's needed).
    const onKey = (e: KeyboardEvent) => {
      // F2 trip-up #7: undo/redo in an input should be browser-default
      // (text-field undo), not transcript undo. The Phase 5 find/replace
      // inputs rely on this guard.
      if (this.isTypingInInput(e.target)) return;

      const mod = e.metaKey || e.ctrlKey;

      if (mod && (e.key === 'z' || e.key === 'Z')) {
        e.preventDefault();
        if (e.shiftKey) this.redo();
        else this.undo();
        return;
      }
      if (mod && (e.key === 'y' || e.key === 'Y')) {
        // Windows-convention redo, also accepted on Mac.
        e.preventDefault();
        this.redo();
        return;
      }

      // F2 Phase 5: Cmd+F opens search; Cmd+H opens with the replace
      // row visible. preventDefault overrides macOS's Cmd+H "hide window"
      // — losing that shortcut is an explicit tradeoff in the F2 prompt.
      if (mod && (e.key === 'f' || e.key === 'F')) {
        e.preventDefault();
        this.openSearch(false);
        return;
      }
      if (mod && (e.key === 'h' || e.key === 'H')) {
        e.preventDefault();
        this.openSearch(true);
        return;
      }

      // Descript-style "edit like a doc": Cmd+A selects the whole transcript
      // so the usual select-all → Delete reflex works.
      if (mod && (e.key === 'a' || e.key === 'A')) {
        const words = this.wordIndex();
        if (words.length > 0) {
          e.preventDefault();
          this.keyboardSelection.set(true);
          this.selection.set({ anchorIdx: 0, focusIdx: words.length - 1 });
        }
        return;
      }

      // Arrow keys walk the selection word-by-word; Shift extends it. Without
      // this the transcript can only be selected with a mouse, which is the
      // main thing that makes it feel unlike a text document.
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        const words = this.wordIndex();
        if (words.length === 0) return;
        e.preventDefault();
        const step = e.key === 'ArrowRight' ? 1 : -1;
        const cur = this.selection();
        if (cur === null) {
          // No selection yet: start from whatever is playing, else the top.
          const seed = Math.max(0, this.playingWordIndex());
          this.keyboardSelection.set(true);
          this.selection.set({ anchorIdx: seed, focusIdx: seed });
          this.scrollWordIntoView(seed);
          return;
        }
        const focus = Math.min(words.length - 1, Math.max(0, cur.focusIdx + step));
        this.keyboardSelection.set(true);
        this.selection.set(
          e.shiftKey
            ? { anchorIdx: cur.anchorIdx, focusIdx: focus }   // extend
            : { anchorIdx: focus, focusIdx: focus },          // collapse + move
        );
        this.scrollWordIntoView(focus);
        return;
      }

      if (e.code === 'Space') {
        e.preventDefault();
        this.togglePlay();
        return;
      }
      if (e.key === 'Delete' || e.key === 'Backspace') {
        if (this.selection() !== null) {
          e.preventDefault();
          this.toggleCutOnSelection();
        }
        return;
      }
      if (e.key === 'Escape') {
        if (this.selection() !== null) this.selection.set(null);
        return;
      }
    };
    window.addEventListener('keydown', onKey);
    this.destroyRef.onDestroy(() => window.removeEventListener('keydown', onKey));

    // Click-outside detection: clear selection when the user clicks
    // outside the transcript-edit surface (transcript + video + transport).
    // F2 trip-up #6: clicking the video / scrubber / play button should
    // NOT clear selection because they're part of the same logical surface.
    const onWindowMouseDown = (e: MouseEvent) => {
      if (!(e.target instanceof HTMLElement)) return;
      // .editor-shell is the union we treat as "the editor surface".
      // Clicks inside it preserve selection; the per-word mousedown handler
      // updates selection separately.
      if (e.target.closest('.editor-shell')) return;
      this.selection.set(null);
    };
    window.addEventListener('mousedown', onWindowMouseDown);
    this.destroyRef.onDestroy(() => window.removeEventListener('mousedown', onWindowMouseDown));

    // Scroll detection on the transcript pane. Anything that isn't our own
    // programmatic scroll counts as a user gesture and yields auto-scroll.
    const scroller = this.transcriptScroller().nativeElement;
    const onScroll = () => {
      if (this.suppressOurNextScroll) {
        this.suppressOurNextScroll = false;
        return;
      }
      this.userScrollUntil = performance.now() + USER_SCROLL_YIELD_MS;
    };
    scroller.addEventListener('scroll', onScroll, { passive: true });
    this.destroyRef.onDestroy(() => scroller.removeEventListener('scroll', onScroll));
  }

  ngOnDestroy(): void {
    this.stopSkipLoop();
    // Flush any pending autosave synchronously so the user's last edits
    // don't get lost on view-swap.
    if (this.saveTimerId !== null) {
      clearTimeout(this.saveTimerId);
      this.saveTimerId = null;
      this.doSave();
    }
    // F4: stop polling any in-flight enhance job. The job keeps running in
    // the sidecar; if the user reopens the project we'll pick up its result
    // from audio.json. We don't cancel it — a near-done enhance is cheap to
    // let finish, and cancelling on every view-swap would be surprising.
    if (this.enhancePollTimer !== null) {
      clearTimeout(this.enhancePollTimer);
      this.enhancePollTimer = null;
    }
    // F5: flush a pending caption edit so it survives a quick view-swap, and
    // drop the regen timer.
    if (this.captionSaveTimer !== null) {
      clearTimeout(this.captionSaveTimer);
      this.captionSaveTimer = null;
      void this.doCaptionSave();
    }
    if (this.captionRegenTimer !== null) {
      clearTimeout(this.captionRegenTimer);
      this.captionRegenTimer = null;
    }
    // The video element pauses itself on tear-down; no other cleanup needed.
  }

  // ---------- transport ----------

  togglePlay(): void {
    const v = this.videoEl().nativeElement;
    if (v.paused) {
      v.play().catch(() => { /* user gesture lost; will retry on next click */ });
    } else {
      v.pause();
    }
  }

  onPlay(): void {
    this.isPlaying.set(true);
    this.ensureAudioGraph();
    // Now the graph exists, set its gain to match the current A/B selection
    // (silences the original in Enhanced mode from the very first frame).
    this.applyAudioMuteVolume();
    this.startSkipLoop();
    // F4: start the enhanced track in lock-step if we're A/B-ing it.
    this.syncEnhancedToVideo({ hardSeek: true });
  }

  /** Lazy one-time wiring of the video's audio through a Web Audio graph
   * so we can mute samples at the output stage. Once
   * MediaElementAudioSourceNode is created, the element's audio is routed
   * exclusively through the graph — its `volume` / `muted` are still
   * respected, but we now also have a GainNode we can zero out. */
  private ensureAudioGraph(): void {
    if (this.audioCtx) {
      // Already wired up. Just make sure the context is running — on
      // WebKit it can suspend itself on tab/window backgrounding and
      // needs an explicit resume() to start passing samples again.
      if (this.audioCtx.state === 'suspended') {
        this.audioCtx.resume().catch(() => { /* nothing to do */ });
      }
      return;
    }
    try {
      const AC = (window.AudioContext || (window as any).webkitAudioContext) as typeof AudioContext;
      const ctx = new AC();
      const src = ctx.createMediaElementSource(this.videoEl().nativeElement);
      const gain = ctx.createGain();
      // Start at the level the current A/B selection wants — if the user
      // enabled Enhanced before pressing play, the original must be muted
      // the instant the graph goes live (else both tracks blare at once).
      gain.gain.value = this.originalAudioGain();
      src.connect(gain).connect(ctx.destination);
      if (ctx.state === 'suspended') {
        // Resume in a microtask so the createMediaElementSource call
        // doesn't lose its user-gesture credit.
        ctx.resume().catch(() => { /* nothing to do */ });
      }
      this.audioCtx = ctx;
      this.audioSrc = src;
      this.audioGain = gain;
    } catch (e) {
      // If AudioContext can't be created (e.g. no user gesture yet),
      // fall back to pause-seek-resume only. Worst case: small residual
      // audio bleed at cut boundaries, which we already tolerate.
      this.audioCtx = null;
    }
  }
  onPause(): void {
    this.isPlaying.set(false);
    this.stopSkipLoop();
    this.pauseEnhanced();
  }
  onEnded(): void {
    this.isPlaying.set(false);
    this.stopSkipLoop();
    this.pauseEnhanced();
  }

  onLoadedMetadata(): void {
    const v = this.videoEl().nativeElement;
    this.durationMs.set(v.duration * 1000);
    // F6: source height gates the 4K preset in the export modal (trip-up #7).
    this.sourceVideoHeight.set(v.videoHeight || 0);
  }

  onTimeUpdate(): void {
    // Word-highlight only. Cut-skip moved to a 60Hz rAF loop because
    // WebKit on macOS only fires `timeupdate` ~4Hz, which lets up to
    // 250ms of cut audio play before the throttled handler seeks past
    // it — audible for any cut longer than a syllable.
    const now = performance.now();
    if (now - this.lastTickAt < PLAYBACK_TICK_MS) return;
    this.lastTickAt = now;
    const v = this.videoEl().nativeElement;
    const ms = v.currentTime * 1000;
    this.currentTimeMs.set(ms);
    this.updatePlayingWord(ms);
    // F4: correct any drift on the enhanced track (best-effort A/B sync).
    this.syncEnhancedToVideo();
  }

  /** rAF loop, runs while playing. Reads currentTime every frame (~60Hz)
   * and pause-seek-resumes past any cut the playhead has entered (or is
   * about to, within CUT_LEAD_TIME_MS). Stops on pause/ended so we don't
   * burn CPU when nothing is moving.
   *
   * Why pause-seek-resume rather than just setting currentTime: WebKit on
   * macOS buffers audio samples ahead of currentTime. Setting muted=true
   * or just changing currentTime mid-playback still lets queued samples
   * play out — typically 30-100ms of cut audio. Pausing first dumps the
   * audio pipeline; on `seeked` we resume play. Net cost: a small (<50ms)
   * silent gap at cut boundaries, which is way better than hearing the
   * cut content. */
  private startSkipLoop(): void {
    if (this.skipLoopId !== null) return;
    const tick = () => {
      if (!this.isPlaying()) {
        this.skipLoopId = null;
        return;
      }
      const v = this.videoEl().nativeElement;
      const ms = v.currentTime * 1000;
      const skipTo = this.findSkipTargetMs(ms);
      if (skipTo !== null) {
        // Sample-precise mute via the Web Audio GainNode (silences even
        // the OS-level audio buffer that pause()/muted can't reach).
        // Pause + seek + resume runs in parallel to flush the video's
        // decode pipeline. Restore gain on `seeked`.
        if (this.audioGain && this.audioCtx) {
          this.audioGain.gain.setValueAtTime(0, this.audioCtx.currentTime);
        }
        v.pause();
        // F4: pause the enhanced track too so it doesn't bleed cut audio
        // during the seek gap (it isn't routed through the GainNode).
        this.pauseEnhanced();
        v.currentTime = skipTo / 1000;
        this.currentTimeMs.set(skipTo);
        this.updatePlayingWord(skipTo);

        const resume = () => {
          v.removeEventListener('seeked', resume);
          v.play().catch(() => { /* gesture already consumed */ });
          // F4: realign + resume the enhanced track past the cut.
          this.syncEnhancedToVideo({ hardSeek: true });
          // Let the new decode pipeline settle one frame, then ramp
          // gain back up. Restoring gain *before* play resumes makes
          // any residual buffered samples audible.
          requestAnimationFrame(() => {
            if (this.audioGain && this.audioCtx) {
              const t = this.audioCtx.currentTime;
              this.audioGain.gain.setValueAtTime(0, t);
              // 50ms ramp avoids click; long enough that the post-seek
              // decoder is producing clean samples by the time we hit target.
              // Target is the A/B-aware level so a skip-resume never un-mutes
              // the original while the user is listening to Enhanced.
              this.audioGain.gain.linearRampToValueAtTime(this.originalAudioGain(), t + 0.05);
            }
          });
        };
        v.addEventListener('seeked', resume);
        // Don't schedule another rAF — onPlay will restart the loop
        // once the seek completes and play resumes.
        return;
      }
      this.skipLoopId = requestAnimationFrame(tick);
    };
    this.skipLoopId = requestAnimationFrame(tick);
  }

  private stopSkipLoop(): void {
    if (this.skipLoopId !== null) {
      cancelAnimationFrame(this.skipLoopId);
      this.skipLoopId = null;
    }
  }

  /** Return the ms position to seek to if the given timeMs lands inside a
   * cut range (or within CUT_LEAD_TIME_MS of one starting), null otherwise.
   * The lead time prevents the cut's opening audio from leaking while the
   * browser is mid-seek; CUT_SKIP_EPSILON_MS prevents immediate re-trigger
   * on the next frame. */
  private findSkipTargetMs(timeMs: number): number | null {
    const wordIdx = this.wordIndex();
    for (const c of this.cuts()) {
      const startEntry = wordIdx[c.startIdx];
      const endEntry = wordIdx[c.endIdx];
      if (!startEntry || !endEntry) continue;
      if (startEntry.startMs - CUT_LEAD_TIME_MS <= timeMs && timeMs < endEntry.endMs) {
        return endEntry.endMs + CUT_SKIP_EPSILON_MS;
      }
    }
    return null;
  }

  onSeekTo(event: Event): void {
    const v = this.videoEl().nativeElement;
    const target = event.target as HTMLInputElement;
    v.currentTime = Number(target.value) / 1000;
    this.syncEnhancedToVideo({ hardSeek: true });
  }

  onVolumeChange(event: Event): void {
    const target = event.target as HTMLInputElement;
    const value = Number(target.value);
    this.volume.set(value);
    if (value > 0 && this.muted()) this.muted.set(false);
    this.applyAudioMuteVolume();
  }

  toggleMute(): void {
    this.muted.update((m) => !m);
    this.applyAudioMuteVolume();
  }

  /** Route audio for the current A/B selection + mute/volume.
   *
   * The ORIGINAL track is the <video>'s audio, which — once playback starts —
   * is routed through the Web Audio graph. On WebKit/macOS the element's own
   * `muted`/`volume` do NOT reach audio already inside the graph (the same
   * quirk the cut-skip code documents), so to silence the original in
   * Enhanced mode we zero the GainNode, NOT `video.muted`. Relying on
   * `video.muted` here let the original keep playing under the enhanced
   * track → two near-identical voices overlapping → flangy garble.
   *
   * The ENHANCED track is a plain <audio> element NOT in the graph, so its
   * own `muted`/`volume` work normally. */
  private applyAudioMuteVolume(): void {
    const v = this.videoEl().nativeElement;
    const a = this.enhancedAudioEl()?.nativeElement;
    const useEnhanced = this.audioMode() === 'enhanced' && this.enhancedAvailable();

    if (this.audioGain && this.audioCtx) {
      // Original audio lives in the graph — silence/restore it there. The
      // GainNode is the single source of truth for the original's level.
      this.audioGain.gain.setValueAtTime(this.originalAudioGain(), this.audioCtx.currentTime);
      v.muted = false; // keep the element open so the graph keeps getting signal
    } else {
      // No graph yet (AudioContext unavailable / playback not started) —
      // here the element's own flag DOES take effect.
      v.muted = useEnhanced ? true : this.muted();
    }
    v.volume = this.volume();
    if (a) {
      a.muted = useEnhanced ? this.muted() : true;
      a.volume = this.volume();
    }
  }

  /** Target gain for the ORIGINAL (video) audio path through the graph:
   * 0 when A/B is on Enhanced (original must be silent under the enhanced
   * track) or when muted; 1 otherwise. Cut-skip drives the gain to 0
   * transiently and restores to THIS, so a skip never un-mutes the original
   * while the user is listening to Enhanced. */
  private originalAudioGain(): number {
    if (this.audioMode() === 'enhanced' && this.enhancedAvailable()) return 0;
    if (this.muted()) return 0;
    return 1;
  }

  // ---------- word interactions (Phase 2) ----------

  /**
   * mousedown on a word. We build our own click/drag detector instead of
   * leaning on the browser's native click event because the native event
   * has subtle interactions with text selection that fight us (F2 trip-up
   * #2). The (click) binding on .word is intentionally removed in favor
   * of this — onWordClick no longer exists.
   *
   * Flow:
   *   - shift+click extends the current selection (or seeds a new one).
   *   - plain mousedown seeds a single-word selection at the clicked word
   *     and starts a drag gesture. document-level mousemove updates the
   *     focus end of the selection; mouseup either finalizes the drag or,
   *     if we never moved past DRAG_THRESHOLD_PX, fires as a click → seek.
   */
  onWordMouseDown(entry: WordIndexEntry, ev: MouseEvent): void {
    if (ev.button !== 0) return;
    ev.preventDefault();  // suppress native text-selection — we render our own
    this.keyboardSelection.set(false);

    if (ev.shiftKey) {
      const cur = this.selection();
      if (cur) {
        this.selection.set({ anchorIdx: cur.anchorIdx, focusIdx: entry.index });
      } else {
        this.selection.set({ anchorIdx: entry.index, focusIdx: entry.index });
      }
      return;
    }

    // Seed the gesture and a single-word selection. If the user releases
    // without moving, this becomes a click → seek (and the selection
    // stays as that one word).
    this.drag = {
      startIdx: entry.index,
      startX: ev.clientX,
      startY: ev.clientY,
      pastThreshold: false,
    };
    this.selection.set({ anchorIdx: entry.index, focusIdx: entry.index });

    document.addEventListener('mousemove', this.onDragMove);
    document.addEventListener('mouseup', this.onDragEnd, { once: true });
  }

  private onDragMove = (ev: MouseEvent): void => {
    if (!this.drag) return;
    const dx = ev.clientX - this.drag.startX;
    const dy = ev.clientY - this.drag.startY;
    if (!this.drag.pastThreshold && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
    this.drag.pastThreshold = true;

    // Find the word under the cursor. `elementFromPoint` works across
    // speaker blocks / paragraph wrapping without us having to do hit-
    // testing manually.
    const el = document.elementFromPoint(ev.clientX, ev.clientY);
    const wordEl = el instanceof HTMLElement ? el.closest('[data-word-id]') : null;
    if (!(wordEl instanceof HTMLElement)) return;
    const idxStr = wordEl.dataset['wordId'];
    if (idxStr === undefined) return;
    const idx = Number(idxStr);
    const cur = this.selection();
    if (cur && cur.focusIdx === idx) return;
    this.selection.set({
      anchorIdx: cur?.anchorIdx ?? this.drag.startIdx,
      focusIdx: idx,
    });
  };

  private onDragEnd = (): void => {
    document.removeEventListener('mousemove', this.onDragMove);
    const d = this.drag;
    this.drag = null;
    if (!d) return;
    if (!d.pastThreshold) {
      // It was a click → seek to that word. Selection stays as
      // single-word so subsequent shift+click extends from here.
      this.seekToWordIndex(d.startIdx);
    }
    // Else: drag finalized. Selection is whatever the last move set.
  };

  /** Click-seek helper, also used by the keyboard "jump to selected word"
   * future hook. */
  private seekToWordIndex(idx: number): void {
    const entry = this.wordIndex()[idx];
    if (!entry) return;
    const v = this.videoEl().nativeElement;
    v.currentTime = entry.startMs / 1000;
    this.currentTimeMs.set(entry.startMs);
    this.updatePlayingWord(entry.startMs);
    this.syncEnhancedToVideo({ hardSeek: true });
  }

  isInSelection(index: number): boolean {
    const range = this.selectionRange();
    if (!range) return false;
    // A single-word "selection" (anchor === focus) is hidden for MOUSE
    // clicks — clicking a word seeks the video, and highlighting it would
    // look like a non-functional click target. Keyboard navigation is the
    // opposite: the caret position must be visible or arrow keys feel dead
    // (and the user can't see what Delete would cut).
    if (range[0] === range[1] && !this.keyboardSelection()) return false;
    return index >= range[0] && index <= range[1];
  }

  isCut(index: number): boolean {
    return this.cutIndexSet().has(index);
  }

  trackByWordIndex(index: number): number { return index; }

  // ---------- cut / restore (Phase 2c-d) ----------

  /**
   * Toggle the cut state of the current selection.
   *
   * Logic (per the F2 prompt 2d):
   *   - If every word in the selection is already cut → remove any cuts
   *     that overlap the selection (restore).
   *   - If only some words are cut → merge: drop overlapping cuts, add a
   *     single new cut spanning the union of the selection and what was
   *     dropped (extend coverage).
   *   - If no words are cut → add a new cut for the selection.
   *
   * This makes the Delete key feel like "toggle cut state of selection."
   * Comment exists because the function name doesn't make this obvious.
   */
  private toggleCutOnSelection(): void {
    const range = this.selectionRange();
    if (!range) return;
    const [lo, hi] = range;

    const currentCuts = this.cuts();
    const overlapping = currentCuts.filter((c) => this.rangesOverlap(lo, hi, c.startIdx, c.endIdx));

    const cutSet = this.cutIndexSet();
    let allCut = true;
    for (let i = lo; i <= hi; i++) {
      if (!cutSet.has(i)) { allCut = false; break; }
    }

    let op: EditOperation;
    if (allCut && overlapping.length > 0) {
      // Restore: drop every cut that touches the selection. F2 2d.
      op = {
        kind: 'batch',
        ops: overlapping.map((c) => ({ kind: 'removeCut' as const, cut: c })),
      };
    } else {
      // New cut OR extend: merge overlapping cuts with selection.
      const merged: CutRange = {
        id: this.uuid(),
        startIdx: Math.min(lo, ...overlapping.map((c) => c.startIdx)),
        endIdx: Math.max(hi, ...overlapping.map((c) => c.endIdx)),
        reason: 'manual',
        createdAt: new Date().toISOString(),
      };
      const removeOps: EditOperation[] = overlapping.map(
        (c) => ({ kind: 'removeCut', cut: c })
      );
      op = { kind: 'batch', ops: [...removeOps, { kind: 'addCut', cut: merged }] };
    }

    this.commit(op);
    // Per F2 prompt 2c: clear selection after a cut so the user sees
    // what they just removed rather than re-pressing Delete by accident.
    this.selection.set(null);
  }

  private rangesOverlap(aLo: number, aHi: number, bLo: number, bHi: number): boolean {
    // Touching ranges count as overlap so two adjacent cuts merge into one.
    // For word indices that means [1..3] and [4..6] should merge: aHi+1 >= bLo.
    return aHi + 1 >= bLo && bHi + 1 >= aLo;
  }

  // ---------- edit-operation engine (Phase 3) ----------

  /** Apply an op AND push it on the undo stack. Clears the redo stack —
   * a fresh edit makes any prior redo history invalid (the
   * "branching-undo" UX problem). Schedules an auto-save. */
  private commit(op: EditOperation): void {
    this.applyOp(op);
    this.undoStack.push(op);
    if (this.undoStack.length > UNDO_STACK_CAP) this.undoStack.shift();
    this.redoStack = [];
    this.canUndo.set(true);
    this.canRedo.set(false);
    this.scheduleSave();
    this.maybeRegenCaptionsForCuts();
  }

  /** Replay an op on the current state. Doesn't touch the undo stack. */
  private applyOp(op: EditOperation): void {
    switch (op.kind) {
      case 'addCut':
        this.cuts.update((cs) => [...cs, op.cut]);
        return;
      case 'removeCut':
        this.cuts.update((cs) => cs.filter((c) => c.id !== op.cut.id));
        return;
      case 'replaceText':
        this.textOverrides.update((o) => ({ ...o, [op.wordIdx]: op.after }));
        return;
      case 'updateFillerAcceptance':
        this.fillers.update((fs) =>
          fs.map((f) => (f.id === op.fillerId ? { ...f, accepted: op.after } : f)),
        );
        this.scheduleFillerSave();
        return;
      case 'batch':
        for (const sub of op.ops) this.applyOp(sub);
        return;
    }
  }

  /** Inverse of applyOp. For batches, reverse children in reverse order
   * so the dependency direction matches. */
  private reverseOp(op: EditOperation): void {
    switch (op.kind) {
      case 'addCut':
        this.applyOp({ kind: 'removeCut', cut: op.cut });
        return;
      case 'removeCut':
        this.applyOp({ kind: 'addCut', cut: op.cut });
        return;
      case 'replaceText':
        if (op.before === null) {
          // No override existed before this op fired — DELETE the entry
          // rather than set it back to the original transcript text.
          // Persistence tests assert an empty map after undo.
          this.textOverrides.update((o) => {
            const next = { ...o };
            delete next[op.wordIdx];
            return next;
          });
        } else {
          this.textOverrides.update((o) => ({ ...o, [op.wordIdx]: op.before! }));
        }
        return;
      case 'updateFillerAcceptance':
        this.fillers.update((fs) =>
          fs.map((f) => (f.id === op.fillerId ? { ...f, accepted: op.before } : f)),
        );
        this.scheduleFillerSave();
        return;
      case 'batch':
        for (let i = op.ops.length - 1; i >= 0; i--) this.reverseOp(op.ops[i]);
        return;
    }
  }

  undo(): void {
    const op = this.undoStack.pop();
    if (!op) return;
    this.reverseOp(op);
    this.redoStack.push(op);
    this.canUndo.set(this.undoStack.length > 0);
    this.canRedo.set(true);
    this.scheduleSave();
    this.maybeRegenCaptionsForCuts();
  }

  redo(): void {
    const op = this.redoStack.pop();
    if (!op) return;
    this.applyOp(op);
    this.undoStack.push(op);
    this.canUndo.set(true);
    this.canRedo.set(this.redoStack.length > 0);
    this.scheduleSave();
    this.maybeRegenCaptionsForCuts();
  }

  /** Latest-only debounce: each new edit cancels the pending save and
   * resets the 500ms timer. We never have two in-flight PUTs at once
   * (F2 trip-up #8). On component destroy, any pending save is flushed
   * synchronously so the user's last edits survive a quick view-swap. */
  private scheduleSave(): void {
    if (this.saveTimerId !== null) clearTimeout(this.saveTimerId);
    this.saveTimerId = setTimeout(() => {
      this.saveTimerId = null;
      this.doSave();
    }, AUTOSAVE_DEBOUNCE_MS);
  }

  private async doSave(): Promise<void> {
    const projectId = this.projectId();
    if (!projectId) return;
    const payload: EditsPayload = {
      version: 1,
      cuts: this.cuts(),
      // Stringify numeric keys so the JSON has stable string keys (JSON
      // can't represent integer keys natively).
      textOverrides: Object.fromEntries(
        Object.entries(this.textOverrides()).map(([k, v]) => [String(k), v]),
      ),
    };
    try {
      await this.projects.updateEdits(projectId, payload);
    } catch (e) {
      // Saves are best-effort during the session. If a save fails the
      // user will lose those edits on reload; logging here lets us see
      // it in the devtools console during testing. v1.x may add a UI
      // toast for repeated failures.
      console.warn('autosave failed:', e instanceof Error ? e.message : e);
    }
  }

  /** Per-word effective text — folds Phase 5 overrides over the
   * original transcript text. */
  displayText(idx: number): string {
    const override = this.textOverrides()[idx];
    return override !== undefined ? override : this.transcript().words[idx].text;
  }

  isFiller(idx: number): boolean {
    return this.fillerWordSet().has(idx);
  }

  // ---------- F3: filler modal + bulk removal ----------

  openFillerModal(): void {
    this.fillerModalOpen.set(true);
  }

  closeFillerModal(): void {
    this.fillerModalOpen.set(false);
  }

  // ---------- F6: export modal ----------

  openExportModal(): void {
    this.exportModalOpen.set(true);
  }

  closeExportModal(): void {
    this.exportModalOpen.set(false);
  }

  /** P10: "Change" on the export modal's caption summary → close the modal
   * and reveal the Captions tab so the user can flip burn-in vs SRT. */
  onEditCaptionsFromExport(): void {
    this.exportModalOpen.set(false);
    this.setRightTab('captions');
  }

  /**
   * Apply the user's modal decisions in one undoable batch (F3 Phase 3d-e).
   *
   * `acceptedIds` are the filler ids the user kept checked → become cuts.
   * `rejectedIds` are the ones the user unchecked → stay marked but
   *  won't appear in future modal opens (accepted=false).
   *
   * Both transitions are encoded as `updateFillerAcceptance` ops, plus
   * one `addCut` per accepted filler. The whole thing is one entry on
   * the undo stack so a single Cmd+Z reverses the cuts AND flips every
   * filler's accepted flag back to null — the "count comes back, button
   * reappears" behaviour in the F3 prompt's Phase 3e.
   */
  removeAcceptedFillers(acceptedIds: Set<string>, rejectedIds: Set<string>): void {
    const allFillers = this.fillers();
    const ops: EditOperation[] = [];

    for (const f of allFillers) {
      if (f.accepted !== null) continue; // only act on pending ones
      if (acceptedIds.has(f.id)) {
        // 1. Mark the filler as accepted.
        ops.push({
          kind: 'updateFillerAcceptance',
          fillerId: f.id,
          before: null,
          after: true,
        });
        // 2. Add a cut for it (reason='filler' so F3-aware code can
        //    distinguish from manual cuts later).
        const cut: CutRange = {
          id: this.uuid(),
          startIdx: f.word_ids[0],
          endIdx: f.word_ids[f.word_ids.length - 1],
          reason: 'filler',
          createdAt: new Date().toISOString(),
        };
        ops.push({ kind: 'addCut', cut });
      } else if (rejectedIds.has(f.id)) {
        ops.push({
          kind: 'updateFillerAcceptance',
          fillerId: f.id,
          before: null,
          after: false,
        });
      }
    }

    if (ops.length === 0) {
      this.closeFillerModal();
      return;
    }
    this.commit({ kind: 'batch', ops });
    this.closeFillerModal();
  }

  // ---------- F3: filler persistence ----------

  /** Latest-only debounce for fillers.json — same shape as edits
   * autosave. Filler updates are infrequent (one bulk action per modal
   * open) but undo/redo can hit this rapidly. */
  private fillerSaveTimerId: ReturnType<typeof setTimeout> | null = null;

  private scheduleFillerSave(): void {
    if (this.fillerSaveTimerId !== null) clearTimeout(this.fillerSaveTimerId);
    this.fillerSaveTimerId = setTimeout(() => {
      this.fillerSaveTimerId = null;
      this.doFillerSave();
    }, AUTOSAVE_DEBOUNCE_MS);
  }

  private async doFillerSave(): Promise<void> {
    const projectId = this.projectId();
    if (!projectId) return;
    const meta = this.fillersMeta();
    const payload: FillersPayload = {
      version: meta.version,
      detected_at: meta.detected_at,
      filler_list_used: meta.filler_list_used,
      matches: this.fillers(),
    };
    try {
      await this.projects.updateFillers(projectId, payload);
    } catch (e) {
      console.warn('filler save failed:', e instanceof Error ? e.message : e);
    }
  }

  // ---------- F4: Studio Sound (noise reduction) ----------

  /**
   * Toggle handler for the "Reduce noise" button (F4.1).
   *   - On, first time (no enhanced.wav yet) → kick off the enhance job.
   *   - On, enhanced already cached → just enable + A/B to Enhanced (no
   *     re-run; the job is the expensive part, the toggle is free).
   *   - Off → disable; export uses the original audio (F4.7). We keep the
   *     cached enhanced.wav so re-enabling is instant.
   */
  toggleStudioSound(): void {
    if (this.enhancing()) return; // a job is mid-flight; ignore extra clicks
    if (this.studioSoundEnabled()) {
      this.studioSoundEnabled.set(false);
      this.setAudioMode('original');
      this.persistStudioSound(false);
      return;
    }
    if (this.enhancedAvailable()) {
      this.studioSoundEnabled.set(true);
      this.setAudioMode('enhanced');
      this.persistStudioSound(true);
    } else {
      this.startEnhance();
    }
  }

  private async persistStudioSound(enabled: boolean): Promise<void> {
    const projectId = this.projectId();
    if (!projectId) return;
    try {
      await this.projects.updateAudio(projectId, enabled);
    } catch (e) {
      // Best-effort, like the edits/filler autosaves. The in-memory toggle
      // already reflects the user's intent; a failed PUT just means it
      // won't survive a reload.
      console.warn('studio-sound toggle save failed:', e instanceof Error ? e.message : e);
    }
  }

  /** Start a background enhance job (F4.3) and poll it to completion. The
   * editor stays interactive throughout — only the toggle area shows
   * progress. */
  private async startEnhance(): Promise<void> {
    const projectId = this.projectId();
    if (!projectId) return;
    this.enhanceError.set(null);
    this.enhancing.set(true);
    this.enhanceProgress.set(0);
    this.enhanceEtaSeconds.set(null);
    this.enhanceStartedAt = Date.now();
    try {
      const job = await this.projects.startAudioEnhance(projectId);
      this.enhanceJobId = job.job_id;
      this.pollEnhance();
    } catch (e) {
      this.enhancing.set(false);
      this.enhanceError.set(e instanceof Error ? e.message : String(e));
    }
  }

  private async pollEnhance(): Promise<void> {
    const jobId = this.enhanceJobId;
    if (!jobId) return;
    try {
      const job = await this.projects.getJob(jobId);
      if (job.progress > this.enhanceProgress()) this.enhanceProgress.set(job.progress);
      this.updateEnhanceEta(job.progress);

      if (job.status === 'completed') {
        this.enhancing.set(false);
        this.enhanceProgress.set(1);
        this.enhancedAvailable.set(true);
        this.studioSoundEnabled.set(true);
        this.enhanceJobId = null;
        // Default the A/B to Enhanced so the user immediately hears the
        // result they just asked for (F4.5).
        this.setAudioMode('enhanced');
        return;
      }
      if (job.status === 'failed' || job.status === 'cancelled') {
        this.enhancing.set(false);
        this.enhanceJobId = null;
        if (job.status === 'failed') {
          this.enhanceError.set(job.error || job.message || 'Audio enhancement failed.');
        }
        return;
      }
    } catch (e) {
      // Transient — keep polling (mirrors the transcription poller).
      console.warn('enhance poll error:', e instanceof Error ? e.message : e);
    }
    this.enhancePollTimer = setTimeout(() => this.pollEnhance(), ENHANCE_POLL_INTERVAL_MS);
  }

  private updateEnhanceEta(progress: number): void {
    if (progress < 0.05) {
      this.enhanceEtaSeconds.set(null);
      return;
    }
    const elapsedMs = Date.now() - this.enhanceStartedAt;
    this.enhanceEtaSeconds.set(Math.max(0, (elapsedMs / progress - elapsedMs) / 1000));
  }

  /** ETA label for the inline progress, or '' when we can't estimate yet. */
  formatEnhanceEta(): string {
    const s = this.enhanceEtaSeconds();
    if (s === null || !Number.isFinite(s)) return '';
    if (s < 5) return 'almost done';
    if (s < 60) return `${Math.round(s)} sec left`;
    const minutes = Math.round(s / 60);
    return minutes === 1 ? 'about 1 min left' : `about ${minutes} min left`;
  }

  cancelEnhance(): void {
    const jobId = this.enhanceJobId;
    if (!jobId) return;
    this.projects.cancelJob(jobId).catch(() => { /* best-effort */ });
  }

  /** A/B selector (F4.5). Switches which track is audible and reroutes the
   * enhanced element to match. */
  setAudioMode(mode: 'original' | 'enhanced'): void {
    if (mode === 'enhanced' && !this.enhancedAvailable()) return;
    this.audioMode.set(mode);
    this.applyAudioMuteVolume();
    this.syncEnhancedToVideo({ hardSeek: true });
  }

  /**
   * Keep the hidden enhanced <audio> locked to the video clock + play
   * state. No-op unless we're actively A/B-ing the enhanced track. Sync is
   * best-effort: a separate media element can drift from <video> by a few
   * tens of ms on WebKit, which is inaudible for an A/B noise comparison
   * (we're judging the noise floor, not lip-sync). `hardSeek` forces an
   * immediate currentTime match after a seek; otherwise we only correct
   * drift past a threshold so we're not constantly nudging currentTime.
   */
  private syncEnhancedToVideo(opts: { hardSeek?: boolean } = {}): void {
    if (this.audioMode() !== 'enhanced' || !this.enhancedAvailable()) return;
    const a = this.enhancedAudioEl()?.nativeElement;
    if (!a) return;
    const v = this.videoEl().nativeElement;
    if (opts.hardSeek || Math.abs(a.currentTime - v.currentTime) > ENHANCED_SYNC_TOLERANCE_S) {
      a.currentTime = v.currentTime;
    }
    a.muted = this.muted();
    a.volume = this.volume();
    if (this.isPlaying() && !v.paused) {
      if (a.paused) a.play().catch(() => { /* gesture already consumed */ });
    } else if (!a.paused) {
      a.pause();
    }
  }

  /** Pause the enhanced track (used on video pause/ended + cut-skip gaps). */
  private pauseEnhanced(): void {
    const a = this.enhancedAudioEl()?.nativeElement;
    if (a && !a.paused) a.pause();
  }

  // ---------- F5: captions ----------

  setRightTab(tab: 'audio' | 'captions'): void {
    this.rightTab.set(tab);
  }

  private async loadCaptions(): Promise<void> {
    const pid = this.projectId();
    if (!pid) return;
    try {
      this.applyCaptionsResponse(await this.projects.getCaptions(pid));
    } catch (e) {
      console.warn('caption load failed:', e instanceof Error ? e.message : e);
    }
  }

  private applyCaptionsResponse(res: CaptionsPayload): void {
    this.captionSegments.set(Array.isArray(res.segments) ? res.segments : []);
    if (res.style) this.captionStyle.set(res.style);
    if (typeof res.burn_in === 'boolean') this.captionBurnIn.set(res.burn_in);
  }

  private cutSignature(): string {
    return this.cuts().map((c) => `${c.startIdx}-${c.endIdx}`).sort().join(',');
  }

  /** Regenerate captions only when the cut set changed (grouping shifts).
   * Text-only edits don't need it — captionRows folds overrides client-side
   * (F5.5), so a Replace-All updates captions with no round-trip. */
  private maybeRegenCaptionsForCuts(): void {
    const sig = this.cutSignature();
    if (sig === this.lastCutSig) return;
    this.lastCutSig = sig;
    this.scheduleCaptionRegen();
  }

  private scheduleCaptionRegen(): void {
    if (this.captionRegenTimer !== null) clearTimeout(this.captionRegenTimer);
    this.captionRegenTimer = setTimeout(async () => {
      this.captionRegenTimer = null;
      // Flush a pending caption edit first — regenerate reads captions.json
      // (not our in-memory copy), so an unsaved edit would be lost otherwise.
      await this.flushCaptionSave();
      await this.doCaptionRegen();
    }, 600);
  }

  private async doCaptionRegen(): Promise<void> {
    const pid = this.projectId();
    if (!pid) return;
    try {
      this.applyCaptionsResponse(await this.projects.regenerateCaptions(pid));
    } catch (e) {
      console.warn('caption regen failed:', e instanceof Error ? e.message : e);
    }
  }

  async onCaptionStyleChange(style: CaptionStyleId): Promise<void> {
    const pid = this.projectId();
    if (!pid) return;
    this.captionStyle.set(style);   // optimistic: overlay + cards swap instantly
    await this.flushCaptionSave();  // preserve any pending edit across the regen
    try {
      this.applyCaptionsResponse(await this.projects.updateCaptionStyle(pid, style));
    } catch (e) {
      console.warn('caption style change failed:', e instanceof Error ? e.message : e);
    }
  }

  onCaptionBurnInChange(burnIn: boolean): void {
    this.captionBurnIn.set(burnIn);
    const pid = this.projectId();
    if (!pid) return;
    this.projects.updateCaptionBurnIn(pid, burnIn).catch((e) =>
      console.warn('burn-in toggle failed:', e instanceof Error ? e.message : e),
    );
  }

  onCaptionSeek(startMs: number): void {
    const v = this.videoEl().nativeElement;
    v.currentTime = startMs / 1000;
    this.currentTimeMs.set(startMs);
    this.updatePlayingWord(startMs);
    this.syncEnhancedToVideo({ hardSeek: true });
  }

  onCaptionEdit(payload: { id: string; text: string }): void {
    this.captionSegments.update((segs) =>
      segs.map((s) => (s.id === payload.id ? { ...s, edited_text: payload.text } : s)),
    );
    this.scheduleCaptionSave();
  }

  onCaptionResetEdit(id: string): void {
    this.captionSegments.update((segs) =>
      segs.map((s) => (s.id === id ? { ...s, edited_text: null } : s)),
    );
    this.scheduleCaptionSave();
  }

  /** Latest-only debounce for captions.json edits (mirrors the edits autosave). */
  private scheduleCaptionSave(): void {
    if (this.captionSaveTimer !== null) clearTimeout(this.captionSaveTimer);
    this.captionSaveTimer = setTimeout(() => {
      this.captionSaveTimer = null;
      void this.doCaptionSave();
    }, AUTOSAVE_DEBOUNCE_MS);
  }

  private async flushCaptionSave(): Promise<void> {
    if (this.captionSaveTimer === null) return;
    clearTimeout(this.captionSaveTimer);
    this.captionSaveTimer = null;
    await this.doCaptionSave();
  }

  private async doCaptionSave(): Promise<void> {
    const pid = this.projectId();
    if (!pid) return;
    const payload: CaptionsPayload = {
      version: 1,
      style: this.captionStyle(),
      burn_in: this.captionBurnIn(),
      segments: this.captionSegments(),
    };
    try {
      await this.projects.updateCaptions(pid, payload);
    } catch (e) {
      console.warn('caption save failed:', e instanceof Error ? e.message : e);
    }
  }

  // ---------- Phase 5: search + replace ----------

  openSearch(withReplace: boolean): void {
    this.searchOpen.set(true);
    this.searchShowReplace.set(withReplace);
    // Defer focus until after the input has rendered. Two rAFs because
    // the bar appears via @if so it's not in the DOM yet on the same
    // tick.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const input = this.host.nativeElement.querySelector(
        '.search-bar .find-input',
      ) as HTMLInputElement | null;
      if (input) { input.focus(); input.select(); }
    }));
  }

  closeSearch(): void {
    this.searchOpen.set(false);
    this.searchShowReplace.set(false);
    this.searchQuery.set('');
    this.replaceQuery.set('');
    this.activeMatchIdx.set(0);
  }

  onSearchQueryInput(value: string): void {
    this.searchQuery.set(value);
    this.activeMatchIdx.set(0);
  }

  onReplaceQueryInput(value: string): void {
    this.replaceQuery.set(value);
  }

  nextMatch(): void {
    const matches = this.searchMatches();
    if (matches.length === 0) return;
    this.activeMatchIdx.update((i) => (i + 1) % matches.length);
    this.scrollToActiveMatch();
  }

  prevMatch(): void {
    const matches = this.searchMatches();
    if (matches.length === 0) return;
    this.activeMatchIdx.update((i) => (i - 1 + matches.length) % matches.length);
    this.scrollToActiveMatch();
  }

  onFindKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter') {
      event.preventDefault();
      if (event.shiftKey) this.prevMatch();
      else this.nextMatch();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      this.closeSearch();
    }
  }

  private scrollToActiveMatch(): void {
    const idx = this.activeMatchWordIdx();
    if (idx < 0) return;
    const scroller = this.transcriptScroller().nativeElement;
    const el = scroller.querySelector(`[data-word-id="${idx}"]`) as HTMLElement | null;
    if (!el) return;
    this.suppressOurNextScroll = true;
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  /**
   * Replace the currently-active match's text and advance to the next.
   * Per F2 Phase 5c, this changes only the transcript word — the audio
   * is unchanged. A `(?)` icon in the UI tells the user that.
   */
  replaceCurrent(): void {
    const idx = this.activeMatchWordIdx();
    if (idx < 0) return;
    const currentText = this.displayText(idx);
    const after = this.applyReplaceToText(currentText, this.searchQuery(), this.replaceQuery());
    if (after === currentText) return;
    // `before === null` means "there was no override at this word" — on
    // undo we DELETE the entry rather than write back the original text.
    const before = this.textOverrides()[idx] !== undefined ? currentText : null;
    this.commit({ kind: 'replaceText', wordIdx: idx, before, after });
    // After replace, the word may no longer match — re-anchor on the
    // (possibly shifted) next match.
    if (this.searchMatches().length === 0) return;
    this.activeMatchIdx.update((i) => Math.min(i, this.searchMatches().length - 1));
    this.scrollToActiveMatch();
  }

  /** Replace every current match in a single undo-step (F2 5b). */
  replaceAll(): void {
    const matches = this.searchMatches();
    if (matches.length === 0) return;
    const query = this.searchQuery();
    const replacement = this.replaceQuery();
    const ops: EditOperation[] = [];
    const overrides = this.textOverrides();
    for (const idx of matches) {
      const currentText = this.displayText(idx);
      const after = this.applyReplaceToText(currentText, query, replacement);
      if (after === currentText) continue;
      // null = "no override existed before"; reverse deletes the entry.
      const before = overrides[idx] !== undefined ? currentText : null;
      ops.push({ kind: 'replaceText', wordIdx: idx, before, after });
    }
    if (ops.length === 0) return;
    this.commit({ kind: 'batch', ops });
  }

  /** Case-insensitive substring replace, escaping regex metachars in
   * the find query so users can safely search for things like "()". */
  private applyReplaceToText(text: string, find: string, replacement: string): string {
    if (!find) return text;
    const escaped = find.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return text.replace(new RegExp(escaped, 'gi'), replacement);
  }

  isSearchMatch(idx: number): boolean {
    return this.searchMatchSet().has(idx);
  }

  isActiveSearchMatch(idx: number): boolean {
    return this.activeMatchWordIdx() === idx;
  }

  private uuid(): string {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
    // Fallback for environments without crypto.randomUUID (older webviews).
    return Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  // ---------- word-finding ----------

  /**
   * Binary search for the word whose [startMs, endMs) contains the playhead.
   * Falls back to "the last word that started before the playhead" between
   * word boundaries (when the playhead is in a gap). Linear scan would also
   * be fine at 321 words; the binary search costs nothing extra and keeps
   * us honest when the transcript hits ~30k words on a 2hr clip.
   */
  private updatePlayingWord(timeMs: number): void {
    const idx = this.wordIndex();
    if (idx.length === 0) {
      this.playingWordIndex.set(-1);
      return;
    }

    // Binary search by `startMs`.
    let lo = 0, hi = idx.length - 1, found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >>> 1;
      const w = idx[mid];
      if (w.startMs <= timeMs && timeMs < w.endMs) {
        found = mid;
        break;
      }
      if (w.startMs > timeMs) hi = mid - 1;
      else lo = mid + 1;
    }
    if (found < 0) {
      // Between words — pick the most-recent word that started.
      // hi is now one past the last word with startMs <= timeMs.
      found = Math.max(0, hi);
      // Only treat that as "playing" if we haven't passed its endMs by more
      // than a small grace period — otherwise no word is active.
      if (timeMs - idx[found].endMs > 250) {
        if (this.playingWordIndex() !== -1) this.playingWordIndex.set(-1);
        return;
      }
    }

    if (this.playingWordIndex() === found) return;
    this.playingWordIndex.set(found);
    this.scrollPlayingWordIntoView(found);
  }

  // ---------- auto-scroll ----------

  private scrollPlayingWordIntoView(wordIndex: number): void {
    if (performance.now() < this.userScrollUntil) return;  // user is in control

    const scroller = this.transcriptScroller().nativeElement;
    const wordEl = scroller.querySelector(`[data-word-id="${wordIndex}"]`) as HTMLElement | null;
    if (!wordEl) return;

    const scRect = scroller.getBoundingClientRect();
    const wRect = wordEl.getBoundingClientRect();

    // Only scroll if the word is actually outside the visible area. A small
    // edge buffer (40px) keeps the playing word from glueing to the very
    // top/bottom edge of the viewport.
    const buffer = 40;
    if (wRect.top >= scRect.top + buffer && wRect.bottom <= scRect.bottom - buffer) return;

    this.suppressOurNextScroll = true;
    wordEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  /** Keep the keyboard-selected word visible. Unlike the playback version
   * this has no user-scroll grace period — the user IS driving with the
   * keyboard here, so the view should always follow. */
  private scrollWordIntoView(wordIndex: number): void {
    const scroller = this.transcriptScroller().nativeElement;
    const wordEl = scroller.querySelector(
      `[data-word-id="${wordIndex}"]`,
    ) as HTMLElement | null;
    if (!wordEl) return;

    const scRect = scroller.getBoundingClientRect();
    const wRect = wordEl.getBoundingClientRect();
    const buffer = 40;
    if (wRect.top >= scRect.top + buffer && wRect.bottom <= scRect.bottom - buffer) return;

    this.suppressOurNextScroll = true;
    wordEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  // ---------- helpers ----------

  private isTypingInInput(target: EventTarget | null): boolean {
    if (!(target instanceof HTMLElement)) return false;
    const tag = target.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || target.isContentEditable;
  }

  private formatClock(seconds: number): string {
    if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60).toString().padStart(2, '0');
    return `${m}:${s}`;
  }

  formatTimeMs(ms: number): string {
    return this.formatClock(ms / 1000);
  }

  /** Public alias for the template — used by header live stats. */
  formatClockSec(seconds: number): string {
    return this.formatClock(seconds);
  }

  /** Cut-duration for the header stat: a sub-second cut must not render as a
   * meaningless "0:00" — show "0.6s" / "3s" and only use M:SS past a minute. */
  formatCutDuration(seconds: number): string {
    if (seconds < 1) return `${seconds.toFixed(1)}s`;
    if (seconds < 60) return `${Math.round(seconds)}s`;
    return this.formatClock(seconds);
  }

  /** Human-readable transcript language for the meta line (audit P5) —
   * "English"/"Hindi" instead of the raw "en"/"hi" code. */
  languageLabel(): string {
    const code = this.transcript().language;
    const names: Record<string, string> = { en: 'English', hi: 'Hindi' };
    return names[code] ?? code.toUpperCase();
  }
}
