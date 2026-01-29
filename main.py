# main.py
# App entry point

import sys
from pathlib import Path

# Optional: load .env early if you use it later
try:
    from dotenv import load_dotenv  # pip install python-dotenv
    load_dotenv()
except Exception as _e:
    print("[main] .env load skipped or python-dotenv missing:", _e)

# Vendored PySimpleGUI (4.60.x)
import sys as _sys
from pathlib import Path as _Path
_VENDOR_PSG = _Path(__file__).parent / "vendor_psg"
if str(_VENDOR_PSG) not in _sys.path:
    _sys.path.insert(0, str(_VENDOR_PSG))
import PySimpleGUI as sg  # noqa

# Global icon defaults (optional)
_APP_DIR = Path(__file__).resolve().parent
ICON_ICO = str(_APP_DIR / "app_icon.ico")  # if you have one
ICON_PNG = str(_APP_DIR / "icon_128.png")  # fallback

try:
    if Path(ICON_ICO).exists():
        sg.set_options(icon=ICON_ICO)
except Exception:
    pass


def _apply_window_icon(window):
    """Best-effort titlebar / dock icon."""
    try:
        if Path(ICON_ICO).exists():
            try:
                window.TKroot.iconbitmap(ICON_ICO)  # type: ignore[attr-defined]
                return
            except Exception:
                pass
        if Path(ICON_PNG).exists():
            try:
                img = sg.tk.PhotoImage(file=ICON_PNG)
                window.TKroot.iconphoto(True, img)  # type: ignore[attr-defined]
            except Exception:
                pass
    except Exception:
        pass


def main():
    # Theme first
    try:
        from ch_theme import apply_global_theme
        apply_global_theme()
    except Exception as _e:
        print("[main] theme apply skipped:", _e)

    # Storage init (creates app folder + csv shells)
    from ch_store import ensure_app_files
    ensure_app_files()

    # UI
    from ch_ui import build_window_and_run

    window = build_window_and_run(create_only=True)
    _apply_window_icon(window)

    # Now run the loop (same function; just switches into loop mode)
    build_window_and_run(window=window, create_only=False)

    try:
        window.close()
    except Exception:
        pass

    return 0


if __name__ == "__main__":
    sys.exit(main())

