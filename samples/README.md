# TextBased — Test Samples

This directory holds video and audio files used for local development and QA. Everything in here is **gitignored** except this README — actual media files never get committed, so the repo stays small and we don't accidentally ship anyone's footage.

## Filename convention

Use a flat, numbered pattern so test scripts can iterate:

- `test-1.mp4`, `test-2.mp4`, ... — talking-head footage for F1–F6. `test-1.mp4` is the one the Playwright end-to-end suite looks for.
- `test-clip.wav` — auto-generated synthetic clip for the WhisperX verify script (see [`docs/setup.md`](../docs/setup.md#whisperx-install))

If you have a clip you want to keep across local resets, give it a clearly named prefix like `keep-podcast-intro.mp4` so it's obvious it's deliberate.

## Recommended sample specs

For meaningful F1–F6 testing:

| Attribute | Target |
|---|---|
| Duration | 30–90 seconds (long enough for real speech patterns, short enough to iterate fast) |
| Resolution | 1080p (1920×1080) preferred — matches the default export target |
| Audio | Natural speech in a normal room (not a studio). Room tone, occasional mic noise, natural pauses are good — they're what noise reduction (F4) is built to clean up. |
| Accent | Indian English — this is the primary user persona, and transcription accuracy on it has not been measured yet |
| Content | Should include 2–3 real verbal tics ("actually", "basically", "you know"; plain "um" and "uh" don't count, because the speech model leaves them out of the transcript) and at least one moment worth cutting (a flubbed sentence, long pause, or tangent) so F2/F3 have something to bite on |
| Speakers | One — multi-speaker / diarization is explicitly out of scope for v1 |

The fastest way to get a usable sample: record yourself on your phone or webcam for 60 seconds, talking through how you'd intro a video on a topic you care about. Don't rehearse — natural fillers and reflows are exactly what we want to test against.

## Where to get public samples

For most development you'll just record your own (see above). But if you need extra footage — say, for testing a non-native Indian accent, or to validate against speech you didn't speak yourself — these are reliable Creative-Commons sources.

### Mozilla Common Voice (audio-only, CC0)

The cleanest option for audio-only test data. Mozilla's [Common Voice](https://commonvoice.mozilla.org/en/datasets) dataset is multilingual community-contributed speech under a CC0 (public domain) license. Indian English speakers are well-represented under the English (en) and Hindi (hi) locales.

1. Visit https://commonvoice.mozilla.org/en/datasets
2. Pick "Common Voice Corpus" (latest version), language "English"
3. Download the dataset archive (it's large — several GB; you can also grab the smaller "Delta Segment" releases for incremental data)
4. Inside, `clips/*.mp3` contains the audio; `*.tsv` files have the transcripts and speaker metadata including accent (`en_in` for Indian English)
5. Pick a clip with `accents=indian` or similar, convert to a video container if you need one (`.mp3` → mux into mp4 with a black frame):

```bash
ffmpeg -loop 1 -i black.png -i clip.mp3 -c:v libx264 -tune stillimage -c:a aac \
  -b:a 192k -pix_fmt yuv420p -shortest samples/test-2.mp4
```

This gives you a video file (for testing the F1 video-import path) wrapping verified Indian English audio.

### YouTube CC-licensed video

YouTube has a Creative Commons filter that hides Standard-License videos from results, leaving only CC-BY (reuse permitted with attribution):

1. Search YouTube for what you want, e.g. "indian english tech tutorial"
2. Click **Filters** on the results page → under **Features**, check **Creative Commons**
3. Open a result → scroll the description to confirm the "License: Creative Commons Attribution license (reuse allowed)" label is present (the filter is imperfect; verify per-video)
4. Copy the URL and download with yt-dlp:

```bash
pip install yt-dlp
yt-dlp -f "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/mp4" \
  --output "samples/test-%(autonumber)s.%(ext)s" \
  "<youtube-url-with-cc-license>"
```

Always re-confirm the CC license on each video's page before using — uploaders can change their license retroactively, and the search filter can lag behind.

### Synthetic via macOS `say`

Useful for testing the pipeline mechanics (does the file get loaded, does transcription complete) but **not** for validating accuracy on real Indian English. The system voice is American.

```bash
say -v Samantha \
  "Today I want to show you how to edit a video quickly. Um, the first step is to import your footage. Let me demonstrate this right now." \
  -o /tmp/clip.aiff
ffmpeg -i /tmp/clip.aiff -ac 1 -ar 16000 samples/test-clip.wav
```

This is what `sidecar/cli/verify_whisperx.py` uses as its baseline clip — speed-and-correctness sanity, not accent validation.

## Model weight cache (not in this directory)

WhisperX downloads the Whisper medium model (about 1.4 GB) and an English alignment model (about 360 MB) on first run, and a Hindi alignment model (about 1.2 GB) the first time you transcribe Hindi. They live outside the repo at:

```
~/.cache/huggingface/    (whisperx / faster-whisper / transformers models)
~/.cache/torch/          (English alignment model)
~/.cache/whisper/        (original Whisper, if any code path triggers it)
```

Delete those caches to free disk space — they'll re-download on next transcription.
