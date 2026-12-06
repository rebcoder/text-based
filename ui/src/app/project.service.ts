import { Injectable, inject } from '@angular/core';
import { SidecarService } from './sidecar.service';
import {
  AudioPayload,
  CaptionsPayload,
  CaptionStyleId,
  ChaptersPayload,
  CreateJobResponse,
  EditsPayload,
  ExportRequestOptions,
  FillersPayload,
  JobResponse,
  ProjectResponse,
  RecentProject,
} from './sidecar.types';

/** Error carrying the HTTP status so callers can branch on it (F6 needs to
 * tell the 409 overwrite-confirmation apart from other failures). Subclasses
 * Error, so every existing `e.message` catch site keeps working unchanged. */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = 'ApiError';
  }
}

/**
 * Typed wrapper around the sidecar HTTP routes. Every method awaits
 * `SidecarService.ready()` first so we never fetch before the Tauri shell
 * has handed us the port via `invoke('get_sidecar_port')`.
 *
 * Error handling is intentionally simple — fetch rejects on transport
 * errors, and 4xx/5xx responses surface as `Error` with the server's
 * `detail` message attached. Components decide how to render those.
 */
@Injectable({ providedIn: 'root' })
export class ProjectService {
  private readonly sidecar = inject(SidecarService);

  async createProject(
    videoPath: string,
    language: 'auto' | 'en' | 'hi' = 'auto',
  ): Promise<ProjectResponse> {
    return this.post<ProjectResponse>('/projects', {
      video_path: videoPath,
      language,
    });
  }

  async getProject(projectId: string): Promise<ProjectResponse> {
    return this.get<ProjectResponse>(`/projects/${encodeURIComponent(projectId)}`);
  }

  /** Absolute sidecar origin, for resources the browser loads itself
   * (<img src>) rather than through fetch. */
  async baseUrl(): Promise<string> {
    return this.sidecar.ready();
  }

  async listRecent(): Promise<RecentProject[]> {
    const body = await this.get<{ items: RecentProject[] }>('/projects/recent');
    return body.items;
  }

  async startTranscribe(projectId: string): Promise<CreateJobResponse> {
    return this.post<CreateJobResponse>('/jobs/transcribe', { project_id: projectId });
  }

  async getJob(jobId: string): Promise<JobResponse> {
    return this.get<JobResponse>(`/jobs/${encodeURIComponent(jobId)}`);
  }

  async cancelJob(jobId: string): Promise<JobResponse> {
    return this.delete<JobResponse>(`/jobs/${encodeURIComponent(jobId)}`);
  }

  async updateEdits(projectId: string, edits: EditsPayload): Promise<{ status: string }> {
    return this.put(`/projects/${encodeURIComponent(projectId)}/edits`, edits);
  }

  async updateFillers(projectId: string, fillers: FillersPayload): Promise<{ status: string }> {
    return this.put(`/projects/${encodeURIComponent(projectId)}/fillers`, fillers);
  }

  async redetectFillers(projectId: string): Promise<FillersPayload> {
    return this.post<FillersPayload>(
      `/projects/${encodeURIComponent(projectId)}/fillers/detect`,
      {},
    );
  }

  /** F4: kick off a background audio-enhancement job (Studio Sound). */
  async startAudioEnhance(projectId: string): Promise<CreateJobResponse> {
    return this.post<CreateJobResponse>('/jobs/audio-enhance', { project_id: projectId });
  }

  /** F4: flip the per-project Studio Sound toggle (F4.7/F4.8). Returns the
   * updated audio.json under `audio`. */
  async updateAudio(projectId: string, enabled: boolean): Promise<{ status: string; audio: AudioPayload }> {
    return this.put(`/projects/${encodeURIComponent(projectId)}/audio`, { enabled });
  }

  // ---------- F5: captions ----------

