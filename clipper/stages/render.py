"""ffmpeg filters, encoders, rendering and export."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from clipper.edit import (ENCODER_NAMES, HW_ENCODERS, LOUDNORM, SSA_ALIGN, build_caption_ass, build_overlay_ass, cap_place,
    caption_chunks, clip_words_edited, encoder_order, fit_filter, fps_args, pix_fmt, resolve_caption,
    split_filter)
from clipper.moments import (build_wm_ass, camera_x, exclude_cam, face_path, layout_sizes, post_text, region_px,
    track_crop, track_width, youtube_fields)
from clipper.settings import fmt_t, needs_words, output_stem, srt_t
from clipper.setup import sh
from clipper.stages.common import Cancelled
from clipper.stages.drafts import DRAFT_WIDTH
from clipper.sysutil import proc_kw, split_args, which
from clipper.timeline import (clean_overlays, clip_keep, cut_graph, edited_length, keep_from_cuts, map_words, output_time,
    overlay_spans)
from pathlib import Path

class RenderStage:
    """ffmpeg filters, encoders, rendering and export."""

    # rendering
    def fit_expr(self, W, H, c=None): return fit_filter(c or self.c, W, H)

    def split_expr(self, W, H, pre, lay, c=None): return split_filter(c or self.c, W, H, pre, lay)

    def vf(self, W, H, sub, pre="", ass=None, wm=None, layout=None, track=False, ov=None, c=None):
        c = c or self.c  # drafts pass a copy of the settings scaled to their size
        if layout: fit = self.split_expr(W, H, pre, layout, c)
        else: 
            fit = f"scale={W}:{H},setsar=1" if track else self.fit_expr(W, H, c)  # when tracking, `pre` already cuts the right shape
            if pre: fit = pre + "," + fit
        if sub:
            p = resolve_caption(c); h = p["color"]
            al, mv = cap_place(c, H, layout)
            font = re.sub(r"[,'\r\n]", " ", str(c["cap_font"])).strip() or "Arial"
            fit += (f",subtitles={sub}:force_style='FontName={font},FontSize={c['cap_size']},Alignment={SSA_ALIGN[al]},Outline={p['outline']:g},"
                    f"Bold={int(p['bold'])},MarginV={mv:.0f},PrimaryColour=&H00{h[4:6]}{h[2:4]}{h[0:2]}'")
        if ass: fit += ",ass=" + ass
        if ov: fit += ",ass=" + ov
        if wm: fit += ",ass=" + wm
        return fit

    # auto-edit: ffmpeg pieces
    _filters = {}  # ffmpeg path -> its filter list, so drafts don't ask again every time

    @staticmethod
    def has_filter(name):
        exe = which("ffmpeg")
        listed = RenderStage._filters.get(exe)
        if listed is None:
            listed = sh(["ffmpeg", "-hide_banner", "-filters"], timeout=20)[1]
            if exe and listed: RenderStage._filters[exe] = listed
        return re.search(r"^\s*\S+\s+%s\s" % re.escape(name), listed, re.M) is not None

    @staticmethod
    def has_audio(path):
        ffprobe = which("ffprobe")
        if not ffprobe: return True
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                               capture_output=True, timeout=20, **proc_kw())
            return bool(r.stdout.strip())
        except (subprocess.SubprocessError, OSError): return True

    @staticmethod
    def dims(path):
        """(width, height) of the video as ffmpeg sees it, honouring phone rotation; None when unreadable."""
        ffprobe = which("ffprobe")
        if not ffprobe: return None
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation:stream_tags=rotate",
                                "-of", "json", str(path)], capture_output=True, timeout=20, **proc_kw())
            s = json.loads(r.stdout)["streams"][0]
            w, h, rot = int(s["width"]), int(s["height"]), 0
            for sd in s.get("side_data_list") or []:
                if "rotation" in sd: rot = int(float(sd["rotation"]))
            rot = rot or int(float((s.get("tags") or {}).get("rotate", 0)))
            return (h, w) if abs(rot) % 180 == 90 else (w, h)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, IndexError, TypeError): return None

    def face_samples(self, video, a, length, sd, fps=2.0, w=480, debug=None):
        """Where the main face is, every 1/fps second of the clip: (time, centre as a fraction of the picture width), or None when no face was seen.
        Looks at a small grey copy of the video, so it is fast and uses no GPU. debug: a list that receives (grey picture, face box or None) per frame."""
        import cv2, numpy as np
        if not hasattr(cv2, "CascadeClassifier"): raise RuntimeError("This OpenCV has no face detector (OpenCV 5 removed it). Install opencv-python-headless<5")
        h = max(2, round(w * sd[1] / sd[0] / 2) * 2)
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if cascade.empty(): raise RuntimeError("OpenCV's face model couldn't be loaded")
        kw = {k: v for k, v in proc_kw().items() if k not in ("encoding", "errors")}  # raw bytes, not text
        p = self.proc = subprocess.Popen([which("ffmpeg") or "ffmpeg", "-v", "error", "-ss", str(a), "-t", str(length), "-i", str(video),
                                          "-vf", f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
        data = p.stdout.read(); p.wait(); self.proc = None; self.check()
        n = len(data) // (w * h)
        if n < 2: raise RuntimeError("couldn't read pictures from the video")
        frames = np.frombuffer(data, np.uint8)[:n * w * h].reshape(n, h, w)
        out, prev = [], None
        for k in range(n):
            self.check()
            faces = cascade.detectMultiScale(cv2.equalizeHist(frames[k]), 1.1, 5, minSize=(w // 24, w // 24))
            cx, box = None, None
            if len(faces):  # the biggest face, preferring the one near where the face was last seen
                r = max(faces, key=lambda r: r[2] * r[3] / (0.2 + (abs((r[0] + r[2] / 2) / w - prev) if prev is not None else 0)))
                cx = (r[0] + r[2] / 2) / w; prev = cx; box = tuple(int(v) for v in r)
            out.append((k / fps, cx))
            if debug is not None: debug.append((frames[k], box))
        return out

    def face_debug_video(self, shots, path, sw, cw, fps, out_file):
        """Saves what the face tracker saw: green box = the face it found, blue box = the part of the picture that is kept (when there is a path)."""
        import cv2
        tmp = Path(tempfile.mkdtemp(prefix="clipper_dbg_"))
        try:
            for k, (gray, box) in enumerate(shots):
                img = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR); h, w = gray.shape
                if path:
                    ww = round(cw / sw * w); x0 = max(0, min(round(camera_x(path, k / fps) * w - ww / 2), w - ww))
                    cv2.rectangle(img, (x0, 0), (x0 + ww - 1, h - 1), (255, 128, 0), 3)
                if box: cv2.rectangle(img, (box[0], box[1]), (box[0] + box[2], box[1] + box[3]), (0, 255, 0), 2)
                cv2.imwrite(str(tmp / f"{k:05d}.png"), img)
            rc, _ = self.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(tmp / "%05d.png"), "-r", "10",
                              "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_file)])
        finally: shutil.rmtree(tmp, ignore_errors=True)
        return rc == 0

    def face_lead(self, video, a, length, sd, W, H, debug_file=None):
        """For one clip: (crop filter that follows the speaker's face, size of the picture it leaves), or None for no tracking."""
        cw = track_width(sd[0], sd[1], W, H)
        if cw >= sd[0]: return None  # the video is not wider than the output, nothing to cut
        shots = [] if debug_file else None
        try: samples = self.face_samples(video, a, length, sd, debug=shots)
        except Cancelled: raise
        except ImportError:
            self.log("Face tracking needs OpenCV. Install it on the Setup page. Using the normal fit mode."); return None
        except Exception as e:
            self.log(f"Face tracking failed ({e}). Using the normal fit mode."); return None
        path = face_path(samples)
        if debug_file:
            self.log("Face positions (second: % from the left): " + "  ".join(f"{t:.1f}s:{cx * 100:.0f}%" if cx is not None else f"{t:.1f}s:-" for t, cx in samples[:40]))
            try: self.log(f"Face debug video saved: {debug_file}" if self.face_debug_video(shots, path, sd[0], cw, 2.0, debug_file) else "Couldn't save the face debug video.")
            except Cancelled: raise
            except Exception as e: self.log(f"Couldn't save the face debug video ({e}).")
        if not path:
            self.log("No face found in this clip, so the normal fit mode is used."); return None
        self.log(f"Face tracking: a face in {sum(cx is not None for _, cx in samples)} of {len(samples)} frames, {len(path[1])} camera move(s).")
        return track_crop(path, sd[0], sd[1], cw), (cw, sd[1])

    def edit_cmd(self, a, length, video, W, H, ass, codec, out_path, wm=None, layout=None, lead="", keep=None, sub=None, audio=True, ov=None, images=None):
        c = self.c
        pre = "" if keep else lead  # with cuts, the face crop already ran before the cut
        head, vin, ain = "", "[0:v]", "[0:a:0]"
        if keep:  # cuts: the face crop runs on the whole clip first, then the kept parts are joined; everything after works on the joined clip
            src = "[0:v]"
            if lead: head += "[0:v]" + lead + "[vt];"; src = "[vt]"
            cut, vin, ain = cut_graph(keep, src, audio=audio)
            head += cut + ";"
        graph = head + vin + self.vf(W, H, sub, pre, ass, wm, layout, track=bool(lead), ov=ov) + "[v]"
        ag = False
        if keep and ain: graph += ";" + ain + (LOUDNORM if c["loudnorm"] else "anull") + "[aout]"; ag = True
        vmap, img_in = "[v]", []
        for j, im in enumerate(images or []):  # picture overlays, each shown only while its spans are active
            n = 1 + j
            img_in += ["-loop", "1", "-t", "%.3f" % length, "-i", str(im["path"])]
            enable = "+".join("between(t,%.3f,%.3f)" % s for s in im["spans"])
            graph += (";[%d:v]format=rgba,scale=%d:-2[i%d];%s[i%d]overlay=x='max(0,min(W-w,%.4f*W-w/2))':y='max(0,min(H-h,%.4f*H-h/2))':enable='%s':shortest=1[o%d]"
                      % (n, max(8, round(W * im["scale"])), j, vmap, j, im["x"], im["y"], enable, j))
            vmap = "[o%d]" % j
        aud = ["-c:a", "aac", "-b:a", c["audio_bitrate"]] + (["-af", LOUDNORM] if c["loudnorm"] and not ag else [])
        return ["ffmpeg", "-n", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", str(a), "-t", str(length), "-i", str(video), *img_in,
                "-filter_complex", graph, "-map", vmap, "-map", "[aout]" if ag else "0:a:0?", *codec, "-pix_fmt", pix_fmt(codec), *aud,
                "-movflags", "+faststart", *fps_args(c), *split_args(c["extra_ffmpeg"]), str(out_path)]

    # shared by the drafts and the final render, so both frame the clip the same way
    def output_size(self, width):
        rw, rh = map(int, self.c["aspect"].split(":"))
        W = width // 2 * 2
        return W, round(W * rh / rw / 2) * 2

    def prepare(self, clips, video, width=None, quiet=False):
        """Everything about the picture that is the same for all clips. width=None means the final output width."""
        c, log = self.c, (lambda m: None) if quiet else self.log
        full = self.output_size(c["out_width"])
        W, H = self.output_size(width) if width else full
        # blur is measured in pixels, so a smaller picture needs less of it
        sized = c if W == full[0] else dict(c, out_width=W, blur=max(1, round(c["blur"] * W / full[0])))
        animated = needs_words(c)
        has_ass = (animated or bool(self.wm_text) or any(cl.get("overlays") for cl in clips)) and self.has_filter("ass")
        if animated and not has_ass: log("This ffmpeg build has no ASS (libass) support, so animated captions are shown as plain subtitles.")
        wm = None
        if self.wm_text:
            if has_ass: wm = build_wm_ass(c, W, H, self.wm_text)
            else: log("This ffmpeg build has no ASS (libass) support, so the watermark is skipped.")
        split = bool(c["split_enabled"] and self.regions)
        sd = self.dims(video) if split or c["face_track"] else None
        layout = None
        if split:
            if sd:
                cam_px = region_px(self.regions[0], *sd)
                main_frac = self.regions[1] if len(self.regions) > 1 and self.regions[1] else (0.0, 0.0, 1.0, 1.0)
                main_px, patch, how = exclude_cam(region_px(main_frac, *sd), cam_px, c["split_overlap"])
                layout = {"cam": cam_px, "main": main_px, "patch": patch, "cam_h": layout_sizes(sized)[2], "top": c["split_cam_pos"] == "top"}
                if how == "crop": log("The face cam is on top of the content box, so the content panel uses only the part without the cam.")
                elif how == "fill": log("The face cam is on top of the content box, so it is painted over in the content panel.")
                if cam_px[2] * 2.5 < full[0]:
                    log(f"The face cam is only {cam_px[2]} px wide in the source and gets stretched to {full[0]} px, so it will look soft. A higher download quality helps.")
            else: log("Couldn't read the video size, so the split layout is skipped.")
        return {"c": sized, "W": W, "H": H, "full": full, "sd": sd, "layout": layout, "animated": animated, "has_ass": has_ass, "wm": wm}

    def clip_lead(self, shot, video, a, length, debug_file=None):
        """Face-following crop for one clip ("" for none). Found at the final size and remembered."""
        if not (self.c["face_track"] and not shot["layout"] and shot["sd"]): return ""
        key = (round(a, 2), round(a + length, 2))
        if debug_file or key not in self.leads:
            got = self.face_lead(video, a, length, shot["sd"], *shot["full"], debug_file)
            self.leads[key] = got[0] if got else ""
        return self.leads[key]

    def caption_files(self, shot, segs, cl, words, rebuild, length, work, stem):
        """Write the caption files for one clip. Returns (plain .srt name or None, animated .ass name or None), relative to work."""
        a, b = cl["start"], cl["end"]
        rows = [s for s in segs if s["end"] > a and s["start"] < b]
        if rebuild:  # plain captions are rebuilt from the corrected or cut words
            rows = [{"start": a + ch[0][0], "end": a + ch[-1][1], "text": " ".join(w[2] for w in ch)}
                    for ch in caption_chunks(words, 8, 42)]
        sub = ass = None
        if self.c["captions"] and rows:
            sub = stem + ".srt"
            (work / sub).write_text("".join(f"{n}\n{srt_t(s['start'] - a)} --> {srt_t(min(s['end'], b) - a)}\n{s['text']}\n\n" for n, s in enumerate(rows, 1)), encoding="utf-8")
        if shot["animated"] and shot["has_ass"]:
            text = build_caption_ass(shot["c"], shot["W"], shot["H"], length, words, shot["layout"])
            if text: ass = stem + ".ass"; (work / ass).write_text(text, encoding="utf-8")
        return sub, ass

    def codec_args(self):
        q = str(self.c["quality"])
        return {"nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", q, "-b:v", "0"],
                "amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", q, "-qp_p", q],
                "qsv": ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", q],
                "x264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", q]}

    _hw = {}  # (ffmpeg path, quality) -> GPU encoders that work, so each job doesn't test them again

    def usable_encoders(self):
        """Hardware encoders that really work here. ffmpeg lists them even without the hardware, so each gets one tiny test
        encode with the arguments of a real render, and a broken one fails once instead of once per clip."""
        key = (which("ffmpeg"), str(self.c["quality"]))
        if self.hw is None: self.hw = RenderStage._hw.get(key)
        if self.hw is None:
            listed, codecs = sh(["ffmpeg", "-hide_banner", "-encoders"])[1], self.codec_args()
            usable, broken = [], []
            for name in HW_ENCODERS:
                if f"h264_{name}" not in listed: continue
                rc, _ = self.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
                                  *codecs[name], "-pix_fmt", pix_fmt(codecs[name]), "-f", "null", "-"])
                (usable if rc == 0 else broken).append(name)
            self.hw = usable
            if key[0] and usable: RenderStage._hw[key] = usable  # a failure is tested again: a driver update can fix it
            if broken: self.log("GPU encoders that don't work on this computer: " + ", ".join(ENCODER_NAMES[n] for n in broken) + ".")
        return self.hw

    def encoders(self):
        """(encoders to try in order, their ffmpeg arguments)."""
        choice = self.c["encoder"]
        usable = [] if choice == "x264" else self.usable_encoders()
        if choice not in ("auto", "x264") and choice not in usable:
            self.log(f"{ENCODER_NAMES[choice]} isn't usable here, so the CPU encoder is used.")
        return encoder_order(choice, usable), self.codec_args()

    def overlay_layers(self, overlays, a, keep, length):
        """(text overlays, picture overlays) that show in the finished clip, each with its time spans."""
        texts, images = [], []
        for o in clean_overlays(overlays):
            spans = overlay_spans(o, a, keep, length)
            if not spans: continue
            if o["kind"] == "text": texts.append(dict(o, spans=spans))
            elif Path(o["path"]).is_file(): images.append(dict(o, spans=spans))
            else: self.log(f"Overlay image not found, skipped: {o['path']}")
        return texts, images

    # the Editor tab: any video file, cut and decorated, with its picture left as it is
    def even_dims(self, path):
        sd = self.dims(path)
        if not sd: raise RuntimeError("Couldn't read a video picture from that file.")
        return max(2, sd[0] // 2 * 2), max(2, sd[1] // 2 * 2)

    def ffmpeg_to(self, cmd, part, out, length, on_prog=None, cwd=None):
        """Run a command that writes `part`, and move it to `out` only when it finished. Returns "" or ffmpeg's error."""
        def on(line):
            m = re.match(r"out_time_us=(\d+)", line)
            if m and on_prog: on_prog(int(m.group(1)) / 1e6 / length)
        try:
            rc, lines = self.run(cmd, cwd=cwd, on_line=on)
            if rc == 0 and part.is_file() and part.stat().st_size > 0:
                os.replace(part, out); return ""
            return " | ".join(x for x in lines if not re.match(r"\w+=", x))[-300:] or "ffmpeg failed"
        finally:
            if self.proc:  # cancelled: ffmpeg must be gone before its file can be removed on Windows
                self.kill()
                try: self.proc.wait(timeout=5)
                except subprocess.TimeoutExpired: pass
            part.unlink(missing_ok=True)

    def proxy(self, path, out, on_prog=None):
        """A small copy of a video to edit on. Returns (length, (width, height) of the original, font for text overlays)."""
        length, (W, H) = self.duration(path), self.even_dims(path)
        k = min(1.0, DRAFT_WIDTH / min(W, H))
        part = out.with_name(out.stem + ".part.mp4")
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", f"scale={round(W * k / 2) * 2}:{round(H * k / 2) * 2},setsar=1", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(part)]
        err = self.ffmpeg_to(cmd, part, out, length, on_prog)
        if err: raise RuntimeError("Couldn't open that video: " + err)
        return length, (W, H), self.c["cap_font"]

    def export_edited(self, path, cuts, overlays, out, on_prog=None):
        """Render a video file with cuts (removed ranges, seconds) and overlays applied, keeping its own size and framing."""
        path, out = Path(path).resolve(), Path(out).resolve()
        length, (W, H) = self.duration(path), self.even_dims(path)
        keep = None
        if cuts:
            keep = clip_keep({"start": 0.0, "end": length, "cuts": cuts})
            if not keep and not keep_from_cuts(cuts, 0.0, length): raise RuntimeError("These cuts remove the whole video.")
        elen = edited_length(keep) if keep else length
        texts, images = self.overlay_layers(overlays, 0.0, keep, length)
        self.c = dict(self.c, fit="bars")  # the picture already has its shape
        wm_text = self.c["wm_text"] if self.c["wm_enabled"] else ""
        has_ass = bool(texts or wm_text) and self.has_filter("ass")
        if (texts or wm_text) and not has_ass: self.log("This ffmpeg build has no ASS (libass) support, so text and the watermark are skipped.")
        work = Path(tempfile.mkdtemp(prefix="clipper_export_"))
        part = out.with_name(f"{out.stem}.{work.name[-6:]}.part.mp4")
        try:
            ov = wm = None
            if has_ass:
                text = build_overlay_ass(self.c, W, H, texts)
                if text: ov = "ov.ass"; (work / ov).write_text(text, encoding="utf-8")
                if wm_text: wm = "wm.ass"; (work / wm).write_text(build_wm_ass(self.c, W, H, wm_text), encoding="utf-8")
            order, codecs = self.encoders()
            has_aud = self.has_audio(path)
            for enc in order:
                cmd = self.edit_cmd(0, length, path, W, H, None, codecs[enc], part, wm, keep=keep, audio=has_aud, ov=ov, images=images)
                err = self.ffmpeg_to(cmd, part, out, elen, on_prog, cwd=work)
                if not err: return str(out)
                self.log(f"{enc} failed: {err}")
            raise RuntimeError("The video couldn't be exported. The log on the Progress page says why.")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def render(self, clips, segs, video, work, out):
        c = self.c
        order, codecs = self.encoders()
        audio = ["-c:a", "aac", "-b:a", c["audio_bitrate"]] + (["-af", LOUDNORM] if c["loudnorm"] else [])
        shot = self.prepare(clips, video)
        W, H, layout, has_ass = shot["W"], shot["H"], shot["layout"], shot["has_ass"]
        wm = None
        if shot["wm"]: wm = "wm.ass"; (work / wm).write_text(shot["wm"], encoding="utf-8")
        has_aud = self.has_audio(video)
        files = []
        for k, cl in enumerate(clips, 1):
            a, b = cl["start"], cl["end"]; length = b - a
            lead = self.clip_lead(shot, video, a, length, out / f"face_debug_{k}.mp4" if c["face_debug"] else None)
            name = output_stem(out, c.get("prefix", "clip"), k)
            keep = clip_keep(cl)
            words = clip_words_edited(segs, cl)
            if keep: words = map_words(words, keep)
            elen = edited_length(keep) if keep else length  # length of the finished clip
            texts, images = self.overlay_layers(cl.get("overlays"), a, keep, length)
            sub, ass = self.caption_files(shot, segs, cl, words, bool(cl.get("cap_edit") or keep), elen, work, f"sub_{k}")
            if sub and c["write_srt"]: shutil.copy(work / sub, out / f"{name}.srt")
            ov = None
            if texts:
                if has_ass:
                    text_ov = build_overlay_ass(c, W, H, texts)
                    if text_ov: ov = f"ov_{k}.ass"; (work / ov).write_text(text_ov, encoding="utf-8")
                else: self.log("This ffmpeg build has no ASS (libass) support, so text overlays are skipped.")
            output_path = out / f"{name}.mp4"
            # edited render first; if it fails on every encoder, fall back to the plain captioned clip
            attempts = ([(e, True) for e in order] if ass else []) + [(e, False) for e in order]  # animated captions first, then plain subtitles
            done = False
            for enc, fancy in attempts:
                self.log(f"Rendering {name} ({fmt_t(a)} to {fmt_t(b)}, {ENCODER_NAMES[enc]} encoder{', animated captions' if fancy else ''})...")
                def on(line, k=k, length=elen):
                    m = re.match(r"out_time_us=(\d+)", line)
                    if m: self.prog(min(1, (k - 1 + int(m.group(1)) / 1e6 / length) / len(clips)), f"clip {k} of {len(clips)}")
                use_ass, use_sub = (ass, None) if fancy else (None, sub)
                if keep or ov or images:  # cuts and overlays need the full filter graph
                    cmd = self.edit_cmd(a, length, video, W, H, use_ass, codecs[enc], output_path, wm, layout, lead, keep, use_sub, has_aud, ov=ov, images=images)
                else:
                    cmd = ["ffmpeg", "-n", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", str(a), "-t", str(length), "-i", str(video),
                           "-vf", self.vf(W, H, use_sub, pre=lead, ass=use_ass, wm=wm, layout=layout, track=bool(lead)), *codecs[enc], "-pix_fmt", pix_fmt(codecs[enc]), *audio, "-movflags", "+faststart", *fps_args(c), *split_args(c["extra_ffmpeg"]), str(output_path)]
                try: rc, lines = self.run(cmd, cwd=work, on_line=on)
                except Cancelled:
                    output_path.unlink(missing_ok=True); raise  # a half-written clip is unplayable
                if rc == 0 and output_path.is_file() and output_path.stat().st_size > 0:
                    done = True; break
                try: output_path.unlink()  # remove an incomplete file before trying the fallback
                except OSError: pass
                self.log(f"{enc} failed: " + " | ".join(x for x in lines if not re.match(r"\w+=", x))[-300:])
                if fancy and enc == order[-1]: self.log("Animated captions failed, so this clip is rendered with plain subtitles.")
            if not done: self.log(f"Skipped {name}: it couldn't be rendered."); continue
            yt = youtube_fields(cl["title"], cl["description"], cl.get("keywords"), self.src_url)
            if c["write_txt"]: (out / f"{name}.txt").write_text(post_text(cl, yt), encoding="utf-8")
            cover = None
            chosen = cl.get("cover_t")
            if chosen is not None and not a <= chosen < b: chosen = None  # the times changed since it was picked
            if c["cover_export"] or chosen is not None:  # without a choice: a frame just after the hook has appeared
                cover = out / f"{name}_cover.jpg"
                rc, _ = self.run(["ffmpeg", "-y", "-loglevel", "error", "-ss",
                                  f"{min(1.0, max(0.2, length * 0.3)) if chosen is None else max(0.0, min(output_time(cl.get('cuts'), a, b, chosen), elen - 0.1)):.2f}", "-i", str(output_path), "-frames:v", "1", "-q:v", "2", str(cover)])
                if rc != 0 or not cover.is_file(): cover = None
            files.append({"path": str(out / f"{name}.mp4"), "title": cl["title"], "description": cl["description"], "cover": str(cover) if cover else "",
                          "yt_title": yt["title"], "yt_description": yt["description"], "yt_tags": yt["tags"]})
        if clips and not files: raise RuntimeError("None of the clips could be rendered. The log on the Progress page says why.")
        return files
