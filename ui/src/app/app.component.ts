import { Component, inject, signal } from '@angular/core';
import { RouterOutlet } from '@angular/router';
import { EmptyStateComponent, ImportRequest } from './empty-state/empty-state.component';
import { TranscriptionProgressComponent } from './transcription-progress/transcription-progress.component';
import { TranscriptEditorComponent } from './transcript-editor/transcript-editor.component';
import { ProjectService } from './project.service';
import { AudioPayload, EditsPayload, FillersPayload, Transcript } from './sidecar.types';

type View =
  | { kind: 'empty' }
  | { kind: 'starting'; message: string }
  | { kind: 'transcribing'; jobId: string; projectId: string; videoName: string }
  | {
      kind: 'editor';
      projectId: string;
      projectPath: string;
      videoName: string;
      videoPath: string;
      transcript: Transcript;
      edits: EditsPayload | null;
      fillers: FillersPayload | null;
      audio: AudioPayload | null;
    }
  | { kind: 'error'; message: string };

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [
    RouterOutlet,
    EmptyStateComponent,
    TranscriptionProgressComponent,
    TranscriptEditorComponent,
  ],
  templateUrl: './app.component.html',
  styleUrl: './app.component.css',
})
export class AppComponent {
  private readonly projects = inject(ProjectService);

  readonly view = signal<View>({ kind: 'empty' });

  /** Triggered by EmptyStateComponent when the user drops or picks a file. */
  async onFileChosen(req: ImportRequest): Promise<void> {
    const videoPath = req.path;
    const videoName = this.basename(videoPath);
    this.view.set({ kind: 'starting', message: `Creating project for ${videoName}…` });
    try {
      const project = await this.projects.createProject(videoPath, req.language);
      const job = await this.projects.startTranscribe(project.project_id);
      this.view.set({
        kind: 'transcribing',
        jobId: job.job_id,
        projectId: project.project_id,
        videoName,
      });
    } catch (e) {
      this.view.set({
        kind: 'error',
        message: e instanceof Error ? e.message : String(e),
      });
    }
  }

  /** Triggered by EmptyStateComponent when the user clicks a recent project. */
  async onRecentChosen(projectId: string): Promise<void> {
    this.view.set({ kind: 'starting', message: 'Loading project…' });
    try {
      const project = await this.projects.getProject(projectId);
      const videoName = this.basename(project.video_path);
      if (project.transcript) {
        this.view.set({
          kind: 'editor',
          projectId,
          projectPath: project.path,
          videoName,
          videoPath: project.video_path,
          transcript: project.transcript,
          edits: project.edits ?? null,
          fillers: project.fillers ?? null,
          audio: project.audio ?? null,
        });
      } else {
        // Recent project that never finished transcribing: restart the job.
        const job = await this.projects.startTranscribe(projectId);
        this.view.set({
          kind: 'transcribing',
          jobId: job.job_id,
          projectId,
          videoName,
        });
      }
    } catch (e) {
      this.view.set({
        kind: 'error',
        message: e instanceof Error ? e.message : String(e),
      });
    }
  }

  /** Transcription progress finished — load full project + render. */
  async onTranscriptionCompleted(projectId: string): Promise<void> {
    this.view.set({ kind: 'starting', message: 'Loading transcript…' });
    try {
      const project = await this.projects.getProject(projectId);
      if (!project.transcript) {
        throw new Error('Transcription completed but no transcript was found.');
      }
      this.view.set({
        kind: 'editor',
        projectId,
        projectPath: project.path,
        videoName: this.basename(project.video_path),
        videoPath: project.video_path,
        transcript: project.transcript,
        edits: project.edits ?? null,
        fillers: project.fillers ?? null,
        audio: project.audio ?? null,
      });
    } catch (e) {
      this.view.set({
        kind: 'error',
        message: e instanceof Error ? e.message : String(e),
      });
    }
  }

  /** Transcription cancelled or failed — go back to import. */
  onTranscriptionAborted(event: { reason: 'cancelled' | 'failed'; message: string }): void {
    if (event.reason === 'cancelled') {
      this.view.set({ kind: 'empty' });
    } else {
      this.view.set({ kind: 'error', message: event.message });
    }
  }

  goEmpty(): void {
    this.view.set({ kind: 'empty' });
  }

  private basename(path: string): string {
    const slash = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
    const tail = slash >= 0 ? path.slice(slash + 1) : path;
    return tail || 'Untitled';
  }
}
