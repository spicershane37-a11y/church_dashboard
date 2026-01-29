# ch_theme.py
# Theme + small UI helpers (PySimpleGUI 4.60.x via vendor_psg)

from __future__ import annotations

import sys
from pathlib import Path

# --- Force vendored PySimpleGUI 4.60.x ---
_VENDOR_PSG = Path(__file__).parent / "vendor_psg"
if str(_VENDOR_PSG) not in sys.path:
    sys.path.insert(0, str(_VENDOR_PSG))
import PySimpleGUI as sg  # noqa
# ----------------------------------------

# Calm church-style palette (you can tweak later)
COLORS = {
    # Surfaces
    "bg_app": "#F3F1EA",     # warm off-white
    "bg_card": "#FFFFFF",
    "bg_input": "#EEEAE0",
    "stroke_soft": "#D8D2C4",

    # Text
    "text": "#1F2937",
    "text_muted": "#4B5563",
    "text_ok": "#0F5132",

    # Brand
    "brand": "#1F3A5F",      # navy
    "brand_deep": "#142A45", # deeper navy
    "accent": "#B08D57",     # warm gold

    # Buttons
    "primary": "#1F3A5F",
    "primary_fg": "#FFFFFF",
    "neutral": "#6B7280",
    "danger": "#C62828",
}

FONT = {
    "base": ("Segoe UI", 10),
    "lg": ("Segoe UI", 13, "bold"),
    "xl": ("Segoe UI", 16, "bold"),
    "mono": ("Consolas", 10),
}

def apply_global_theme() -> None:
    """Call once before creating the Window."""
    sg.LOOK_AND_FEEL_TABLE["ChurchDash"] = {
        "BACKGROUND": COLORS["bg_app"],
        "TEXT": COLORS["text"],
        "INPUT": COLORS["bg_input"],
        "TEXT_INPUT": COLORS["text"],
        "SCROLL": COLORS["stroke_soft"],
        "BUTTON": (COLORS["primary_fg"], COLORS["primary"]),
        "PROGRESS": (COLORS["brand"], COLORS["stroke_soft"]),
        "BORDER": 0,
        "SLIDER_DEPTH": 0,
        "PROGRESS_DEPTH": 0,
    }
    try:
        sg.theme("ChurchDash")
    except Exception:
        pass

    try:
        sg.set_options(
            font=FONT["base"],
            background_color=COLORS["bg_app"],
            text_element_background_color=COLORS["bg_app"],
            element_background_color=COLORS["bg_app"],
            input_elements_background_color=COLORS["bg_input"],
            input_text_color=COLORS["text"],
            text_color=COLORS["text"],
            border_width=0,

            # KEY FIX: remove global window/tab margins so the Attendance sheet can hug left
            margins=(0, 0),

            # Keep padding, but don't push everything right
            element_padding=(0, 3),
            input_element_padding=(0, 3),
        )
    except Exception:
        pass

def frame_kwargs(*, card: bool = False) -> dict:
    bg = COLORS["bg_card"] if card else COLORS["bg_app"]
    return dict(
        relief=sg.RELIEF_GROOVE,
        border_width=1,
        background_color=bg,
        title_color=COLORS["brand"],
    )

def btn(label: str, *, key: str, kind: str = "primary", size=None, font=None, tooltip=None):
    bg_map = {
        "primary": COLORS["primary"],
        "neutral": COLORS["neutral"],
        "danger": COLORS["danger"],
    }
    bg = bg_map.get(kind, COLORS["neutral"])
    fg = COLORS["primary_fg"] if kind in ("primary", "danger") else COLORS["text"]
    kwargs = {
        "key": key,
        "button_color": (fg, bg),
        "border_width": 0,
        "pad": (4, 3),
    }
    if size:
        kwargs["size"] = size
    if font:
        kwargs["font"] = font
    if tooltip:
        kwargs["tooltip"] = tooltip
    return sg.Button(label, **kwargs)


