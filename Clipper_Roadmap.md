# Clipper Roadmap: Design Document

Handoff document for any AI or developer working on Clipper. Read sections 0 to 3 and the work
package you were asked for. Starting point: version 2.5.0 (all packages of the earlier design
document are done). The WP numbers here are a new series.

## 0. How to work

- The owner asks for one work package at a time ("do WP3"). Do only that one.
- The owner gives a zip of the latest code. Read the real code before changing it; do not trust
  this document over the code.
- Return the changed files as a zip with repo-relative paths, then update Status (section 5).
- Every change has tests. `python -m pytest -q` passes and exits 0, `ruff check` is clean.
- Bump `VERSION` in `clipper/sysutil.py` (next minor version per package) and add a
  `CHANGELOG.md` entry.
- When describing manual edits, name the file, function and exact text to replace.

## 1. Product direction

Clipper is a desktop app (Windows and Linux): paste a link, it picks the moments, captions them
and renders short clips. The automatic picking is the point. The editor should be complete enough
that a clip can be finished inside Clipper without another program.

## 2. Rules for all packages

- `pipeline.py` has no UI code. New logic goes into pure, testable functions.
- No new required Python dependencies. Video and audio work uses ffmpeg and libass.
  One proposed exception: the title card and color emojis are drawn to a PNG with Qt (already a
  dependency), because libass does not draw color emojis reliably.
- Features run on the user's computer. No paid or online service is required.
- What the draft and editor preview show must match the final render. Anything that changes the
  draft picture is added to `DRAFT_KEYS`.
- Everything drawn scales with output height.
- Edits are non-destructive and can be undone. The source video is never changed.
- Old `settings.json` files keep loading. Renamed settings get a migration.
- Never copy another product's assets, names, wording or code. Bundle only material whose license
  allows it.

## 3. Out of scope (decided by the owner)

