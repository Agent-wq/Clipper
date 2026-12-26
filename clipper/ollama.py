"""Talking to the Ollama server: is it up, which models it has, starting it and downloading a model."""
import json
import subprocess
import time
import urllib.error
import urllib.request
from clipper.sysutil import NOWIN, WIN, quiet_kw, which

# Ollama over plain HTTP (standard library, so there is no extra package to install)
def _ollama_host_variants(host):
    """Host plus an IPv4 variant, in case 'localhost' resolves to IPv6 but Ollama listens on IPv4."""
    host = host.rstrip("/")
    variants = [host]
    if "localhost" in host: variants.append(host.replace("localhost", "127.0.0.1"))
    return variants

def ollama_up(host):
    for h in _ollama_host_variants(host):
        try:
            urllib.request.urlopen(h, timeout=3).close(); return True
        except urllib.error.HTTPError: return True
        except (urllib.error.URLError, OSError, ValueError): continue
    return False

def ollama_models(host):  # [(name, size_bytes)] or None when Ollama can't be reached
    for h in _ollama_host_variants(host):
        try:
            with urllib.request.urlopen(h + "/api/tags", timeout=4) as r:
                return [(m["name"], m.get("size", 0)) for m in json.loads(r.read())["models"]]
        except (urllib.error.URLError, OSError, ValueError, KeyError): continue
    return None

def ollama_post(host, path, body, timeout):
    last_err = None
    for h in _ollama_host_variants(host):
        try:
            return urllib.request.urlopen(urllib.request.Request(h + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}), timeout=timeout)
        except (urllib.error.URLError, OSError) as e:
            last_err = e
            continue
    raise last_err

SUGGESTED = {
    "llama3.2:3b": (2.0, "Small and fast. A good first try."),
    "gemma3:4b": (3.3, "Small, with good quality for its size."),
    "mistral:7b": (4.4, "A solid all-rounder."),
    "llama3.1:8b": (4.9, "The default. A good balance of speed and quality."),
    "qwen3:8b": (5.2, "Strong, but it thinks before answering, so it can be slower."),
    "gemma3:12b": (8.1, "Higher quality. Needs about 8 GB of VRAM or more."),
}

def start_ollama(host, emit, holder):
    if ollama_up(host): return True
    exe = which("ollama")
    if not exe: emit("Ollama is not installed or not on PATH."); return False
    emit("Starting: ollama serve")
    if WIN: subprocess.Popen([exe, "serve"], **dict(quiet_kw(), creationflags=NOWIN | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP))
    else: subprocess.Popen([exe, "serve"], start_new_session=True, **quiet_kw())
    for _ in range(30):
        if holder.get("cancel"): return False
        if ollama_up(host): emit("Ollama is running."); return True
        time.sleep(0.5)
    emit("Ollama didn't start in time. Run 'ollama serve' in a terminal."); return False

def pull_ollama_model(host, name, progress, cancelled):
    """Download a model, calling progress(fraction or None, text). Returns None, or what went wrong."""
    layers, top = {}, 0.0
    try:
        with ollama_post(host, "/api/pull", {"model": name, "stream": True}, 120) as r:
            for line in r:
                if cancelled(): return "Cancelled. Run it again to resume where it stopped."
                if not line.strip(): continue
                d = json.loads(line)
                if "error" in d: return d["error"]
                if d.get("total"): layers[d.get("digest", "?")] = (d.get("completed", 0), d["total"])
                tot, done = sum(t for _, t in layers.values()), sum(c for c, _ in layers.values())
                top = max(top, done / tot) if tot else top
                progress(top if tot else None, f"{d.get('status', '')}  {done / 1e9:.2f} of {tot / 1e9:.2f} GB" if tot else d.get("status", ""))
    except urllib.error.HTTPError as e: return f"Ollama error {e.code}: {e.read()[:150].decode(errors='replace')}"
    except urllib.error.URLError: return "Couldn't reach Ollama. Start it on the Setup page first."
    except (OSError, ValueError) as e: return str(e)
    return None