  /** Get captions (auto-generates on first read once transcribed). */
  async getCaptions(projectId: string): Promise<CaptionsPayload> {
    return this.get<CaptionsPayload>(`/projects/${encodeURIComponent(projectId)}/captions`);
  }

  /** Re-derive segments from transcript + cuts (preserves edits). Called when
   * cuts change (grouping shifts). */
  async regenerateCaptions(projectId: string): Promise<CaptionsPayload> {
    return this.post<CaptionsPayload>(
      `/projects/${encodeURIComponent(projectId)}/captions/regenerate`, {},
    );
  }

  /** Save per-segment caption edits (full payload, debounced by the caller). */
  async updateCaptions(projectId: string, captions: CaptionsPayload): Promise<{ status: string }> {
    return this.put(`/projects/${encodeURIComponent(projectId)}/captions`, captions);
  }

  /** Change caption style — regenerates segments and returns them. */
  async updateCaptionStyle(projectId: string, style: CaptionStyleId): Promise<CaptionsPayload> {
    return this.put<CaptionsPayload>(
      `/projects/${encodeURIComponent(projectId)}/captions/style`, { style },
    );
  }

  /** Toggle burn-in vs SRT sidecar (F5.7). */
  async updateCaptionBurnIn(projectId: string, burnIn: boolean): Promise<{ status: string; burn_in: boolean }> {
    return this.put(`/projects/${encodeURIComponent(projectId)}/captions/burn-in`, { burn_in: burnIn });
  }

  // ---------- v1.1 A3: chapters ----------

  /** Detect chapters (regenerates from current cuts; preserves edited titles). */
  async getChapters(projectId: string): Promise<ChaptersPayload> {
    return this.get<ChaptersPayload>(`/projects/${encodeURIComponent(projectId)}/chapters`);
  }

  /** Save per-chapter title edits; returns the payload with fresh youtube_text. */
  async updateChapterTitles(
    projectId: string,
    edits: { id: string; edited_title: string | null }[],
  ): Promise<ChaptersPayload> {
    return this.put<ChaptersPayload>(
      `/projects/${encodeURIComponent(projectId)}/chapters`, { chapters: edits },
    );
  }

  // ---------- F6: export ----------

  /** F6: kick off a background export job. Options only — the sidecar
   * resolves cuts/audio/captions from the project's own files, and a 409
   * (existing file / concurrent export) surfaces as ApiError(status=409). */
  async startExport(projectId: string, options: ExportRequestOptions): Promise<CreateJobResponse> {
    return this.post<CreateJobResponse>('/jobs/export', {
      project_id: projectId,
      ...options,
    });
  }

  // ---------- internal HTTP helpers ----------

  private async get<T>(path: string): Promise<T> {
    return this.request<T>('GET', path);
  }

  private async post<T>(path: string, body: unknown): Promise<T> {
    return this.request<T>('POST', path, body);
  }

  private async delete<T>(path: string): Promise<T> {
    return this.request<T>('DELETE', path);
  }

  private async put<T>(path: string, body: unknown): Promise<T> {
    return this.request<T>('PUT', path, body);
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const base = await this.sidecar.ready();
    const init: RequestInit = { method };
    if (body !== undefined) {
      init.headers = { 'Content-Type': 'application/json' };
      init.body = JSON.stringify(body);
    }
    const res = await fetch(`${base}${path}`, init);
    if (!res.ok) {
      const detail = await this.readErrorDetail(res);
      throw new ApiError(detail, res.status);
    }
    return (await res.json()) as T;
  }

  private async readErrorDetail(res: Response): Promise<string> {
    // FastAPI puts the user-facing message under .detail. Fall back to
    // text() for non-JSON errors so we still surface something useful.
    try {
      const body = await res.clone().json();
      if (typeof body.detail === 'string') return body.detail;
      return JSON.stringify(body);
    } catch {
      try {
        return await res.text();
      } catch {
        return `HTTP ${res.status}`;
      }
    }
  }
}
