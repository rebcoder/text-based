import {
  Component,
  DestroyRef,
  ElementRef,
  OnInit,
  computed,
  inject,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { open as openFolderDialog } from '@tauri-apps/plugin-dialog';
import { openPath, revealItemInDir } from '@tauri-apps/plugin-opener';
import { ApiError, ProjectService } from '../project.service';
import { IconComponent } from '../icon/icon.component';
import {
  ChapterItem,
  ExportAspectRatio,
  ExportQuality,
  ExportResolution,
  ExportResultSummary,
} from '../sidecar.types';

/**
 * F6 Phase 3 — export modal.
 *
 * One component, five phases: configure → (overwrite?) → running → success
 * | error. Modal skeleton (backdrop, focus trap, Esc) mirrors
 * FillerReviewModalComponent; job polling mirrors the F4 Studio Sound
 * poller (recursive setTimeout, monotonic progress, wall-clock ETA).
 *
 * Escape/backdrop dismiss EXCEPT while an export is running (spec 3b) —
 * a running export is cancelled explicitly with the Cancel button, never
 * by an accidental click-away.
 */

/** Poll interval (spec 3c). Slower than F4's 1000ms — exports are minutes,
 * not seconds, and the progress bar doesn't need 1Hz fidelity. */
const EXPORT_POLL_INTERVAL_MS = 1500;

/** Rough H.264 CRF → bitrate guesses (kbps) for the live size estimate
 * (spec 3b). CRF has no fixed bitrate — these are planning numbers for
 * talking-head footage, labelled "≈" in the UI, not promises. */
const VIDEO_KBPS: Record<ExportResolution, Record<ExportQuality, number>> = {
  '720p': { web: 1200, standard: 2500, high: 5000 },
  '1080p': { web: 2200, standard: 4500, high: 9000 },
  '4k': { web: 8000, standard: 16000, high: 32000 },
};
const AUDIO_KBPS = 192;

/** 4K needs a source ≥ this tall (mirror of the sidecar's
 * MIN_SOURCE_HEIGHT_FOR_4K — the server re-checks; this only greys the
 * radio out, per build spec trip-up #7). */
const MIN_SOURCE_HEIGHT_FOR_4K = 1440;

/** Characters replaced with `_` in filenames (spec 4e): path separators,
 * shell/Finder-hostile punctuation, control chars. */
const UNSAFE_FILENAME_CHARS = /[\/\\:*?"<>|\x00-\x1f]/g;

type ExportPhase = 'configure' | 'overwrite' | 'running' | 'success' | 'error';

@Component({
  selector: 'app-export-modal',
  standalone: true,
  imports: [DecimalPipe, IconComponent],
  templateUrl: './export-modal.component.html',
  styleUrl: './export-modal.component.css',
})
export class ExportModalComponent implements OnInit {
  private readonly destroyRef = inject(DestroyRef);
  private readonly projects = inject(ProjectService);

  readonly projectId = input.required<string>();
  /** Absolute source video path — its folder is the default destination
   * (spec goal #6), its stem seeds the default filename. */
  readonly videoPath = input.required<string>();
  readonly videoName = input<string>('Untitled');
  /** Summary numbers (spec 3b) — computed by the editor, passed down. */
  readonly outputDurationSec = input.required<number>();
  readonly cutDurationSec = input.required<number>();
  readonly cutCount = input.required<number>();
  readonly studioSoundEnabled = input.required<boolean>();
  /** 'burn-in' | 'srt' | 'none' — derived by the editor from F5 state. */
  readonly captionMode = input.required<'burn-in' | 'srt' | 'none'>();
  readonly captionStyleName = input<string>('');
  /** Source video height (0 = unknown, e.g. metadata not loaded) — greys
   * out the 4K preset below the sidecar's threshold. */
  readonly sourceHeight = input<number>(0);

  readonly close = output<void>();
  /** P10: "Change" on the caption summary — the editor closes the modal
   * and switches to the Captions tab so the user can flip burn-in vs SRT. */
  readonly editCaptions = output<void>();

  readonly phase = signal<ExportPhase>('configure');
  readonly resolution = signal<ExportResolution>('1080p');
  readonly aspectRatio = signal<ExportAspectRatio>('original');
  readonly quality = signal<ExportQuality>('standard');
  readonly folder = signal<string>('');
  readonly filename = signal<string>('');
  /** Post-cancel note shown back on the configure form. */
  readonly cancelNote = signal<string>('');

  readonly progress = signal<number>(0);
  readonly statusMessage = signal<string>('');
  readonly etaSeconds = signal<number | null>(null);
  readonly errorMessage = signal<string>('');
  readonly result = signal<ExportResultSummary | null>(null);
  /** True while a start-export POST is in flight — gates the Export /
   * overwrite buttons so a double-click can't fire a second job. */
  readonly submitting = signal<boolean>(false);
  /** Non-fatal error on the success screen (Reveal/Open failed) — shown
   * inline so the button isn't silently broken. */
  readonly actionError = signal<string>('');
  /** Validation error (400) shown inline on the CONFIGURE form — a bad
   * folder/name keeps the user on the form to fix it rather than bouncing
   * them to the full error screen (UI/UX audit M6). */
  readonly configError = signal<string>('');
  /** Which file the overwrite prompt is about (the .mp4 or its .srt). */
  readonly overwriteTarget = signal<string>('');

  // ---- v1.1 A3: chapters ----
  readonly chaptersOpen = signal<boolean>(false);
  /** null = not fetched yet (section collapsed since open). */
  readonly chapters = signal<ChapterItem[] | null>(null);
  readonly chaptersYoutubeText = signal<string>('');
  readonly chaptersLoading = signal<boolean>(false);
  /** Fatal load error — legitimately replaces the list (nothing to show). */
  readonly chaptersError = signal<string>('');
  /** Non-fatal copy error — shown inline WITHOUT hiding the list, so a
   * clipboard failure can't strand the chapters UI for the session. */
  readonly chaptersCopyError = signal<string>('');
  readonly chaptersCopied = signal<boolean>(false);

  private jobId: string | null = null;
  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private startedAt = 0;
  private chapterSaveTimer: ReturnType<typeof setTimeout> | null = null;
  private copiedResetTimer: ReturnType<typeof setTimeout> | null = null;

  private readonly dialogEl = viewChild<ElementRef<HTMLElement>>('dialogEl');

  /** Sanitized filename with .mp4 guaranteed (spec 4e). Shown to the user
   * before submitting whenever it differs from what they typed. */
  readonly sanitizedFilename = computed<string>(() => {
    let name = this.filename().trim().replace(UNSAFE_FILENAME_CHARS, '_');
    if (name === '') return '';
    if (!name.toLowerCase().endsWith('.mp4')) name += '.mp4';
    // Reject an extension-only name (".mp4") — it would produce a hidden,
    // stem-less file. Treat as no valid name so Export stays disabled.
    if (name.toLowerCase() === '.mp4') return '';
    return name;
  });

  readonly sanitizationChanged = computed<boolean>(() => {
    const typed = this.filename().trim();
    return typed !== '' && typed !== this.sanitizedFilename();
  });

  readonly outputPath = computed<string>(() => {
    const folder = this.folder().trim().replace(/\/+$/, '');
    const name = this.sanitizedFilename();
    return folder && name ? `${folder}/${name}` : '';
  });

  readonly canExport = computed<boolean>(() => this.outputPath() !== '');

  // 4K is disabled below the threshold AND when the source height is unknown
  // (0) — never silently offer an upscale we can't justify (audit P9). The
  // sidecar re-checks against the real source, so this only greys the radio.
  readonly fourKDisabled = computed<boolean>(
    () => this.sourceHeight() < MIN_SOURCE_HEIGHT_FOR_4K,
  );

  readonly fourKTooltip = computed<string>(() => {
    if (!this.fourKDisabled()) return '';
    return this.sourceHeight() > 0
      ? 'Source video is below 1440p — 4K would only upscale.'
      : 'Source resolution not detected yet — 4K stays off to avoid an upscale.';
  });

  readonly estimatedSizeLabel = computed<string>(() => {
    const kbps = VIDEO_KBPS[this.resolution()][this.quality()] + AUDIO_KBPS;
    const bytes = (kbps * 1000 / 8) * this.outputDurationSec();
    if (bytes >= 1e9) return `≈ ${(bytes / 1e9).toFixed(1)} GB`;
    return `≈ ${Math.max(1, Math.round(bytes / 1e6))} MB`;
  });

  readonly audioSummary = computed<string>(() =>
    this.studioSoundEnabled() ? 'Enhanced (noise-reduced)' : 'Original',
  );

  readonly captionSummary = computed<string>(() => {
    switch (this.captionMode()) {
      case 'burn-in': {
        const style = this.captionStyleName();
        return style ? `Burned in — ${style} style` : 'Burned in';
      }
      case 'srt': return 'SRT sidecar file';
      default: return 'None';
    }
  });

  readonly isTauri = typeof window !== 'undefined'
    && (window as unknown as Record<string, unknown>)['__TAURI_INTERNALS__'] !== undefined;

  ngOnInit(): void {
    // Defaults: source folder (spec goal #6) + "<stem> (TextBased).mp4".
    const src = this.videoPath();
    const slash = src.lastIndexOf('/');
    // slash>0: normal ".../dir/file". slash===0: a root-level file → "/".
    // slash<0: no separator (shouldn't happen for absolute sources) → as-is.
    this.folder.set(slash > 0 ? src.slice(0, slash) : slash === 0 ? '/' : src);
    const stem = this.videoName().replace(/\.[^.]+$/, '');
    this.filename.set(`${stem} (TextBased).mp4`);

    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        this.requestDismiss();
        return;
      }
      if (ev.key === 'Tab') this.handleTabTrap(ev);
    };
    window.addEventListener('keydown', onKey, true);
    this.destroyRef.onDestroy(() => window.removeEventListener('keydown', onKey, true));
    this.destroyRef.onDestroy(() => {
      if (this.pollTimer !== null) clearTimeout(this.pollTimer);
      if (this.chapterSaveTimer !== null) clearTimeout(this.chapterSaveTimer);
      if (this.copiedResetTimer !== null) clearTimeout(this.copiedResetTimer);
    });

    // Same double-rAF focus dance as the filler modal (@if-inserted DOM).
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const dlg = this.dialogEl()?.nativeElement;
      dlg?.querySelector<HTMLElement>('button, input')?.focus();
    }));
  }

  // ---------- dismissal rules (spec 3b) ----------

  /** Esc / backdrop / Cancel-button dismissal. While running: ignored —
   * cancelling an export is an explicit action, not a click-away. From the
   * overwrite prompt: back to the form, not out of the modal. */
  requestDismiss(): void {
    const phase = this.phase();
    if (phase === 'running') return;
    if (phase === 'overwrite') {
      this.phase.set('configure');
      return;
    }
    this.close.emit();
  }

  onBackdropClick(): void {
    this.requestDismiss();
  }

  onDialogClick(ev: MouseEvent): void {
    ev.stopPropagation();
  }

  // ---------- configure ----------

  setResolution(r: ExportResolution): void {
    if (r === '4k' && this.fourKDisabled()) return;
    this.resolution.set(r);
  }

  setAspect(a: ExportAspectRatio): void {
    this.aspectRatio.set(a);
  }

  setQuality(q: ExportQuality): void {
    this.quality.set(q);
  }

  onFolderInput(value: string): void {
    this.folder.set(value);
    this.configError.set('');
  }

  onFilenameInput(value: string): void {
    this.filename.set(value);
    this.configError.set('');
  }

  async chooseFolder(): Promise<void> {
    try {
      const selected = await openFolderDialog({
        directory: true,
        multiple: false,
        defaultPath: this.folder() || undefined,
      });
      if (typeof selected === 'string' && selected.length > 0) {
        this.folder.set(selected);
      }
    } catch {
      // Browser/E2E mode: no Tauri dialog — the folder stays a text input.
    }
  }

  // ---------- export lifecycle ----------

  async startExport(force = false): Promise<void> {
    // Re-entrancy guard: the POST is awaited before phase flips to 'running',
    // so without this a double-click of Export (or "Yes, overwrite") fires a
    // second job that the sidecar rejects with a concurrency 409, spuriously
    // flipping the modal to the error state while the first job runs fine.
    if (!this.canExport() || this.submitting()) return;
    this.submitting.set(true);
    this.cancelNote.set('');
    this.errorMessage.set('');
    this.configError.set('');
    try {
      const job = await this.projects.startExport(this.projectId(), {
        output_path: this.outputPath(),
        resolution: this.resolution(),
        aspect_ratio: this.aspectRatio(),
        quality: this.quality(),
        force,
      });
      this.jobId = job.job_id;
      this.progress.set(0);
      this.statusMessage.set('Preparing…');
      this.etaSeconds.set(null);
      this.startedAt = Date.now();
      this.phase.set('running');
      this.schedulePoll();
    } catch (e) {
      // The existing-file 409 is the overwrite-confirmation round-trip (spec
      // 3f). It's the only 409 whose message carries "force=true" — match on
      // that, NOT "already exists", so a concurrency 409 (or a path that
      // literally contains "already exists") can't be misrouted here.
      if (e instanceof ApiError && e.status === 409 && /force=true/i.test(e.message)) {
        // Either the video itself or the .srt next to it; say which.
        this.overwriteTarget.set(
          /\.srt already exists/i.test(e.message)
            ? this.outputPath().replace(/\.mp4$/i, '.srt')
            : this.outputPath(),
        );
        this.phase.set('overwrite');
        return;
      }
      // A 400 is an actionable validation problem (bad folder, name, path) —
      // keep the user on the configure form with an inline reason rather than
      // throwing them to the full error screen (M6).
      if (e instanceof ApiError && e.status === 400) {
        this.configError.set(e.message);
        // The message only renders on the form; a 400 on the "Yes,
        // overwrite" retry must not leave the user on a dead prompt.
        this.phase.set('configure');
        return;
      }
      this.errorMessage.set(e instanceof Error ? e.message : String(e));
      this.phase.set('error');
    } finally {
      this.submitting.set(false);
    }
  }

  confirmOverwrite(): void {
    void this.startExport(true);
  }

  declineOverwrite(): void {
    this.phase.set('configure');
  }

  cancelExport(): void {
    const jobId = this.jobId;
    if (!jobId) return;
    this.statusMessage.set('Cancelling…');
    this.projects.cancelJob(jobId).catch(() => { /* best-effort */ });
  }

  private schedulePoll(): void {
    this.pollTimer = setTimeout(() => void this.poll(), EXPORT_POLL_INTERVAL_MS);
  }

  private async poll(): Promise<void> {
    const jobId = this.jobId;
    if (!jobId) return;
    try {
      const job = await this.projects.getJob(jobId);
      if (job.progress > this.progress()) this.progress.set(job.progress);
      if (job.status === 'running' || job.status === 'queued') {
        this.statusMessage.set(job.message || 'Exporting…');
      }
      this.updateEta(job.progress);
      if (job.status === 'completed') {
        this.progress.set(1);
        this.result.set((job.result as ExportResultSummary) ?? null);
        this.jobId = null;
        this.phase.set('success');
        return;
      }
      if (job.status === 'failed') {
        this.errorMessage.set(job.error || job.message || 'Export failed.');
        this.jobId = null;
        this.phase.set('error');
        return;
      }
      if (job.status === 'cancelled') {
        this.jobId = null;
        this.phase.set('configure');
        this.cancelNote.set('Export cancelled — nothing was written.');
        return;
      }
    } catch (e) {
      // Transient poll error (sidecar busy?) — keep polling, F4 precedent.
      console.warn('export poll error:', e instanceof Error ? e.message : e);
    }
    this.schedulePoll();
  }

  /** Wall-clock linear extrapolation, same shape as F4's ETA. Suppressed
   * below 5% progress where the estimate is meaningless. */
  private updateEta(progress: number): void {
    if (progress < 0.05) {
      this.etaSeconds.set(null);
      return;
    }
    const elapsed = (Date.now() - this.startedAt) / 1000;
    this.etaSeconds.set(Math.max(0, Math.round(elapsed * (1 - progress) / progress)));
  }

  formatEta(): string {
    const eta = this.etaSeconds();
    if (eta === null) return '';
    if (eta <= 5) return 'almost done';
    if (eta < 90) return `${eta} sec left`;
    return `about ${Math.round(eta / 60)} min left`;
  }

  // ---------- v1.1 A3: chapters section ----------

  toggleChapters(): void {
    const open = !this.chaptersOpen();
    this.chaptersOpen.set(open);
    if (open && this.chapters() === null) void this.loadChapters();
  }

  private async loadChapters(): Promise<void> {
    this.chaptersLoading.set(true);
    this.chaptersError.set('');
    try {
      const payload = await this.projects.getChapters(this.projectId());
      this.chapters.set(payload.chapters);
      this.chaptersYoutubeText.set(payload.youtube_text);
    } catch (e) {
      this.chaptersError.set(e instanceof Error ? e.message : String(e));
    } finally {
      this.chaptersLoading.set(false);
    }
  }

  /** Effective (shown) title for a chapter row. */
  chapterTitle(ch: ChapterItem): string {
    return ch.edited_title ?? ch.title;
  }

  onChapterTitleInput(id: string, value: string): void {
    const list = this.chapters();
    if (!list) return;
    this.chapters.set(list.map((ch) =>
      ch.id === id ? { ...ch, edited_title: value } : ch,
    ));
    // Latest-only debounce, same pattern as the caption edit autosave.
    if (this.chapterSaveTimer !== null) clearTimeout(this.chapterSaveTimer);
    this.chapterSaveTimer = setTimeout(() => void this.saveChapterTitles(), 500);
  }

  private async saveChapterTitles(): Promise<void> {
    const list = this.chapters();
    if (!list) return;
    try {
      const payload = await this.projects.updateChapterTitles(
        this.projectId(),
        list.map((ch) => ({ id: ch.id, edited_title: ch.edited_title })),
      );
      // Only refresh the copy-text — do NOT overwrite this.chapters from the
      // response. The user may have typed more since this debounced save
      // fired; the local signal is authoritative for the inputs, and echoing
      // the server payload back would clobber those in-flight keystrokes.
      this.chaptersYoutubeText.set(payload.youtube_text);
    } catch (e) {
      console.warn('chapter save error:', e instanceof Error ? e.message : e);
    }
  }

  async copyChaptersForYouTube(): Promise<void> {
    const text = this.chaptersYoutubeText();
    if (!text) return;
    this.chaptersCopyError.set('');
    try {
      await navigator.clipboard.writeText(text);
      this.chaptersCopied.set(true);
      if (this.copiedResetTimer !== null) clearTimeout(this.copiedResetTimer);
      this.copiedResetTimer = setTimeout(() => this.chaptersCopied.set(false), 2000);
    } catch (e) {
      // Inline, non-fatal — the list stays visible so the user can still
      // select the timestamps manually. (Must NOT set chaptersError, which
      // would replace the whole section and strand it.)
      this.chaptersCopyError.set('Couldn’t copy automatically — select the list above.');
      console.warn('clipboard error:', e instanceof Error ? e.message : e);
    }
  }

  formatChapterTime(ms: number): string {
    const total = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const mm = `${m}`.padStart(2, '0');
    const ss = `${s}`.padStart(2, '0');
    return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
  }

  // ---------- success actions (Tauri-only; hidden in browser mode) ----------

  async revealInFinder(): Promise<void> {
    const path = this.result()?.output_path;
    if (!path) return;
    this.actionError.set('');
    try {
      await revealItemInDir(path);
    } catch (e) {
      this.actionError.set('Couldn’t reveal the file in Finder.');
      console.warn('reveal failed:', e instanceof Error ? e.message : e);
    }
  }

  async openFile(): Promise<void> {
    const path = this.result()?.output_path;
    if (!path) return;
    this.actionError.set('');
    try {
      await openPath(path);
    } catch (e) {
      // e.g. no default app, or the path is outside the opener capability
      // scope — surface it rather than letting the button look broken.
      this.actionError.set('Couldn’t open the file. It’s saved at the path above.');
      console.warn('open failed:', e instanceof Error ? e.message : e);
    }
  }

  tryAgain(): void {
    this.errorMessage.set('');
    this.phase.set('configure');
  }

  // ---------- helpers ----------

  resultFilename(): string {
    const path = this.result()?.output_path ?? '';
    return path.slice(path.lastIndexOf('/') + 1);
  }

  resultFolder(): string {
    const path = this.result()?.output_path ?? '';
    const slash = path.lastIndexOf('/');
    return slash > 0 ? path.slice(0, slash) : path;
  }

  formatClockSec(seconds: number): string {
    const total = Math.round(seconds);
    const m = Math.floor(total / 60);
    const s = `${total % 60}`.padStart(2, '0');
    return `${m}:${s}`;
  }

  /** Cut amount for the summary — sub-second cuts read as "0.6s", not a
   * meaningless "0:00" (matches the editor header). */
  formatCutDuration(seconds: number): string {
    if (seconds < 1) return `${seconds.toFixed(1)}s`;
    if (seconds < 60) return `${Math.round(seconds)}s`;
    return this.formatClockSec(seconds);
  }

  private handleTabTrap(ev: KeyboardEvent): void {
    const dlg = this.dialogEl()?.nativeElement;
    if (!dlg) return;
    const focusables = dlg.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])',
    );
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement as HTMLElement | null;
    if (ev.shiftKey && active === first) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && active === last) {
      ev.preventDefault();
      first.focus();
    }
  }
}
