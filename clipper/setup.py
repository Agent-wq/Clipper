# ───────────────────── system checks and installers (standard library only) ─────────────────────
# Kept free of tkinter and third-party imports so they also work on a brand-new machine:
#   python run.py --version    print the version
#   python run.py --check      show what is installed
#   python3 run.py --models     list installed Ollama models (and test the connection)
#   python3 run.py --install    install everything that is missing
#   python3 run.py --script     print a setup script for this kind of system
# The parts are in deps.py, installers.py, ollama.py and components.py; this module adds the command line.
import sys
from clipper.sysutil import VERSION, WIN, which
from clipper.components import (  # noqa: F401
    DEP_MB, INSTALL_ORDER, MISSING, OPTIONAL, OUTDATED, READY, WHISPER_MB, WHISPER_REPOS,
    YTDLP_MAX_AGE_DAYS, advice, build_steps, component_list, download_whisper, has_model, needs_restart, ordered,
    prerequisite, progress_from_line, required_missing, run_steps, size_text, todo_ids, whisper_cached, ytdlp_is_old)
from clipper.deps import (  # noqa: F401
    DEPS, av_mismatch_help, av_supports_metadata_errors, check_all, check_dep, ensure_av_compat, find_nvidia_smi, gpu_info,
    have_mod, is_av_mismatch, mgr_label, pip_argv, pip_name, pip_ver, quote_cmd, sh,
    system_info, ytdlp_cmd)
from clipper.installers import (  # noqa: F401
    DIRECT_INSTALLERS, FFMPEG_ZIPS, NOISE, WINGET_OK, download_to, elevation, extract_exes, install_deno_direct,
    install_ffmpeg_direct, install_ollama_direct, is_admin, merge_plans, plan_for, run_plan, setup_script, setup_script_windows,
    stream, sys_plan, winget_argv, winget_text)
from clipper.ollama import (  # noqa: F401
    SUGGESTED, ollama_models, ollama_post, ollama_up, pull_ollama_model, start_ollama)

def cli(argv):
    nv, (sysname, mgr) = gpu_info(), system_info()
    print(f"Clipper {VERSION}")
    print(f"System: {sysname} | package manager: {mgr_label(mgr)} | NVIDIA GPU: {nv[0] if nv else 'none'} | Python {sys.version.split()[0]}\n")
    rows = check_all(nv is not None)
    for r in rows: print(f"  [{ {'ok': 'ok', 'missing': 'MISSING', 'warn': 'missing', 'skip': '-'}[r['state']] :^7}] {r['name']:<20} {r['detail']}")
    todo = [r for r in rows if r["state"] in ("missing", "warn") and r["level"] != "optional"]
    if "--script" in argv: print("\n" + setup_script(mgr)); return
    if not todo: print("\nEverything is installed."); return
    plans = [plan_for(r, mgr, nv is not None) for r in todo]
    me = "py run.py" if WIN else "python3 run.py"
    if "--install" not in argv:
        print(f"\nTo install what is missing, run:  {me} --install\nOr by hand:")
        for r, pl in zip(todo, plans): print(f"  {r['name']}: {pl['text']}")
        return
    esc = elevation(gui=False)
    if esc is None and any(pl["kind"] == "sys" and pl["root"] for pl in plans):
        print("\nNeed root rights but 'sudo' was not found. Run the commands above as root.")
        return
    for pl in merge_plans(plans, mgr):
        print(); ok = run_plan(pl, print, esc or [], {}); print("OK" if ok else "FAILED")

def cli_models(argv):
    """List installed Ollama models and test the connection. Usage: python run.py --models"""
    # Allow the user to override the host: python run.py --models http://127.0.0.1:11434
    host = "http://127.0.0.1:11434"
    for a in argv[1:]:
        if a.startswith("http"): host = a
    print(f"Testing Ollama at {host} ...")
    if not ollama_up(host):
        print(f"  Ollama is NOT running at {host}.")
        print()
        # Also check via the ollama CLI as a fallback.
        ollama_bin = which("ollama")
        if ollama_bin:
            print("Trying 'ollama list' as a fallback ...")
            rc, out = sh([ollama_bin, "list"], timeout=10)
            if rc == 0 and out.strip():
                print(out)
                return
            print(f"  'ollama list' also failed (exit code {rc}).")
        print()
        print("To start Ollama:")
        print("  - Run: ollama serve   (in a terminal)")
        print("  - Or start it from the Setup page in Clipper's GUI.")
        return
    print(f"  Ollama is running at {host}.")
    models = ollama_models(host)
    if models is None:
        print("  Couldn't list models (unexpected error). Try 'ollama list' in a terminal.")
        return
    if not models:
        print("  No models installed yet.")
        print()
        print("  To download one, run for example:")
        print("    ollama pull llama3.1:8b")
        print("  Or use the 'Download more models' card on the AI picker page in Clipper.")
        return
    print(f"  {len(models)} model(s) installed:")
    for name, size in models:
        gb = size / 1e9 if size else 0
        print(f"    {name:<30}  {gb:.1f} GB")
    print()
    print("To download more: ollama pull <model-name>")
