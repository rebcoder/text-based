// Type definitions for the sidecar HTTP contract. Mirror the Python
// services exactly — when those change, update here too. The schemas
// matter for F2 onwards because the transcript shape feeds F3 (filler
// detection), F5 (captions), and F6 (export).

export interface Word {
  text: string;
  start: number;       // seconds
  end: number;         // seconds
  confidence: number;  // 0..1
}

export interface Transcript {
  language: string;
  duration_seconds: number;
  words: Word[];
}

export interface CutRange {
  id: string;
  startIdx: number;
  endIdx: number;
  reason: 'manual' | 'filler' | 'silence';
  createdAt: string;
}

export interface EditsPayload {
  version: number;
  cuts: CutRange[];
  textOverrides: Record<string, string>;   // word-index string → override text
}

/** A single detected filler. `accepted = null` means "not yet decided"
 * (the count in the toolbar button); `true` = user accepted (cut);
 * `false` = user rejected (stays marked, won't show in next modal). */
export interface FillerMatch {
  id: string;
  word_ids: number[];
  phrase: string;
  confidence: number;
  start_ms: number;
  end_ms: number;
  accepted: boolean | null;
}

export interface FillersPayload {
  version: number;
  detected_at: string | null;
  filler_list_used: string[];
  matches: FillerMatch[];
}

/** F4 — Studio Sound (noise reduction) state, persisted per-project in
 * audio.json. `studio_sound_enabled` is the user's toggle (F4.7/F4.8),
 * independent of `enhanced_at` which is null until enhanced.wav exists. */
export interface AudioPayload {
  version: number;
  studio_sound_enabled: boolean;
  enhanced_at: string | null;
  filter_used: string | null;
  source_duration_seconds: number | null;
  output_duration_seconds: number | null;
}

/** F5 — a single caption segment. `text` is the as-transcribed base (the UI
 * folds in F2 textOverrides + `edited_text` at render time); `word_ids` are
 * integer transcript indices; `highlight_word_id` is set only for Highlight. */
export interface CaptionSegment {
  id: string;
  start_ms: number;
  end_ms: number;
  text: string;
  word_ids: number[];
  edited_text: string | null;
  highlight_word_id: number | null;
}

export type CaptionStyleId = 'default' | 'highlight' | 'editorial' | 'code';

/** Declarative rendering hints for a style (sidecar describes, UI maps to CSS). */
export interface CaptionStyleMeta {
  id: CaptionStyleId;
  name: string;
  rendering: {
    font_family: string;
    font_weight: number;
    italic: boolean;
    text_transform: string;
    stroke_px: number;
    shadow: boolean;
    accent_highlight: boolean;
    position_bottom_pct: number;
  };
}

export interface CaptionsPayload {
  version: number;
  style: CaptionStyleId;
  burn_in: boolean;
  segments: CaptionSegment[];
  style_meta?: CaptionStyleMeta;  // present on the dedicated caption endpoints
}

export interface ProjectResponse {
  project_id: string;
  path: string;
  video_path: string;
  /** v1.1 A1 — transcription-language preference ('auto' for pre-A1 projects). */
  language: 'auto' | 'en' | 'hi';
  created_at: number;
  updated_at: number;
  transcript: Transcript | null;
  edits: EditsPayload;
  fillers: FillersPayload;
  audio: AudioPayload;
  captions: CaptionsPayload;
}

export interface RecentProject {
  project_id: string;
  path: string;
  video_name: string;
  last_opened_at: number;
}

export type JobStatus =
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'completed'
  | 'failed'
  | 'cancelled';

export interface JobResponse {
  job_id: string;
  status: JobStatus;
  progress: number;     // 0..1
  message: string;
  created_at: number;
  updated_at: number;
  error?: string;
  // Shape depends on the job kind (transcribe vs audio-enhance vs export).
  // Pollers only read status/progress/message; consumers that need the
  // result narrow by the fields they expect.
  result?: TranscriptionResultSummary | EnhancementResultSummary | ExportResultSummary;
}

export interface TranscriptionResultSummary {
  transcript_path: string;
  language: string;
  duration_seconds: number;
  word_count: number;
  filtered_segment_count: number;
}

/** F4 — POST /jobs/audio-enhance result. `audio` is the freshly-written
 * audio.json so the editor can update its toggle state without a reload. */
export interface EnhancementResultSummary {
  enhanced_path: string;
  source_duration_seconds: number;
  output_duration_seconds: number;
  filter_used: string;
  audio: AudioPayload;
}

export interface CreateJobResponse {
  job_id: string;
  status: JobStatus;
  project_id: string;
}

// ---------- F6: export ----------

export type ExportResolution = '720p' | '1080p' | '4k';
export type ExportAspectRatio = 'original' | '16:9' | '9:16' | '1:1';
export type ExportQuality = 'web' | 'standard' | 'high';

/** F6 — POST /jobs/export options. `write_srt` is NOT here on purpose: the
 * sidecar derives it from captions.json's burn_in (single source of truth).
 * `force` is the overwrite confirmation — a 409 without it, a replace with. */
export interface ExportRequestOptions {
  output_path: string;
  resolution: ExportResolution;
  aspect_ratio: ExportAspectRatio;
  quality: ExportQuality;
  force?: boolean;
}

/** v1.1 A3 — one detected chapter. `title` is the suggested (derived)
 * title; `edited_title` is the user's override (null = use suggestion).
 * `output_ms` is on the post-cut OUTPUT timeline. */
export interface ChapterItem {
  id: string;
  word_id: number;
  output_ms: number;
  title: string;
  edited_title: string | null;
}

/** v1.1 A3 — GET/PUT /projects/{id}/chapters. `youtube_text` is the
 * ready-to-paste `MM:SS Title` block, formatted server-side. */
export interface ChaptersPayload {
  version: number;
  generated_at: string | null;
  chapters: ChapterItem[];
  youtube_text: string;
}

/** F6 — POST /jobs/export result (mirrors services/export.py result_to_dict). */
export interface ExportResultSummary {
  output_path: string;
  srt_path: string | null;
  duration_seconds: number;
  kept_seconds: number;
  cut_seconds: number;
  width: number;
  height: number;
}
