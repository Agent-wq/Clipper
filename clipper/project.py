"""Saved projects: one JSON file per job, holding what is needed to reopen it. No UI code.
They live outside the cache folders, so pruning and "Clear cache" never touch them."""
import copy, json, os, re, threading, time
from pathlib import Path
from clipper.sysutil import VERSION

SCHEMA_NO = 1
# About this computer or this session, not about how the clips look: a reopened project uses today's values
CURRENT_KEYS = ("output_dir", "open_done", "use_cache", "cache_days", "encoder", "review", "editor_tab", "ollama_host",
                "yt_enabled", "yt_auto_upload")
_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]+(-[0-9]+)?$")
_lock = threading.Lock()


def new_project(folder, key, **fields):
    """A project that is not on disk yet. Its id is unique inside `folder`."""
    stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{key}"
    pid, n = stem, 2
    while (Path(folder) / f"{pid}.json").exists():
        pid, n = f"{stem}-{n}", n + 1
    now = time.time()
    return dict(schema=SCHEMA_NO, app=VERSION, id=pid, key=key, created=now, updated=now, outputs=[], **fields)


def save_project(folder, project):
    """Written beside the old file and then swapped in, so a crash can't leave half a project."""
    folder = Path(folder)
    with _lock:
        folder.mkdir(parents=True, exist_ok=True)
        project.update(app=VERSION, updated=time.time())
        path = folder / f"{project['id']}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(project, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    return path


def load_project(path):
    """Read and check a project file. Raises ValueError with a message for the person."""
    try: data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e: raise ValueError(f"The project file can't be read: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("schema"), int):
        raise ValueError("This isn't a Clipper project file.")
    if data["schema"] > SCHEMA_NO:
        raise ValueError("This project was saved by a newer Clipper. Update the app to open it.")
    clips = data.get("clips")
    ok = (isinstance(data.get("source"), str) and isinstance(data.get("settings"), dict) and isinstance(data.get("segs"), list)
          and isinstance(clips, list) and all(isinstance(c, dict) and "start" in c and "end" in c for c in clips)
          and _ID.match(str(data.get("id"))) and re.fullmatch(r"[0-9a-f]{10}", str(data.get("key"))))
    if not ok: raise ValueError("The project file is damaged.")
    return data


def list_projects(folder):
    """Readable projects, newest first."""
    out = []
    for path in Path(folder).glob("*.json"):
        try: out.append(load_project(path))
        except ValueError: pass
    return sorted(out, key=lambda p: p.get("updated") or 0, reverse=True)


def delete_project(folder, pid):
    """Removes the project and its thumbnail. Finished clips are left alone."""
    if not _ID.match(pid): return
    for suffix in (".json", ".jpg", ".tmp"):
        (Path(folder) / f"{pid}{suffix}").unlink(missing_ok=True)


def project_settings(saved, current):
    """The settings to run a reopened project with: saved ones, so it renders the same."""
    out = dict(current)
    out.update({k: copy.deepcopy(v) for k, v in saved.items() if k in current and k not in CURRENT_KEYS})
    out["review"] = True
    return out


def new_log(folder, keep=10):
    """The path for a new job's log, after removing all but the newest logs."""
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    for old in sorted(folder.glob("job-*.log"))[:-(keep - 1)]:
        old.unlink(missing_ok=True)
    stem = f"job-{time.strftime('%Y%m%d-%H%M%S')}"
    path, n = folder / f"{stem}.log", 2
    while path.exists():
        path, n = folder / f"{stem}-{n}.log", n + 1
    return path
