# Changelog

## Unreleased

## 2.16.0
- Added (WP7): "Clean up speech" in the clip editor lists filler words (English, Hindi and Hinglish, editable) and long pauses,
  and removes the ticked ones as normal cuts, without cutting into the words that stay

## 2.15.0
- Added (WP6): a transcript in the clip editor that follows playback. Click a word to jump, delete words to cut them,
  restore them, or double-click to fix a caption's spelling
- Changed: cuts get a very short audio fade, so they don't click

## 2.14.0
- Added (WP5): trim handles that can also lengthen a clip, split at the playhead, undo and redo for every edit, timeline zoom,
  snapping to words, frame stepping and a sound waveform
- Added: a list of keyboard shortcuts (F1, or ? in the editor)

## 2.13.1
-Testing
## 2.13.0
- Added: when a new version is out, a window offers it as the app starts: "Update and restart", or "Later"
- Changed (inside only): the two largest modules are split into smaller ones; more tests, and a coverage report in CI

## 2.12.0
- Fixed: "Max download quality" went back to 1080p every time the app was restarted
- Added (WP14): every clip explains its score, in the review window and the Library, and says when the AI was not used
- Added: Undo in the review window (Ctrl+Z)
- Added: "Pick moments only" (the arrow beside Make clips) saves the picks without rendering them
- Added: choose a clip's cover frame in the review window
- Added: save your settings as your own presets
- Added: finished clips appear on the Progress page, to play, find, edit, or run the video again

## 2.11.0
- Added (WP3): every job is saved as a project, with the transcript, clips, edits and settings. A new Library page reopens or deletes them
- Added: review edits are saved as you make them. A moved video can be located again, and a linked one is downloaded again if its cache is gone
- Changed: transcripts always keep word timestamps, so earlier cached transcripts are made again once
- Added: each job writes a log file (the last 10 are kept); log lines show the time, can be saved, and "Saved" lines open the folder
- Added: the manifest says which version made it

## 2.10.0
- Fixed: with the "Classic" caption style, the "middle" and "top" positions put the text at the left edge
- Added: errors open a pop-up with a button to the page that can fix them; "No speech found" says what to check
- Added: the window remembers its size and position, and a Recent button lists your last videos
- Added: the link field has a clear button, a Paste button when a link is on the clipboard, and says when an entry isn't a link or file
- Added: the review table has thumbnails, colored scores, sorting by any column, Select all and Select none
- Added: the Caption style list shows a picture of each style
- Changed: striped table rows, right-aligned numbers, buttons react when pressed, Quick preset resets after use
- Changed: after first-run setup Clipper takes you to the Progress page; the window now fits small laptop screens

## 2.9.0
- Added: an app icon, on the window, the taskbar and the Windows .exe files
- Fixed: a damaged earlier download is detected and downloaded again
- Fixed: on Linux, Cancel now also stops the programs started by the one being cancelled
- Fixed: the window no longer freezes while the region picker and the editor read a frame
- Fixed: a settings.json that isn't an object no longer stops the app from starting
- Fixed: a leftover duplicate handler on the Setup page, and the search highlight's leftover name
- Faster: GPU encoders are tested once per session, downloads fetch 4 fragments at a time, and long ffmpeg output is no longer all kept in memory
- Added: tests and lint run on every push and pull request, and the README covers Windows and Linux

## 2.8.0
- Fixed: after a cancelled or interrupted download, the next run could use a half-finished file (for example one without sound). Only the finished download is reused now, and the download carries on where it stopped
- Fixed: cancelling while the audio was being read showed "Something went wrong" instead of "Cancelled"
- Fixed: cancelling a render left a broken .mp4 in the output folder
- Fixed: when every clip failed to render, the job still said "Done"
- Fixed: a run that found no speech saved that result, so trying again said the same without listening again
- Faster: drafts and renders no longer rescan the PATH or ask ffmpeg for its filter list before every step
- Added: links pasted without https:// work, and a link can be dragged in as text
- Changed: the review window shows times as m:ss, marks chosen clips with a tick, and Space toggles a clip
- Changed: "Clear cache" says how much it will delete; the finished message says how long the job took
- Changed: matching horizontal scroll bars and tooltips, and greyed-out checkboxes now look greyed out

