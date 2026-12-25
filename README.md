# Clipper

Paste a video link or pick a file. Clipper finds the strongest moments, adds captions and renders
short vertical clips. Everything runs on your own computer. Works on Windows and Linux.

## Get it

Download from the repository's Releases page:

- Windows: `Clipper.exe` (also opens a terminal, useful for debugging) or `Clipper-windowed.exe`
  (no terminal). They are otherwise the same.
- Linux: the `Clipper` binary. Make it executable with `chmod +x Clipper`.

On first start, open the **Setup** page and press **Install everything needed**.

## Run from source

```
python run.py --install   # install what is missing
python run.py             # open the app
python run.py --check     # list what is installed
```

## Use

1. Paste a link or choose a file, then press **Make clips**.
2. Review the picked moments, adjust or remove them.
3. Render. The finished clips are in the output folder.

The AI picker needs Ollama and a model; both are on the Setup page. An NVIDIA GPU is optional.

## Development

```
pip install pytest ruff
ruff check
python -m pytest -q
```

The to-do list is in `Clipper_Roadmap.md`.
