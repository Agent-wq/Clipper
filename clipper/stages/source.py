"""Getting the video and its transcript."""
import os
import re
import tempfile
from clipper.moments import HINGLISH_PROMPT, hinglish_text, is_hinglish
from clipper.setup import av_mismatch_help, ensure_av_compat, is_av_mismatch, ytdlp_cmd
from clipper.stages.common import Cancelled
from clipper.sysutil import WIN, split_args, which
from pathlib import Path

class SourceStage:
    """Getting the video and its transcript."""

    @staticmethod
    def find_video(work):
        v = [p for p in work.glob("video.*") if p.stem == "video" and p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]  # not video.f137.mp4 or video.temp.mp4, which an interrupted download leaves
        return v[0] if v else None

    def cached_video(self, work):
        """The earlier download, or None. One that can't be read is deleted, so it is downloaded again."""
        video = self.find_video(work)
        if not video or not which("ffprobe"): return video
        try: self.duration(video); return video
        except RuntimeError:
            self.log("The earlier download is damaged, so it is downloaded again.")
            for f in work.glob("video.*"): f.unlink(missing_ok=True)
            return None

    def download(self, work):
        c, h = self.c, self.c["max_height"]
        if not c["use_cache"]:  # otherwise yt-dlp carries on from what an interrupted download left
            for f in work.glob("video.*"): f.unlink()
        cmd = (ytdlp_cmd() or ["yt-dlp"]) + ["--newline", "--no-playlist", "--write-info-json", "-f", f"bv*[height<={h}]+ba/b[height<={h}]/b",
               "--merge-output-format", "mp4", "--concurrent-fragments", "4", "-o", "video.%(ext)s"]
        ff, fp = which("ffmpeg"), which("ffprobe")  # tell yt-dlp exactly where ffmpeg is, so merging never depends on PATH
        if ff and fp and Path(ff).parent == Path(fp).parent: cmd += ["--ffmpeg-location", str(Path(ff).parent)]
        if c["cookies_browser"] != "none": cmd += ["--cookies-from-browser", c["cookies_browser"]]
        cmd += split_args(c["ytdlp_extra"]) + [self.src]
        n, parts = [0], [2]
        def on(line):
            # Count merged streams ("Downloading 1 format(s): 137+140") so a single-file
            # download fills the whole bar instead of stopping at half of it.
            f = re.search(r"format\(s\):\s*([\w.+=/-]+)", line)
            if f: parts[0] = f.group(1).count("+") + 1
            if "Destination:" in line: n[0] += 1
            m = re.search(r"\[download\]\s+([\d.]+)%", line)
            if m: self.prog(min(1, (max(n[0], 1) - 1 + float(m.group(1)) / 100) / parts[0]), f"{m.group(1)}%")
            elif "ERROR" in line: self.log(line)
        rc, out = self.run(cmd, cwd=work, on_line=on)
        v = self.find_video(work)
        if rc != 0 or not v: raise RuntimeError("Download failed:\n" + "\n".join(out[-4:]))
        return v

    def audio(self, video):
        """Extract a temporary mono 16 kHz WAV; avoid holding long audio in RAM."""
        self.check()
        ffmpeg = which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not installed or not on PATH. Open the Setup page to install it, then try again.")
        fd, audio_path = tempfile.mkstemp(prefix="clipper_audio_", suffix=".wav")
        os.close(fd)
        try:
            rc, lines = self.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", audio_path])
            if rc != 0 or not Path(audio_path).is_file() or Path(audio_path).stat().st_size <= 44:
                raise RuntimeError("Couldn't extract audio from the video: " + " | ".join(lines[-3:]))
            return audio_path
        except Cancelled:
            Path(audio_path).unlink(missing_ok=True); raise
        except Exception as e:
            try: os.unlink(audio_path)
            except OSError: pass
            raise RuntimeError(f"Could not extract audio from the video: {e}") from e

    def transcribe(self, audio, total):
        from faster_whisper import WhisperModel
        import ctranslate2
        c = self.c
        # Decode the audio once, before any model is loaded. Reading the audio does not depend on the GPU, CPU or compute type,
        # so a failure here can never be fixed by the fallbacks below. Fail once with a clear message instead.
        try:
            from faster_whisper import decode_audio
            if ensure_av_compat(): self.log("PyAV 19 or newer found: working around the option it removed (Setup > PyAV can switch to a matching version).")
            self.emit("prog", self.i, None, "Reading audio")
            wave = decode_audio(str(audio), sampling_rate=16000)
        except Cancelled: raise
        except Exception as e:
            if is_av_mismatch(e): raise RuntimeError(av_mismatch_help()) from e
            raise RuntimeError(f"Whisper could not read the audio: {e}") from e
        gpu = c["device"] == "cuda" or (c["device"] == "auto" and ctranslate2.get_cuda_device_count() > 0)
        # CPU compute types to try in order: int8 (fastest) -> int8_float32 (compat) -> float32 (safest).
        # Fall back through compatible CPU compute types if the installed CTranslate2 build rejects one.
        cpu_types = ["int8", "int8_float32", "float32"]
        last_err = None
        for use_gpu in ([True, False] if gpu else [False]):
            if use_gpu:
                attempts = [("float16", "GPU")]
            else:
                attempts = [(ct, "CPU") for ct in cpu_types]
            for compute_type, label in attempts:
                try:
                    self.log(f"Loading Whisper '{c['whisper_model']}' on {label} (compute_type={compute_type}; first use downloads it)...")
                    self.emit("prog", self.i, None, "Loading model")
                    cpu_threads = max(1, min(8, (os.cpu_count() or 4) - 1))
                    model = WhisperModel(
                        c["whisper_model"], device="cuda" if use_gpu else "cpu",
                        compute_type=compute_type, cpu_threads=cpu_threads, num_workers=1)
                    hing = is_hinglish(c["language"])
                    it, info = model.transcribe(wave, language="hi" if hing else (c["language"] or None), initial_prompt=HINGLISH_PROMPT if hing else None,
                    beam_size=c["beam_size"], vad_filter=c["vad_filter"], word_timestamps=True)  # always: saved projects and later editing need them
                    segs = []
                    for s in it:
                        self.check()
                        seg = {"start": s.start, "end": s.end, "text": hinglish_text(s.text.strip(), sentence=True) if hing else s.text.strip()}
                        seg["words"] = [{"start": w.start, "end": w.end, "word": hinglish_text(w.word) if hing else w.word} for w in (s.words or [])]
                        segs.append(seg)
                        self.prog(min(s.end / total, 1), f"{s.end / 60:.1f} of {total / 60:.1f} min")
                    return segs
                except Cancelled: raise
                except Exception as e:
                    if is_av_mismatch(e): raise RuntimeError(av_mismatch_help()) from e
                    last_err = e
                    if use_gpu:
                        self.log(f"GPU failed ({e}). Falling back to the CPU.")
                        break  # break inner loop, outer loop continues to CPU
                    else:
                        # On CPU, try the next compute_type before giving up.
                        if compute_type != cpu_types[-1]:
                            self.log(f"CPU with {compute_type} failed ({e}). Trying next mode...")
                        # If this was the last attempt, just let the loop end;
                        # the clear error message below will be shown.
        # If we get here, every attempt failed. Show a clear, actionable message.
        if last_err:
            raise RuntimeError(
                f"Whisper could not run. Last error: {last_err}\n"
                "Common fixes:\n"
                "  - If you have an NVIDIA GPU: install the CUDA 12 libraries from the Setup page (nvidia-cublas-cu12, nvidia-cudnn-cu12), then restart Clipper.\n"
                "  - If you don't have an NVIDIA GPU: go to the Transcribe settings page and set 'Run Whisper on' to 'cpu' (not 'auto').\n"
                "  - If you still get 'mkl_malloc: failed to allocate memory', close other apps to free RAM, or use a smaller Whisper model (tiny or base)."
                + ("\n  - If the error mentions a missing DLL: install the Microsoft Visual C++ Redistributable (winget install -e --id Microsoft.VCRedist.2015+.x64), then restart Clipper." if WIN else "")
            ) from last_err
        return []