## 2.7.0
- Changed (WP2): the Setup page is now one list of components, each marked Ready, Missing, Outdated or Optional, with what it is for and roughly how big it is
- Added: "Install everything needed" installs the required parts in order; optional parts are ticked separately, including the speech model and the AI model
- Added: a progress bar and message per component, Cancel, Retry, and a plain next step when something fails. The full log is folded away
- Added: a first-run panel when a required part is missing (replaces the pop-up question)
## 2.6.1
testing the updater on windows
## 2.6.0
- Added (WP1): an "Update" button. It shows your version, the latest release and its notes, downloads the new build, verifies it and restarts Clipper. At startup it only shows a notice, and never installs by itself
- Added: when run from source, the Update window links to the release page instead

## 2.5.0
- Added (WP11): AMD (AMF) and Intel (QuickSync) GPU encoders next to NVIDIA (NVENC). "auto" uses the first one that works and falls back to the CPU
- Added (WP11): a "Frame rate" setting (source, 24, 30, 60), and the output width hint now says how to get 4K

## 2.4.0
- Added (WP6): "Caption style" now offers 9 looks: Classic, Highlight, Impact, One word, Pop, Sweep, Boxed, Minimal and Glow. Highlight is the old animated look, Classic the old plain one
- Changed: outline, bold and ALL CAPS now come from the caption style, so their separate settings are gone. Highlight and text colors are empty by default and only override the style when filled in
- Fixed: without PySide6-Addons, Play in the editor opened a separate ffplay window that played only 8 seconds. The clip now plays inside the preview, with sound, and skips removed parts
- Fixed: if Qt's video player fails on a clip, the editor switches to the built-in player

## 2.3.1
- Added (WP5): an Editor tab. While you review clips, "Edit clip" opens the clip there, with "Apply to clip" and "Back to review"
- Added (WP5): open or drop any video in the Editor tab, cut it, add text and pictures, and export it at its own size
- Added: the "Show the Editor tab" setting; turning it off brings back the small editor window
- Changed: the review window no longer blocks the main window while the Editor tab is on
- Checked (WP4): the final render applies cuts, overlays and rebuilt captions from the original video, and reuses the draft's face tracking

## 2.3.0
- Changed (WP3): the editor works on the draft of the short, in its final shape. Text and images are dragged directly on the video, the timeline covers just the clip, and "Edit clip" replaces both "Cuts and overlays" and the ffplay Preview button
- Changed (WP3): drafts are re-rendered automatically when a clip's start, end or caption text changes
- Fixed: changing a clip's time and then typing the old value back was ignored
- Added (WP2): a "Draft clips" step makes a small preview of every clip in its final shape before review; Preview plays it and re-renders it after changes
- Changed (WP1b): "How to pick moments" replaces the two AI/smart picker switches; clearer creator-credit labels; face tracking and split screen disable each other; cover images moved to Output; the review window shows a summary of cuts and overlays
- Bumped VERSION to 2.3.0 and implemented WP1a (removed AI editing, merged captions, etc.)
- Removed: AI auto-edit (zooms, pans, hook and keyword pop-ups, sound effects, progress bar and the "Plan edits" step)
- Changed: animated captions are now the "Caption style" setting on the Captions page, with the font, highlight color and ALL CAPS moved there

## 2.2.2
-Added: A very basic editing interface for the clips
-Fixes: Minor fixes

## 2.2.1
-Fixed: Minor Fixes
-Changes: further UI and UX improvements

## 2.2.0
- Changed: new Qt interface (black theme, orange accent) replaces the Tkinter one
- Removed: Tkinter dependency
- Changed: Linux needs the xcb-cursor library (Arch: `xcb-util-cursor`)

## 2.1.0
- Added: Drop down menu to select fonts which are installed on the system
- Changed: Instead of black bars in face cam it is now blur
- Misc: Bunch of other changes and fixes

## 2.0.1
- Added: Working face tracking is added split needs to be turned off for it to work and face tracking needs to be turned on

## 2.0.0
- Added: Face tracking is added split needs to be turned off for it to work and face tracking needs to be turned on(Doesn't work yet)

## 1.2.0
- Changed: Now user is able to upload clips anytime and seperately by selecting which clips to upload

## 1.1.1
- Internal: removed unused imports, added unit tests and lint checks to the build
- Changed: program lookup no longer re-reads the PATH before every command

## 1.1.0
- Added: old cached downloads and transcripts are removed automatically after 14 days unused (setting: "Delete cached videos unused for", 0 turns it off)

## 1.0.1
- Fixed: ffmpeg capability checks no longer time out after 6 s on Linux
- Fixed: the GPU encoder is tested once per job instead of failing once per clip
- Changed: Escape now asks before cancelling a running job
- Removed: duplicate command-line handling and duplicate imports
- Build: pinned dependency versions, GitHub Release created from version tags

## 1.0.0
- Baseline
