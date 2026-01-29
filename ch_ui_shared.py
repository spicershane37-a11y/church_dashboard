# ch_ui_shared.py
# Shared UI utilities:
# - vendored PySimpleGUI import + optional theme fallback
# - date/month formatting + lookback start date helpers
# - tksheet mounting + generic styling + widths persistence
# - open app folder helper
#
# IMPORTANT:
# - Attendance logic lives in ch_attendance.py
# - Offering logic lives in ch_offerings.py (view building, computed cols, autosave, locks)
# - Baptisms logic lives in ch_baptisms.py
# - This file should stay "plumbing" only.

from __future__ import annotations

import os
import re
import sys
import subprocess
from pathlib import Path
from datetime import datetime, date, timedelta

# --- Force vendored PySimpleGUI 4.60.x ---
_VENDOR_PSG = Path(__file__).parent / "vendor_psg"
if str(_VENDOR_PSG) not in sys.path:
    sys.path.insert(0, str(_VENDOR_PSG))
import PySimpleGUI as sg  # noqa
# ----------------------------------------

# Optional theme module
try:
    from ch_theme import apply_global_theme, frame_kwargs, btn, COLORS, FONT
except Exception:
    apply_global_theme = None  # type: ignore

    def frame_kwargs(*, card=False):
        return {}

    def btn(label, *, key, kind="neutral", size=None, tooltip=None, font=None):
        return sg.Button(label, key=key)

    COLORS = {
        "bg_app": "#F2F2F2",
        "brand": "#2E7D32",
        "text_ok": "#0F5132",
        "text_muted": "#444444",
    }
    FONT = {"xl": ("Segoe UI", 16, "bold")}

import ch_store
import ch_sheet_utils as su  # widths persistence

# tksheet
try:
    from tksheet import Sheet
    TKSHEET_OK = True
except Exception as e:
    Sheet = None  # type: ignore
    TKSHEET_OK = False
    print("[ch_ui_shared] tksheet import failed:", e)


DEFAULT_LOOKBACK_MONTHS = 24  # used only when start_date isn't set yet


def _settings_path() -> Path:
    try:
        return Path(ch_store.APP_DIR) / "settings.ini"
    except Exception:
        return Path.cwd() / "settings.ini"


def get_start_date_iso() -> str:
    try:
        if hasattr(ch_store, "get_start_date"):
            v = (ch_store.get_start_date() or "").strip()  # type: ignore[attr-defined]
            return v
    except Exception:
        pass

    try:
        p = _settings_path()
        if not p.exists():
            return ""
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip().lower() == "start_date":
                return (v or "").strip()
    except Exception:
        pass
    return ""


def set_start_date_iso(yyyy_mm_dd: str) -> bool:
    yyyy_mm_dd = (yyyy_mm_dd or "").strip()
    if not yyyy_mm_dd:
        return False

    try:
        if hasattr(ch_store, "set_start_date"):
            ch_store.set_start_date(yyyy_mm_dd)  # type: ignore[attr-defined]
            return True
    except Exception:
        pass

    try:
        p = _settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"start_date={yyyy_mm_dd}\n", encoding="utf-8")
        return True
    except Exception:
        return False


