import {
  Component,
  DestroyRef,
  inject,
  input,
  OnInit,
  output,
  signal,
} from '@angular/core';
import { DecimalPipe } from '@angular/common';

import { ProjectService } from '../project.service';
import { JobResponse } from '../sidecar.types';

const POLL_INTERVAL_MS = 1500;

@Component({
  selector: 'app-transcription-progress',
  standalone: true,
  imports: [DecimalPipe],
  templateUrl: './transcription-progress.component.html',
  styleUrl: './transcription-progress.component.css',
})
export class TranscriptionProgressComponent implements OnInit {
  private readonly projects = inject(ProjectService);
  private readonly destroyRef = inject(DestroyRef);

  readonly jobId = input.required<string>();
  readonly projectId = input.required<string>();
  readonly videoName = input<string>('Your video');

  /** Fires once the job reaches `completed`. Parent fetches the project. */
  readonly completed = output<string>();  // emits project_id
  /** Fires on `cancelled` or `failed`. Parent returns to empty state. */
  readonly aborted = output<{ reason: 'cancelled' | 'failed'; message: string }>();

  readonly progress = signal<number>(0);   // 0..1
  readonly status = signal<string>('Preparing...');
  readonly job = signal<JobResponse | null>(null);
  readonly etaSeconds = signal<number | null>(null);
  readonly cancelling = signal<boolean>(false);

  private startedAt = Date.now();
  private terminated = false;

  ngOnInit(): void {
    this.poll();
  }

  async cancel(): Promise<void> {
    if (this.cancelling()) return;
    this.cancelling.set(true);
    try {
      await this.projects.cancelJob(this.jobId());
    } catch (e) {
      this.cancelling.set(false);
      this.status.set(
        `Couldn't request cancel: ${e instanceof Error ? e.message : String(e)}`,
      );
    }
  }

  /** Format ETA seconds as "about N min" / "under a minute" / "N sec". */
  formatEta(): string {
    const s = this.etaSeconds();
    if (s === null || !Number.isFinite(s)) return 'estimating...';
    if (s < 5) return 'almost done';
    if (s < 60) return `${Math.round(s)} sec`;
    const minutes = Math.round(s / 60);
    return minutes === 1 ? 'about 1 min' : `about ${minutes} min`;
  }

  private async poll(): Promise<void> {
    if (this.terminated) return;
    try {
      const job = await this.projects.getJob(this.jobId());
      this.job.set(job);
      // Monotonic progress — never let the UI bar regress between polls.
      if (job.progress > this.progress()) this.progress.set(job.progress);
      this.status.set(job.message || job.status);
      this.updateEta(job.progress);

      if (job.status === 'completed') {
        this.terminated = true;
        this.progress.set(1);
        this.completed.emit(this.projectId());
        return;
      }
      if (job.status === 'failed') {
        this.terminated = true;
        this.aborted.emit({
          reason: 'failed',
          message: job.error || job.message || 'Transcription failed.',
        });
        return;
      }
      if (job.status === 'cancelled') {
        this.terminated = true;
        this.aborted.emit({ reason: 'cancelled', message: 'Cancelled.' });
        return;
      }
    } catch (e) {
      // Transient errors (sidecar restart, briefly unreachable) shouldn't
      // abort the poll. Surface the message in the status line and keep
      // trying — if it's permanent, the user will hit Cancel.
      this.status.set(
        `Lost connection to sidecar: ${e instanceof Error ? e.message : String(e)}`,
      );
    }

    const timer = setTimeout(() => this.poll(), POLL_INTERVAL_MS);
    this.destroyRef.onDestroy(() => {
      clearTimeout(timer);
      this.terminated = true;
    });
  }

  private updateEta(progress: number): void {
    // Wall-time linear ETA — good enough for the user, perfect ETA isn't
    // possible since WhisperX itself has no progress signal beyond stage
    // boundaries (see ADR 0007 + the _ticking_progress helper). We start
    // emitting an ETA only after we've seen some real progress (5%+) so
    // the first guess isn't wildly wrong.
    if (progress < 0.05) {
      this.etaSeconds.set(null);
      return;
    }
    const elapsedMs = Date.now() - this.startedAt;
    const totalMs = elapsedMs / progress;
    const remainingMs = totalMs - elapsedMs;
    this.etaSeconds.set(Math.max(0, remainingMs / 1000));
  }
}
