"""Choosing the moments."""
import json
import math
import re
import time
import urllib.error
import urllib.request
from clipper.moments import (clean_tags, clean_title, clip_text, compose_caption, fallback_meta, keyword_idf, parse_loudness,
    parse_rating, rank_windows, refine_bounds, rerank_prompt, select_candidates)
from clipper.settings import PICK_AI, PICK_EVEN, fmt_t
from clipper.setup import ollama_post, ollama_up
from clipper.stages.common import Cancelled, OllamaError
from difflib import SequenceMatcher

class PickStage:
    """Choosing the moments."""

    # picking moments
    def pick(self, segs, total):
        n = self.c["num_clips"]
        if self.c["pick_mode"] != PICK_EVEN: return self.smart_pick(segs, total)
        self.log("Spreading clips evenly.")
        return self.finish([{"start": total * (k + .5) / n} for k in range(n)], segs, total)

    def ask(self, prompt, tag, key="clips"):  # key=None returns the whole JSON object instead of one list
        c, host = self.c, self.c["ollama_host"].rstrip("/")
        for attempt in range(1, c["ai_retries"] + 1):
            text, tokens = "", 0
            body = {"model": c["ollama_model"], "prompt": prompt, "format": "json", "stream": True,
                    "options": {"num_ctx": c["num_ctx"], "temperature": c["temperature"]}}
            try:
                with ollama_post(host, "/api/generate", body, 900) as r:
                    for line in r:
                        self.check()
                        if not line.strip(): continue
                        d = json.loads(line)
                        if "error" in d: raise OllamaError("Ollama: " + d["error"])
                        text += d.get("response", ""); tokens += 1
                        if tokens % 5 == 0: self.emit("prog", self.i, None, f"AI thinking, {tag}, {tokens} tokens")
                        if d.get("done"): break
            except Cancelled:
                raise
            except OllamaError:
                raise  # a real model error will not fix itself; don't waste retries on it
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise RuntimeError(f"Model '{c['ollama_model']}' isn't installed. Download it on the AI picker page, or run: ollama pull {c['ollama_model']}") from None
                detail = e.read(200).decode(errors="replace")
                if attempt < c["ai_retries"]:
                    self.log(f"Ollama request failed ({e.code}; attempt {attempt}/{c['ai_retries']}); retrying...")
                    self.check(); time.sleep(min(attempt, 3)); self.check(); continue
                raise RuntimeError(f"Ollama error {e.code}: {detail}") from None
            except (urllib.error.URLError, OSError, ValueError, RuntimeError) as e:
                if attempt < c["ai_retries"]:
                    self.log(f"Ollama stream failed ({e}; attempt {attempt}/{c['ai_retries']}); retrying...")
                    self.check(); time.sleep(min(attempt, 3)); self.check(); continue
                raise RuntimeError(f"Ollama request failed after {attempt} attempt(s): {e}") from e
            try:
                payload = json.loads(text)
                if key is None:
                    if isinstance(payload, dict): return payload
                    raise ValueError("JSON response was not an object")
                clips = payload.get(key) if isinstance(payload, dict) else None
                if isinstance(clips, list):
                    return clips
                raise ValueError(f"JSON response did not contain a {key} list")
            except (ValueError, TypeError, AttributeError):
                self.log(f"Bad AI output (attempt {attempt}). Retrying...")
        return []

    # smart picker -------------------------------------------------------------------------------
    def loudness(self, hop=0.5):
        """RMS level every `hop` seconds from the video's audio (cached next to the video); None when it can't be measured."""
        f = self.work / f"loudness_{hop}.json"
        if self.c["use_cache"] and f.is_file():
            try:
                v = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(v, list) and len(v) >= 10 and all(isinstance(x, (int, float)) for x in v): return v
            except (OSError, ValueError): pass
        try:
            rc, lines = self.run(["ffmpeg", "-v", "error", "-i", str(self.video), "-vn", "-af",
                                  f"aresample=16000,asetnsamples=n={int(16000 * hop)}:p=0,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
                                  "-f", "null", "-"], keep=None)
        except RuntimeError: return None
        vals = parse_loudness(lines)
        if rc != 0 or len(vals) < 10:
            self.log("Audio energy couldn't be measured, so moments are ranked on the transcript only."); return None
        try: f.write_text(json.dumps([round(x, 1) for x in vals]), encoding="utf-8")
        except OSError: pass
        return vals

    def rerank(self, cands, segs):
        """Ask the AI to rate the candidates and write their metadata. Returns {candidate index: (score, metadata)}."""
        c = self.c
        items = [(k + 1, w["end"] - w["start"], clip_text(" ".join(s["text"].strip() for s in segs[w["i"]:w["j"] + 1]))) for k, w in enumerate(cands)]
        budget, batches, cur, size = int(max(c["num_ctx"] - 2500, 1500) * 3), [], [], 0
        for it in items:
            if cur and size + len(it[2]) > budget: batches.append(cur); cur, size = [], 0
            cur.append(it); size += len(it[2]) + 40
        batches.append(cur)
        ids, out = {it[0] for it in items}, {}
        for b, batch in enumerate(batches, 1):
            self.check()
            for raw in self.ask(rerank_prompt(batch, c), f"rating {b}/{len(batches)}"):
                r = parse_rating(raw, {it[0] for it in batch} & ids)
                if r and r[0] - 1 not in out: out[r[0] - 1] = (r[1], r[2])
            self.prog(0.2 + 0.7 * b / len(batches), f"rating {b}/{len(batches)}")
        self.log(f"AI rated {len(out)} of {len(cands)} candidates.")
        return out

    def smart_pick(self, segs, total):
        c, n = self.c, self.c["num_clips"]
        loud = self.loudness() if self.video else None
        self.prog(0.1, "scoring moments")
        wins = rank_windows(segs, total, c["min_len"], c["max_len"], loud)
        if len(wins) < max(3, n): wins = rank_windows(segs, total, c["min_len"], c["max_len"], loud, relaxed=True) or wins  # transcript without sentence punctuation
        if not wins:
            self.log("Smart picker: no clip of the requested length fits this transcript (check the shortest and longest clip settings). Spreading clips evenly.")
            return self.finish([{"start": total * (k + .5) / n} for k in range(n)], segs, total)
        cands = select_candidates(wins, min(24, max(n * 3, 8)))
        self.log(f"Smart picker: scored {len(wins)} possible clips ({'audio and transcript' if loud else 'transcript only'}); {len(cands)} strong candidates.")
        rated = {}
        if c["pick_mode"] == PICK_AI:
            if ollama_up(c["ollama_host"].rstrip("/")):
                try: rated = self.rerank(cands, segs)
                except (OllamaError, RuntimeError) as e: self.log(f"The AI rating failed ({e}). Using the audio and transcript scores only.")
            else: self.log("Ollama isn't reachable, so clips are chosen from the audio and transcript scores only.")
        ranked = []
        for k, w in enumerate(cands):
            llm = rated[k][0] if k in rated else None
            ranked.append((0.35 * w["heur"] + 0.65 * llm if llm is not None else w["heur"] * (0.85 if rated else 1.0), k, llm))
        ranked.sort(reverse=True)
        gate, out, used, sigs, skipped = c["pick_min_score"], [], [], [], 0
        for final, k, llm in ranked:
            if len(out) >= n: break
            if rated and (llm if llm is not None else final) < gate: skipped += 1; continue
            clip = self.make_clip(cands[k], segs, total, final, rated.get(k, (None, None))[1])
            sig = self._content_signature(clip["start"], clip["end"], segs)
            if any(clip["start"] < ue and clip["end"] > us for us, ue in used) or any(self._similar_content(sig, s) for s in sigs): continue
            out.append(clip); used.append((clip["start"], clip["end"])); sigs.append(sig)
        if not out and ranked:
            self.log("No moment reached the minimum AI score, so the best one is used anyway.")
            clip = self.make_clip(cands[ranked[0][1]], segs, total, ranked[0][0], rated.get(ranked[0][1], (None, None))[1]); out.append(clip)
        if len(out) < n: self.log(f"Only {len(out)} moment(s) were strong enough" + (f" ({skipped} rated below {gate:g})" if skipped else "") + ".")
        for k, cl in enumerate(out, 1): self.log(f"Clip {k}: {cl['score']}/10, {fmt_t(cl['start'])} to {fmt_t(cl['end'])}: {cl['title']}")
        return out

    def idf(self, segs):
        if getattr(self, "_idf", None) is None or self._idf[0] is not segs: self._idf = (segs, keyword_idf(segs))
        return self._idf[1]

    def make_clip(self, w, segs, total, final, meta):
        """A finished clip dict: refined start and end plus title, hook, caption, hashtags and keywords."""
        c = self.c
        a, b = refine_bounds(w, segs, c["min_len"], total)
        a, b = max(0.0, a - max(0.0, float(c["pad_start"]))), min(total, b + max(0.0, float(c["pad_end"])))
        fb, m = fallback_meta(" ".join(s["text"].strip() for s in segs[w["i"]:w["j"] + 1]), self.idf(segs)), meta or {}
        title = clean_title(m.get("title")) or fb["title"]
        caption = (m.get("caption") or "").strip() or fb["caption"]
        extras = [t for t in re.split(r"[\s,]+", c["extra_hashtags"]) if t.strip("#")]
        tags = clean_tags(m.get("hashtags") or fb["hashtags"], extras, c["hashtag_count"])
        credit = f"Credit: {self.creator}" if c["credit_line"] and self.creator else ""
        return {"start": a, "end": b, "title": title, "description": compose_caption(caption, tags, credit), "use": True, "score": round(final, 1),
                "hook": m.get("hook", "").strip(), "hashtags": tags, "keywords": m.get("keywords") or fb["keywords"], "why": w.get("why", []), "ratings": m.get("ratings", {})}

    def snap(self, start, segs, total):
        c = self.c
        i = min(range(len(segs)), key=lambda k: abs(segs[k]["start"] - start))
        if not c["snap"]: return start, min(total, start + (c["min_len"] + c["max_len"]) / 2), i
        a, j = segs[i]["start"], i
        while j < len(segs) - 1 and segs[j]["end"] - a < c["min_len"]: j += 1
        while j > i and segs[j]["end"] - a > c["max_len"]: j -= 1
        return a, segs[j]["end"], i

    @staticmethod
    def _content_signature(start, end, segs):
        """Build a normalized transcript signature for a candidate time range."""
        words = []
        for segment in segs:
            try:
                if float(segment["end"]) > start and float(segment["start"]) < end:
                    words.extend(re.findall(r"\w+", str(segment.get("text", "")).lower()))
            except (KeyError, TypeError, ValueError):
                continue
        return words

    @staticmethod
    def _similar_content(left, right):
        """Conservative duplicate test; short clips need near-identical wording."""
        if not left or not right:
            return False
        a, b = " ".join(left), " ".join(right)
        if min(len(left), len(right)) < 8:
            return a == b
        # Compare token sets and sequence similarity; require a high threshold to
        # avoid discarding distinct moments that merely share common vocabulary.
        sa, sb = set(left), set(right)
        jaccard = len(sa & sb) / max(1, len(sa | sb))
        sequence = SequenceMatcher(None, a, b, autojunk=False).ratio()
        return jaccard >= 0.82 or sequence >= 0.90

    def finish(self, cands, segs, total):
        """Turn bare start times into clips: used by "Spread evenly", and when no scored window fits.

        Each candidate is {"start": seconds} and may carry "score", "title" and "description". The stages are:
        check the video and transcript are usable, drop candidates with a bad start or score, then, best score first,
        snap each to sentence boundaries, pad it, skip repeated wording and trim or drop it if it overlaps an earlier one."""
        c, out, used, used_content = self.c, [], [], []
        rejected = {}

        def reject(reason):
            rejected[reason] = rejected.get(reason, 0) + 1

        # A missing transcript cannot be snapped safely. Return no AI-picked clips
        # rather than letting an empty segment list crash the whole pipeline.
        if not segs:
            self.log("AI selection skipped: the transcript contains no usable segments.")
            return []
        try:
            total = float(total)
            if not math.isfinite(total) or total <= 0:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            self.log("AI selection skipped: the video duration is invalid.")
            return []

        # Normalize and validate before sorting. In particular, do not call .get()
        # on arbitrary Ollama output or allow NaN scores to affect sort ordering.
        valid = []
        if not isinstance(cands, (list, tuple)):
            cands = []
            reject("response was not a candidate list")
        for candidate in cands:
            if not isinstance(candidate, dict):
                reject("candidate was not an object")
                continue
            try:
                start = float(candidate["start"])
                if not math.isfinite(start) or start < 0 or start >= total:
                    reject("start timestamp was outside the video")
                    continue
            except (KeyError, TypeError, ValueError, OverflowError):
                reject("start timestamp was missing or invalid")
                continue

            raw_score = candidate.get("score", 5)
            try:
                score = float(raw_score)
                if not math.isfinite(score) or not 1 <= score <= 10:
                    reject("score was outside 1-10 or invalid")
                    continue
            except (TypeError, ValueError, OverflowError):
                reject("score was outside 1-10 or invalid")
                continue
            valid.append((score, start, candidate))

        for score, start, candidate in sorted(valid, key=lambda item: -item[0]):
            try:
                a, b, i = self.snap(start, segs, total)
                a, b = float(a), float(b)
                if not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b <= total):
                    reject("snapped clip boundaries were invalid")
                    continue
                signature = self._content_signature(a, b, segs)
                if any(self._similar_content(signature, previous) for previous in used_content):
                    reject("repeated transcript content")
                    continue
                title = str(candidate.get("title") or " ".join(segs[i]["text"].split()[:6])).strip()
                desc = str(candidate.get("description") or f"{title}\n\n#reels #shorts #fyp #viral #video").strip()
                pad_start = max(0.0, float(c["pad_start"]))
                pad_end = max(0.0, float(c["pad_end"]))
                clip_start = max(0.0, a - pad_start)
                clip_end = min(total, b + pad_end)
                if not (math.isfinite(clip_start) and math.isfinite(clip_end) and clip_start < clip_end):
                    reject("final clip boundaries were invalid")
                    continue
                # A candidate that overlaps an already selected clip is trimmed to fit,
                # losing as little as possible; only what still collides is dropped.
                for used_start, used_end in used:
                    if clip_start < used_end and clip_end > used_start:
                        if b <= used_start: clip_end = used_start           # sits before the old clip: shave the tail
                        elif a >= used_end: clip_start = used_end           # starts after the old clip: shave the head
                        elif used_end - clip_start <= clip_end - used_start: clip_start = used_end
                        else: clip_end = used_start
                if clip_end - clip_start < min(c["min_len"], b - a):
                    reject("duplicate or overlapping clip after trimming")
                    continue
                if any(clip_start < used_end and clip_end > used_start for used_start, used_end in used):
                    reject("duplicate or overlapping clip after padding")  # safety net
                    continue
            except (IndexError, KeyError, TypeError, ValueError, OverflowError):
                reject("candidate could not be converted into a clip")
                continue
            used.append((clip_start, clip_end))
            used_content.append(signature)
            out.append({"start": clip_start, "end": clip_end, "title": title, "description": desc, "use": True})
            if len(out) >= c["num_clips"]: break

        if rejected:
            details = "; ".join(f"{count} {reason}" for reason, count in rejected.items())
            self.log(f"AI selection: rejected {sum(rejected.values())} candidate(s) ({details}).")
        self.log(f"AI selection: kept {len(out)} of {len(cands)} candidate(s).")
        return sorted(out, key=lambda x: x["start"])