def parse_any_date_to_iso(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    try:
        dt = datetime.strptime(s, "%m/%d/%Y")
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


def month_str_from_date(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def add_months(yyyy_mm: str, delta: int) -> str:
    try:
        y = int(yyyy_mm[:4])
        m = int(yyyy_mm[5:7])
    except Exception:
        return ""
    total = (y * 12 + (m - 1)) + int(delta)
    if total < 0:
        total = 0
    ny = total // 12
    nm = (total % 12) + 1
    return f"{ny:04d}-{nm:02d}"


def next_sunday(d: date) -> date:
    add = (6 - d.weekday()) % 7
    return d + timedelta(days=add)


def default_start_date_iso() -> str:
    end_mm = month_str_from_date(date.today())
    start_mm = add_months(end_mm, -(DEFAULT_LOOKBACK_MONTHS - 1))
    try:
        d0 = date(int(start_mm[:4]), int(start_mm[5:7]), 1)
    except Exception:
        d0 = date.today()
    d0 = next_sunday(d0)
    return d0.strftime("%Y-%m-%d")


def _ordinal(n: int) -> str:
    if 10 <= (n % 100) <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def iso_to_pretty_date(iso_yyyy_mm_dd: str) -> str:
    s = (iso_yyyy_mm_dd or "").strip()
    if not s:
        return ""
    try:
        dt = datetime.strptime(s, "%Y-%m-%d")
        return dt.strftime("%B ") + str(dt.day) + _ordinal(dt.day) + dt.strftime(", %Y")
    except Exception:
        return s


def pretty_to_iso_date(pretty: str) -> str:
    s = (pretty or "").strip()
    if not s:
        return ""
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    s = re.sub(r"(\d{1,2})(st|nd|rd|th)\b", r"\1", s)
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%m/%d/%Y"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    return ""


def iso_to_pretty_month(yyyy_mm: str) -> str:
    s = (yyyy_mm or "").strip()
    if len(s) >= 7 and s[4] == "-":
        s = s[:7]
    try:
        dt = datetime.strptime(s, "%Y-%m")
        return dt.strftime("%B %Y")
    except Exception:
        return s


def pretty_to_iso_month(pretty: str) -> str:
    s = (pretty or "").strip()
    if not s:
        return ""
    if len(s) >= 7 and s[4] == "-" and s[:4].isdigit():
        return s[:7]
    for fmt in ("%B %Y", "%b %Y"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m")
        except Exception:
            pass
    return ""


def sort_oldest_first(rows: list[list[str]]) -> list[list[str]]:
    return sorted(list(rows or []), key=lambda r: (r[0] if r and len(r) else ""))


def _clear_children(tk_parent):
    try:
        for child in tk_parent.winfo_children():
            try:
                child.destroy()
            except Exception:
                pass
    except Exception:
        pass


def style_sheet(sheet, *, date_col: bool = True):
    if sheet is None:
        return

    if date_col:
        try:
            if hasattr(sheet, "highlight_columns"):
                sheet.highlight_columns(columns=[0], fg="#2563EB")
            elif hasattr(sheet, "highlight_cols"):
                sheet.highlight_cols(cols=[0], fg="#2563EB")
        except Exception:
            pass

    try:
        nrows = sheet.total_rows()
        zebra = [r for r in range(nrows) if r % 2 == 1]
        if hasattr(sheet, "highlight_rows"):
            sheet.highlight_rows(rows=zebra, bg="#F7F7F7")
    except Exception:
        pass


def sheet_to_matrix(sheet_obj, ncols: int) -> list[list[str]]:
    if sheet_obj is None:
        return []
    try:
        raw = sheet_obj.get_sheet_data() or []
    except Exception:
        return []

    out = []
    for r in raw:
        row = (list(r) + [""] * ncols)[:ncols]
        out.append([("" if v is None else str(v)) for v in row])

    while out and not any((c or "").strip() for c in out[-1]):
        out.pop()
    return out


# =========================
# Money helpers (shared)
# =========================

def _to_float_money(s: str):
    """
    Parse money-ish strings to float:
      "", None -> None
      "$1,234.50" -> 1234.5
      "1234" -> 1234.0
    """
    try:
        ss = (s or "").strip()
        if not ss:
            return None
        ss = ss.replace("$", "").replace(",", "")
        return float(ss)
    except Exception:
        return None


def fmt_money_2dp(s: str, *, dollar: bool = True) -> str:
    """
    UI formatting only.
    Accepts:
      "", "$", "1234", "$1,234.5"
    Returns:
      "$1,234.50" (or "1,234.50" if dollar=False)
    """
    ss = (s or "").strip()
    if not ss:
        return ""
    if ss == "$":
        return "$" if dollar else ""
    v = _to_float_money(ss)
    if v is None:
        # don't destroy unknown inputs; just echo them back
        return ss
    out = f"{float(v):,.2f}"
    return f"${out}" if dollar else out


def recalc_attendance_totals(headers: list[str], rows: list[list[str]]) -> list[list[str]]:
    try:
        i1 = headers.index("1st Service")
        i2 = headers.index("2nd Service")
        it = headers.index("Total")
    except Exception:
        return rows

    def _to_int(x: str):
        try:
            x = x.replace(",", "").strip()
            return int(x) if x else None
        except Exception:
            return None

    out = []
    for r in rows or []:
        rr = list(r)
        while len(rr) < len(headers):
            rr.append("")
        ia = _to_int(rr[i1])
        ib = _to_int(rr[i2])
        if ia is not None or ib is not None:
            rr[it] = str((ia or 0) + (ib or 0))
        out.append(rr[: len(headers)])
    return out


def _apply_common_sheet_settings(sheet, headers: list[str], *, table_name: str = ""):
    """
    Common sheet wiring:
    - bindings
    - options
    - restore/persist column widths (table_name)
    - basic styling
    """
    if sheet is None:
        return

    sheet.enable_bindings((
        "single_select", "row_select", "arrowkeys", "tab_key", "shift_tab_key",
        "drag_select", "copy", "cut", "delete", "undo",
        "edit_cell", "return_edit_cell", "select_all",
        "rc_select",
        "column_width_resize", "column_resize", "resize_columns",
    ))

    try:
        sheet.set_options(
            expand_sheet_if_paste_too_big=True,
            data_change_detected=True,
            show_vertical_grid=True,
            show_horizontal_grid=True,
            row_selected_background=None,
            row_selected_foreground=None,
        )
    except Exception:
        pass

    ncols = len(headers)

    # restore widths
    try:
        if table_name:
            su.restore_column_widths(sheet, table_name=table_name, ncols=ncols)
    except Exception:
        pass

    # default widths if nothing saved
    try:
        if table_name and not su.load_sheet_col_widths(table_name):
            for c in range(ncols):
                try:
                    sheet.column_width(c, width=220 if c == 0 else 150)
                except Exception:
                    pass
    except Exception:
        for c in range(ncols):
            try:
                sheet.column_width(c, width=220 if c == 0 else 150)
            except Exception:
                pass

    # persist widths
    try:
        if table_name:
            su.attach_column_width_persistence(sheet, table_name=table_name, ncols=ncols)
    except Exception:
        pass

    style_sheet(sheet, date_col=True)


def mount_table(window, host_key: str, headers: list[str], rows: list[list[str]], *, table_name: str = ""):
    """
    Generic tksheet mount into a PSG element's underlying Tk widget.
    """
    if not TKSHEET_OK:
        return None

    host = window[host_key].Widget
    _clear_children(host)

    try:
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
    except Exception:
        pass

    sheet = Sheet(
        host,
        data=rows,
        headers=headers,
        show_x_scrollbar=True,
        show_y_scrollbar=True,
    )
    sheet.grid(row=0, column=0, sticky="nsew")

    _apply_common_sheet_settings(sheet, headers, table_name=table_name)
    return sheet


def mount_table_into(tk_parent, headers: list[str], rows: list[list[str]], *, table_name: str = ""):
    """
    Generic tksheet mount into a raw Tk parent (Frame/LabelFrame/etc.).
    Useful for PanedWindow split panes.
    """
    if not TKSHEET_OK:
        return None

    host = tk_parent
    _clear_children(host)

    try:
        host.grid_rowconfigure(0, weight=1)
        host.grid_columnconfigure(0, weight=1)
    except Exception:
        pass

    sheet = Sheet(
        host,
        data=rows,
        headers=headers,
        show_x_scrollbar=True,
        show_y_scrollbar=True,
    )
    sheet.grid(row=0, column=0, sticky="nsew")

    _apply_common_sheet_settings(sheet, headers, table_name=table_name)
    return sheet


def open_app_folder() -> tuple[bool, str]:
    p = str(ch_store.APP_DIR)
    try:
        if sys.platform.startswith("win"):
            os.startfile(p)
        elif sys.platform == "darwin":
            subprocess.run(["open", p], check=False)
        else:
            subprocess.run(["xdg-open", p], check=False)
        return True, "Opened app data folder."
    except Exception as e:
        return False, f"Open folder error: {e}"



