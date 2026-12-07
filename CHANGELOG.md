# Changelog

All notable changes to TextBased are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

First public snapshot. Everything below shipped during private development
under the working name CleanCut (renamed to TextBased in ADR 0013).

### Added
- Import MP4/MOV (up to 2 hours) and transcribe on-device with WhisperX,
  word-level timestamps, language auto-detect / English / Hindi. Uses the
  standard Whisper `medium` model; accuracy on Indian English is not yet
  measured, and Hindi is not yet validated on real recordings.
- Edit by transcript: select words and delete to cut, keyboard editing,
  undo/redo, find and replace (text only).
- Verbal-tic detection with review modal; English plus Hindi/Hinglish lists
  (the Hindi/Hinglish lists are not yet validated on real recordings).
- Background-noise reduction (FFmpeg afftdn) with progress, cancel, and A/B
  compare.
- Captions: four styles, live preview, burn-in or SRT sidecar.
- Chapter markers generated from natural pauses in the kept speech.
- Export to H.264/AAC MP4 with quality presets, sample-accurate audio cuts,
  cancellable with no partial files.
- Recent-projects list with poster-frame thumbnails and automatic migration
  of pre-rename data directories.
- Dark theme refresh (graphite surfaces, softer lime) and a light theme that
  follows the OS setting (ADR 0014).
- App icon.

### Security
- The sidecar accepts requests only from the app's own UI. Requests with a
  foreign `Origin` or a non-loopback `Host` are refused, so a web page open
  in a browser on the same machine cannot read projects or start exports.

### Fixed
- Export can no longer replace the source video through a differently-cased
  name or a hardlink.
- Export no longer overwrites or deletes an unrelated `.srt` that happens to
  share the output name.
- Cancelling a transcription in its first moments no longer risks
  terminating the sidecar itself.
- Transcription and FFmpeg jobs no longer keep running after the app quits,
  and a quit mid-export leaves no partial file behind.
- Export scratch files are removed on every failure path.
- Burned-in captions refuse text they cannot draw (Devanagari and other
  non-Latin scripts) with an explanation instead of rendering empty boxes;
  SRT export is unaffected.
