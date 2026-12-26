"""The quick previews shown before rendering."""
import hashlib
import json
import os
import re
from clipper.edit import clip_words_edited, resolve_caption
from clipper.setup import have_mod

DRAFT_WIDTH = 360

# Every setting that changes the picture of a draft. A later feature that changes the picture must add its keys here,
# otherwise an old draft is reused.
DRAFT_KEYS = ("aspect", "out_width", "fit", "blur", "face_track",
              "split_enabled", "split_cam_pos", "split_cam_pct", "split_overlap",
              "captions", "cap_preset", "cap_font", "cap_position", "cap_size", "cap_margin", "cap_hl_color", "cap_color",
              "wm_enabled", "wm_text", "wm_position", "wm_size", "wm_opacity")


class DraftStage:
    """The quick previews shown before rendering."""

    # drafts: small quick previews without cuts and overlays (those are applied by the editor and the final render)
    def draft_path(self, segs, cl, work):
        key = {"v": 3, "keys": {k: self.c.get(k) for k in DRAFT_KEYS}, "style": resolve_caption(self.c), "start": round(cl["start"], 2), "end": round(cl["end"], 2),
               "words": clip_words_edited(segs, cl), "wm": self.wm_text,
               "regions": self.regions if self.c["split_enabled"] else None,
               "cv": bool(self.c["face_track"]) and have_mod("cv2")}
        return work / "drafts" / f"draft_{hashlib.sha1(json.dumps(key).encode()).hexdigest()[:16]}.mp4"

    def draft(self, clips, segs, video, work):
        """A draft of every clip. Returns {clip index: path}; a clip whose draft fails is left out."""
        out, shot = {}, None
        for i, cl in enumerate(clips):
            self.check()
            path = self.draft_path(segs, cl, work)
            if not path.is_file():
                shot = shot or self.prepare(clips, video, DRAFT_WIDTH)
                self.log(f"Drafting clip {i + 1} of {len(clips)}...")
                def on(line, i=i, length=cl["end"] - cl["start"]):
                    m = re.match(r"out_time_us=(\d+)", line)
                    if m: self.prog(min(1, (i + int(m.group(1)) / 1e6 / length) / len(clips)), f"clip {i + 1} of {len(clips)}")
                if not self.render_draft(shot, segs, cl, video, work, path, on): continue
            out[i] = str(path)
            self.prog((i + 1) / len(clips), f"clip {i + 1} of {len(clips)}")
        return out

    def draft_one(self, cl, segs, video, work):
        """The draft of one clip, rendered only when something that shows in it has changed. None when it can't be rendered."""
        path = self.draft_path(segs, cl, work)
        if path.is_file(): return str(path)
        shot = self.prepare([cl], video, DRAFT_WIDTH, quiet=True)
        return str(path) if self.render_draft(shot, segs, cl, video, work, path) else None

    def render_draft(self, shot, segs, cl, video, work, path, on_line=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        a, length, stem = cl["start"], cl["end"] - cl["start"], "drafts/" + path.stem
        lead = self.clip_lead(shot, video, a, length)
        sub, ass = self.caption_files(shot, segs, cl, clip_words_edited(segs, cl), bool(cl.get("cap_edit")), length, work, stem)
        wm = None
        if shot["wm"]: wm = stem + "_wm.ass"; (work / wm).write_text(shot["wm"], encoding="utf-8")
        part = path.with_name(path.stem + ".part.mp4")  # an interrupted draft must never look finished
        try:
            for use_ass, use_sub in ([(ass, None)] if ass else []) + [(None, sub)]:
                vf = self.vf(shot["W"], shot["H"], use_sub, pre=lead, ass=use_ass, wm=wm, layout=shot["layout"], track=bool(lead), c=shot["c"])
                cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", str(a), "-t", str(length), "-i", str(video),
                       "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
                       "-movflags", "+faststart", str(part)]
                rc, lines = self.run(cmd, cwd=work, on_line=on_line)
                if rc == 0 and part.is_file() and part.stat().st_size > 0:
                    os.replace(part, path); return True
                self.log("Draft failed: " + " | ".join(x for x in lines if not re.match(r"\w+=", x))[-300:])
            return False
        finally:
            part.unlink(missing_ok=True)
            for f in (sub, ass, wm):
                if f: (work / f).unlink(missing_ok=True)