Two-speaker layout, a separate B-roll feature (the editor's layers cover it), manually adding a
clip the picker missed, posting or scheduling to TikTok or Instagram, any change to the existing
YouTube upload, export to Premiere or DaVinci, and an installer.

## 4. Work packages

Listed in the recommended order.

| WP | What | Needs |
|---|---|---|
| WP1 | In-app updater | none |
| WP2 | Setup page redesign | none |
| WP3 | Project files and library | none |
| WP4 | Title card layout | none |
| WP5 | Editor core: trim, split, undo, shortcuts | WP3 |
| WP6 | Transcript panel and edit by transcript | WP5 |
| WP7 | Remove filler words and long pauses | WP6 |
| WP8 | Audio cleanup and swear word censoring | WP6 |
| WP9 | Captions on the timeline, keyword highlights, emojis | WP4, WP6 |
| WP10 | Layers: video, picture, music and sound | WP5 |
| WP11 | Transitions and effects | WP10 |
| WP12 | Brand templates: logo, intro, outro | WP4, WP10 |
| WP13 | Translated captions | WP9 |
| WP14 | Score breakdown | none |
| WP15 | Batch queue | WP3 |

### WP1: In-app updater
Releases are PyInstaller one-file builds published by `.github/workflows/build.yaml` on `v*` tags.

- New `clipper/update.py`: read the latest GitHub release, compare versions, pick the asset that
  matches what is running (`Clipper.exe`, `Clipper-windowed.exe` or the Linux binary).
- An "Update" button showing current and latest version, release notes and a progress bar. A
  quiet check at startup only shows a notice; it never installs by itself.
- Download to a temporary file and verify its SHA-256 against the release asset's digest. On
  Windows rename the running exe, move the new one into place, restart, and delete the old one on
  the next start. Restore the old one if anything fails.
- Do not update while a job is running. When run from source, show the release page instead.
- Settings, cache and output folders are not touched.
- Needs from the owner: the GitHub repository name, and confirmation that releases are public.

**Done when:** an older build updates itself to a newer release and restarts; a failed or
cancelled download leaves the old app working.

### WP2: Setup page redesign

- One list of components, each with a status (ready, missing, outdated, optional), its purpose
  and its size where known.
- "Install everything needed" installs missing required parts in the right order. Optional parts
  (GPU libraries, OpenCV, Ollama and models) are ticked separately.
- A progress bar and short message per item, full log folded away. Cancel and per-item Retry.
- Errors say what to do next. Status refreshes without restarting; say so when a restart is
  unavoidable.
- A first-run panel appears when a required part is missing.
- Keep the installer logic in `setup.py`; change how it reports progress and how it is shown.

**Done when:** a clean Windows machine reaches a working first clip from this page alone.

### WP3: Project files and library

- Each job saves a project file: source, transcript, clips with all edits, and the settings used.
  It is versioned, written atomically, and autosaved.
- A Library page lists past jobs with a thumbnail, date and clip count: open, delete.
- Cache pruning and "Clear cache" never delete a saved project; a missing source video can be
  downloaded again or located by hand.

**Done when:** close the app, reopen a job, and every edit is still there and renders the same.

### WP4: Title card layout
The look: speaker on top, a white card with a punchline, content at the bottom.

```
+------------------+
|     SPEAKER      |
+------------------+
|  THE PUNCHLINE   |  <- white card
+------------------+
|     CONTENT      |
+------------------+
```

- Works with split screen (card between the two panels). Without split screen it sits over the
  video at a chosen height.
- The text comes from the picker's `hook`, written by the local AI, with a simple fallback from
  the transcript. It is editable in the review window and on the preview.
- Controls: on/off, height, position, font, text size and colors, card color, rounded corners.
  Long text wraps and shrinks to fit. Emojis and highlighted words are allowed.
- Captions move so they never cover the card.
- Shown for the whole clip by default, with editable start and end.

**Done when:** draft, editor and final render show the same card.

### WP5: Editor core

- Trim handles for the clip's start and end (can extend into the source), and split at the
  playhead. This changes the storage format from removed ranges to what these need; keep old
  `cuts` loading.
- Undo and redo for every edit, not only cuts.
- Zoomable timeline, snapping to words, frame stepping, audio waveform.
- A shortcut list opened from the editor.

**Done when:** every action can be undone and redone, and preview matches export.

### WP6: Transcript panel and edit by transcript

- A transcript beside the preview, following playback; click a word to jump there.
- Select words and delete: that time is cut. Removed words stay visible, struck through, and can
  be restored. Fixing a spelling changes the caption only.
- Always request word timestamps, whatever the caption style, and refresh old caches that lack
  them.
- Cuts get a very short audio fade so they do not click.

**Done when:** text and timeline always show the same cuts.

### WP7: Remove filler words and long pauses

- "Clean up speech" finds filler words and pauses longer than a chosen length (keeping a small
  gap), shows them in a list, and applies the ticked ones as normal cuts.
- Unambiguous fillers ("um", "uh", "er") are ticked. Words that are often meaningful ("like",
  "so", "well") are listed unticked. Include Hindi and Hinglish fillers; the list is editable.
- Whisper often leaves "um" and "uh" out of its transcript. Test this first on real speech, and
  use a transcription prompt or audio gaps to catch what the text misses.

**Done when:** one click tightens a clip without cutting words in half, and one undo reverts it.

### WP8: Audio cleanup and censoring

- Cleanup, per clip and as a default: noise reduction and voice leveling with built-in ffmpeg
  filters, three strengths, with a before and after listen.
- Censoring: editable word lists (English, Hindi, Hinglish); choose bleep or mute; mask the word
  in captions, titles, descriptions and the title card. Single words can be toggled.

**Done when:** the censored word is inaudible and masked in every export.

### WP9: Captions on the timeline, highlights and emojis

- Caption blocks on the timeline: edit text, split, merge and drag timing.
- Mark any word to highlight it in a chosen color.
- Emojis on a caption or placed freely, chosen from a picker; optional AI suggestions that the
  user accepts one by one. Off by default.

**Done when:** works with all 9 caption styles, and emojis export in color.

### WP10: Layers

- Several tracks: main video, added videos and pictures, text, music, sound effects.
- Import the user's own files. Move, resize, crop, fade, set volume, trim and reorder layers.
  A layer can cover the whole frame, which serves as B-roll.
- Music loops or trims to length and lowers itself under speech (ducking).

**Done when:** a clip with an added video, picture, music and text exports as previewed.

### WP11: Transitions and effects

- Transitions at cuts and between layers: fade, dip to black, slide, zoom.
- Effects added by hand: punch-in zoom, speed change, blur, brightness, contrast, color presets,
  freeze frame. Nothing is applied automatically.
- Check `Pipeline.has_filter` and hide what this ffmpeg build cannot do.

**Done when:** each one previews and exports, and audio stays in sync after speed changes.

### WP12: Brand templates

- A template saves caption style, font, colors, title card, watermark, logo (position, size,
  opacity), intro and outro.
- Create, duplicate, rename, delete, pick a default, apply to one or all clips.
- Intro and outro are matched to the output size, frame rate and audio.

**Done when:** applying a template changes the drafts, and intro and outro appear in the export.

### WP13: Translated captions

- Caption language: as spoken, or a chosen language (start with English from Hindi speech).
- Translate phrase by phrase with the local Ollama model, keeping the original timing. Without
  Ollama, offer Whisper's translate task (English only; check the chosen model supports it).
- Translated lines are editable. Word-by-word styles spread timing across the phrase, since
  translated words do not line up with the speech.

**Done when:** a Hindi clip renders with readable, editable, well-timed English captions.

### WP14: Score breakdown

- In the review window and library, show each clip's total score, its ratings (hook, pacing and
  so on) and the reasons, using the `ratings` and `why` fields the picker already produces.
- Say when the AI was not used and the score comes from audio and transcript only.
- Display only; picking does not change.

**Done when:** every picked clip explains its score.

### WP15: Batch queue

- Add several links or files; they run one after another using the current settings.
- Each job becomes a project (WP3) and waits for review later instead of blocking the queue.
- Reorder, remove, cancel one or all; one failure does not stop the rest.

**Done when:** three links can be left running and reviewed afterwards.

## 5. Status

WP1: done in 2.6.0, Windows update confirmed on a real release. WP2: done in 2.7.0 (still to be tried on a clean Windows machine). WP3 to WP15: not started.
