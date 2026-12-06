import {
  Component,
  DestroyRef,
  inject,
  OnInit,
  output,
  signal,
} from '@angular/core';
import { getCurrentWebview } from '@tauri-apps/api/webview';
import { open as openFileDialog } from '@tauri-apps/plugin-dialog';
import { DatePipe } from '@angular/common';

import { ProjectService } from '../project.service';
import { RecentProject } from '../sidecar.types';

const ALLOWED_EXTENSIONS = ['mp4', 'mov'] as const;

type DropHint = 'idle' | 'hover' | 'rejecting';

/** v1.1 A1 — transcription-language preference, stored per-project in the
 * manifest at create time. 'auto' = Whisper detects. */
export type TranscriptionLanguage = 'auto' | 'en' | 'hi';

export interface ImportRequest {
  path: string;
  language: TranscriptionLanguage;
}

@Component({
  selector: 'app-empty-state',
  standalone: true,
  imports: [DatePipe],
  templateUrl: './empty-state.component.html',
  styleUrl: './empty-state.component.css',
})
export class EmptyStateComponent implements OnInit {
  private readonly projects = inject(ProjectService);
  private readonly destroyRef = inject(DestroyRef);

  /** Emitted when the user drops a valid file or picks one via dialog. */
  readonly fileChosen = output<ImportRequest>();
  /** Emitted when the user clicks a recent-projects card. */
  readonly recentChosen = output<string>();

  readonly hint = signal<DropHint>('idle');
  readonly hintMessage = signal<string>('');
  readonly recent = signal<RecentProject[]>([]);
  readonly recentError = signal<string | null>(null);
  /** Sidecar origin for poster <img> tags; empty until the port handshake resolves. */
  readonly apiBase = signal<string>('');
  /** Projects whose poster request failed — the card shows a placeholder instead. */
  readonly thumbFailed = signal<ReadonlySet<string>>(new Set());
  /** v1.1 A1: applies to the NEXT import only — changing it never
   * retranscribes an existing project. */
  readonly language = signal<TranscriptionLanguage>('auto');

  async ngOnInit(): Promise<void> {
    // Tauri-only: window-level drag-drop. In Playwright / browser dev
    // mode (no `window.__TAURI_INTERNALS__`), this would throw and abort
    // ngOnInit before the recent-projects fetch runs. The fallback is
    // the "or click to browse" button + the recent list, which is
    // enough for E2E tests of the editor flows.
    if (this.isInsideTauri()) {
      const unlisten = await getCurrentWebview().onDragDropEvent((event) => {
        const payload = event.payload;
        if (payload.type === 'enter' || payload.type === 'over') {
          if (this.hint() === 'idle') this.hint.set('hover');
        } else if (payload.type === 'leave') {
          if (this.hint() !== 'rejecting') this.hint.set('idle');
        } else if (payload.type === 'drop') {
          this.handleDroppedPaths(payload.paths);
        }
      });
      this.destroyRef.onDestroy(unlisten);
    }

    // Load recent projects. Best-effort — if the sidecar isn't reachable
    // we just show an empty list with an inline error.
    try {
      this.apiBase.set(await this.projects.baseUrl());
      this.recent.set(await this.projects.listRecent());
    } catch (e) {
      this.recentError.set(e instanceof Error ? e.message : String(e));
    }
  }

  private isInsideTauri(): boolean {
    return typeof window !== 'undefined' && (window as any).__TAURI_INTERNALS__ !== undefined;
  }

  async pickFromDialog(): Promise<void> {
    const selected = await openFileDialog({
      multiple: false,
      directory: false,
      filters: [{ name: 'Video', extensions: [...ALLOWED_EXTENSIONS] }],
    });
    if (typeof selected === 'string' && selected.length > 0) {
      this.fileChosen.emit({ path: selected, language: this.language() });
    }
  }

  onLanguageChange(value: string): void {
    if (value === 'auto' || value === 'en' || value === 'hi') {
      this.language.set(value);
    }
  }

  thumbUrl(p: RecentProject): string {
    return `${this.apiBase()}/projects/${p.project_id}/thumbnail`;
  }

  onThumbError(p: RecentProject): void {
    this.thumbFailed.update((s) => new Set(s).add(p.project_id));
  }

  selectRecent(p: RecentProject): void {
    this.recentChosen.emit(p.project_id);
  }

  private handleDroppedPaths(paths: string[]): void {
    if (paths.length === 0) {
      this.flashRejection('No path in drop event — try again.');
      return;
    }
    // F1 imports one file at a time. If multiple, take the first MP4/MOV
    // and ignore the rest (vs. error) — fewer surprises.
    const video = paths.find((p) => this.hasAllowedExtension(p));
    if (!video) {
      this.flashRejection(
        `Only MP4 and MOV are supported. Dropped: ${paths.map(this.basename).join(', ')}`,
      );
      return;
    }
    this.hint.set('idle');
    this.hintMessage.set('');
    this.fileChosen.emit({ path: video, language: this.language() });
  }

  private hasAllowedExtension(path: string): boolean {
    const dot = path.lastIndexOf('.');
    if (dot < 0) return false;
    const ext = path.slice(dot + 1).toLowerCase();
    return (ALLOWED_EXTENSIONS as readonly string[]).includes(ext);
  }

  private basename(path: string): string {
    const slash = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
    return slash >= 0 ? path.slice(slash + 1) : path;
  }

  private flashRejection(message: string): void {
    this.hint.set('rejecting');
    this.hintMessage.set(message);
    setTimeout(() => {
      if (this.hint() === 'rejecting') {
        this.hint.set('idle');
        this.hintMessage.set('');
      }
    }, 2500);
  }
}
