# ch_sheet_utils.py
# tksheet helpers for Church Dashboard:
# - Plain-text paste (Ctrl+V / Ctrl+Shift+V) that respects tabs/newlines
# - Robust TSV/CSV clipboard parsing using csv.reader (quote-aware)
# - Safe right-click menu with Paste anchored to current selection
# - Column width persistence (APP_DIR/sheet_prefs.json) per table
# - Pane (splitter) width persistence (PanedWindow sash) per pane key
# - One-call wiring: wire_sheet_defaults(...)

from __future__ import annotations

import os
import csv
import io
import json
from pathlib import Path
from typing import Optional, List


# =========================
# Prefs file (shared)
# =========================

def _prefs_path() -> Path:
    # Local import avoids circulars at import-time in some builds
    import ch_store
    return Path(ch_store.APP_DIR) / "sheet_prefs.json"


def _load_prefs() -> dict:
    p = _prefs_path()
    try:
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _save_prefs(data: dict) -> None:
    p = _prefs_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


# =========================
# Column width persistence
# =========================

def _prefs_key_for_table(table_name: str) -> str:
    t = (table_name or "").strip().lower()
    return f"{t}_col_widths"


def load_sheet_col_widths(table_name: str) -> List[int]:
    data = _load_prefs()
    arr = data.get(_prefs_key_for_table(table_name)) or []
    out: List[int] = []
    if isinstance(arr, list):
        for x in arr:
            try:
                out.append(int(float(x)))
            except Exception:
                pass
    return out


def save_sheet_col_widths(table_name: str, widths: List[int]) -> None:
    data = _load_prefs()
    data[_prefs_key_for_table(table_name)] = [int(w) for w in (widths or [])]
    _save_prefs(data)


def _get_current_widths(sheet_obj, ncols: int) -> List[int]:
    widths: List[int] = []
    for c in range(ncols):
        w = None
        for getter in (
            getattr(sheet_obj, "column_width", None),
            getattr(getattr(sheet_obj, "MT", None), "column_width", None),
        ):
            if callable(getter):
                try:
                    w = getter(c)
                    if isinstance(w, (int, float)):
                        break
                except TypeError:
                    pass
                except Exception:
                    pass
        widths.append(int(w) if isinstance(w, (int, float)) else 120)
    return widths


def apply_column_widths(sheet_obj, widths: List[int]) -> None:
    for c, w in enumerate(widths or []):
        try:
            sheet_obj.column_width(c, width=int(w))
        except Exception:
            try:
                sheet_obj.MT.column_width(c, width=int(w))
            except Exception:
                pass
    try:
        sheet_obj.refresh()
    except Exception:
        pass


def restore_column_widths(sheet_obj, *, table_name: str, ncols: int) -> None:
    if not table_name:
        return
    saved = load_sheet_col_widths(table_name)
    if saved:
        apply_column_widths(sheet_obj, saved[:ncols])


def attach_column_width_persistence(sheet_obj, *, table_name: str, ncols: int) -> None:
    if not table_name:
        return

    last = {"w": []}

    def _maybe_save(_evt=None):
        try:
            cur = _get_current_widths(sheet_obj, ncols)
        except Exception:
            cur = []
        if cur and cur != last.get("w"):
            save_sheet_col_widths(table_name, cur)
            last["w"] = cur

    try:
        last["w"] = _get_current_widths(sheet_obj, ncols)
    except Exception:
        last["w"] = []

    for w in filter(None, (
        getattr(sheet_obj, "CH", None),
        getattr(sheet_obj, "MT", None),
        sheet_obj,
        getattr(sheet_obj, "top_left_corner", None),
    )):
        try:
            w.bind("<ButtonRelease-1>", _maybe_save, add="+")
        except Exception:
            pass


# =========================
# Pane (splitter) width persistence
# =========================

def _normalize_pane_key(pane_key: str) -> str:
    """
    Ground-up correctness:
    - callers should pass "attendance_split_px"
    - we store under "pane_attendance_split_px"
    If someone accidentally passes "pane_attendance_split_px", we normalize it back.
    This does NOT migrate/copy values; it only prevents generating "pane_pane_*" keys.
    """
    k = (pane_key or "").strip()
    if k.startswith("pane_"):
        k = k[len("pane_"):]
    return k


def _prefs_key_for_pane(pane_key: str) -> str:
    k = _normalize_pane_key(pane_key)
    return f"pane_{k}" if k else ""


def load_pane_px(pane_key: str) -> Optional[int]:
    """
    Returns saved sash x position in pixels, or None.
    """
    key = _prefs_key_for_pane(pane_key)
    if not key:
        return None

    data = _load_prefs()
    v = data.get(key)
    try:
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)) and float(v) > 0:
            return int(float(v))
    except Exception:
        pass
    return None


def save_pane_px(pane_key: str, px: int) -> None:
    """
    Saves sash x position in pixels.
    """
    key = _prefs_key_for_pane(pane_key)
    if not key:
        return

    try:
        px_i = int(px)
        if px_i <= 0:
            return
    except Exception:
        return

    data = _load_prefs()
    data[key] = int(px_i)
    _save_prefs(data)


def wire_pane_sash_persistence(
    paned_widget,
    *,
    pane_key: str,
    tk_root=None,
    min_px: int = 220,        # kept for signature compatibility (no longer used for clamping)
    margin_px: int = 220,     # kept for signature compatibility (no longer used for clamping)
    apply_delay_ms: int = 150,
) -> None:
    """
    Wire persistence for a Tk PanedWindow sash position.

    IMPORTANT FIX:
    - We only SAVE when a real sash drag happened (press + motion).
      This prevents writing junk values (like 260) during close/tab switches.
    - We do NOT "min clamp" the applied value anymore.
      We only cap within the widget width to avoid Tk errors.
    """
    if paned_widget is None:
        return

    pane_key = _normalize_pane_key(pane_key)
    if not pane_key:
        return

    root = tk_root if (tk_root is not None and hasattr(tk_root, "after")) else None
    state = {
        "applied": False,
        "save_after": None,
        "dragging": False,
        "drag_moved": False,
        "last_pointer_x": None,
        "final_pending": False,
    }

    DEBUG = (os.environ.get("CH_PANE_DEBUG", "").strip() == "1")

    def _dbg(msg: str):
        if not DEBUG:
            return
        try:
            print(f"[PANE:{pane_key}] {msg}")
        except Exception:
            pass

    def _after(ms: int, fn):
        try:
            if root is not None:
                return root.after(ms, fn)
            if hasattr(paned_widget, "after"):
                return paned_widget.after(ms, fn)
        except Exception:
            pass
        try:
            fn()
        except Exception:
            pass
        return None

    def _after_cancel(aid):
        try:
            if aid is None:
                return
            if root is not None and hasattr(root, "after_cancel"):
                root.after_cancel(aid)
                return
            if hasattr(paned_widget, "after_cancel"):
                paned_widget.after_cancel(aid)
                return
        except Exception:
            pass

    def _is_mapped() -> bool:
        try:
            return bool(int(paned_widget.winfo_ismapped() or 0))
        except Exception:
            return True

    def _get_total_w() -> int:
        try:
            return int(paned_widget.winfo_width() or 0)
        except Exception:
            return 0

    def _get_pointer_x_local() -> Optional[int]:
        try:
            # pointerx is screen coords; convert to widget-local X
            return int(paned_widget.winfo_pointerx() - paned_widget.winfo_rootx())
        except Exception:
            return None

    def _get_sash_x() -> Optional[int]:
        # Best: sashpos (many Tk builds)
        try:
            if hasattr(paned_widget, "sashpos"):
                x = paned_widget.sashpos(0)
                if isinstance(x, int) and x > 0:
                    return x
        except Exception:
            pass

        # Next: sash_coord
        try:
            if hasattr(paned_widget, "sash_coord"):
                x, _y = paned_widget.sash_coord(0)
                if isinstance(x, int) and x > 0:
                    return x
        except Exception:
            pass

        # Fallback: width of first pane (this is why "260" shows up when not really ready)
        try:
            kids = paned_widget.panes()
            if kids:
                w = int(paned_widget.nametowidget(kids[0]).winfo_width())
                if w > 0:
                    return w
        except Exception:
            pass

        return None

    def _apply_saved_try(attempt: int = 0):
        if state["applied"]:
            return

        px = load_pane_px(pane_key)
        if not px:
            _dbg("no saved px -> mark applied")
            state["applied"] = True
            return

        total_w = _get_total_w()
        mapped = _is_mapped()
        _dbg(f"apply attempt={attempt} mapped={mapped} total_w={total_w} saved_px={px}")

        # Wait until tab/widget is actually visible and sized
        if (not mapped) or (total_w < 50):
            if attempt < 80:
                _after(120, lambda: _apply_saved_try(attempt + 1))
            return

        # No min/margin clamp: only cap to avoid Tk errors
        px2 = int(px)
        try:
            cap = max(1, total_w - 10)
            px2 = max(1, min(px2, cap))
        except Exception:
            pass

        _dbg(f"apply px2={px2}")

        try:
            if hasattr(paned_widget, "sash_place"):
                paned_widget.sash_place(0, px2, 0)
                state["applied"] = True
                _dbg("applied via sash_place")
                return
        except Exception as e:
            _dbg(f"sash_place failed: {e}")

        try:
            if hasattr(paned_widget, "sashpos"):
                paned_widget.sashpos(0, px2)
                state["applied"] = True
                _dbg("applied via sashpos")
                return
        except Exception as e:
            _dbg(f"sashpos set failed: {e}")

        state["applied"] = True
        _dbg("applied (fallback)")

    def _save_best_x():
        # Only save if a real drag happened.
        if not state.get("drag_moved") and not state.get("final_pending"):
            _dbg("save skipped (no drag)")
            return

        total_w = _get_total_w()
        mapped = _is_mapped()
        if (not mapped) or (total_w < 50):
            _dbg(f"save skipped (mapped={mapped} total_w={total_w})")
            return

        sash_x = _get_sash_x()
        ptr_x = state.get("last_pointer_x")

        # Prefer pointer-based x if we have it (more reliable during/after drag)
        x = None
        if isinstance(ptr_x, int) and ptr_x > 0:
            cap = max(1, total_w - 10)
            x = max(1, min(int(ptr_x), cap))
        elif isinstance(sash_x, int) and sash_x > 0:
            cap = max(1, total_w - 10)
            x = max(1, min(int(sash_x), cap))

        _dbg(f"save_best_x sash_x={sash_x} ptr_x={ptr_x} -> x={x}")
        if isinstance(x, int) and x > 0:
            save_pane_px(pane_key, x)
            _dbg(f"SAVED {x}")

        if state.get("final_pending"):
            state["final_pending"] = False
            state["dragging"] = False
            state["drag_moved"] = False
            state["last_pointer_x"] = None

    def _schedule_save(*, final: bool = False):
        if final:
            state["final_pending"] = True
        # Debounce writes
        _after_cancel(state.get("save_after"))
        state["save_after"] = _after(80, _save_best_x)

    def _on_press(_ev=None):
        state["dragging"] = True
        state["drag_moved"] = False
        state["last_pointer_x"] = _get_pointer_x_local()
        _dbg(f"press pointer_x={state['last_pointer_x']} sash_x={_get_sash_x()}")

    def _on_motion(_ev=None):
        if not state.get("dragging"):
            return
        state["drag_moved"] = True
        state["last_pointer_x"] = _get_pointer_x_local()
        _dbg(f"motion pointer_x={state['last_pointer_x']}")
        _schedule_save(final=False)

    def _on_release(_ev=None):
        if not state.get("dragging"):
            return
        # Mark final and save once more
        state["last_pointer_x"] = _get_pointer_x_local()
        _dbg(f"release pointer_x={state['last_pointer_x']}")
        _schedule_save(final=True)

    # Apply saved after layout settles (and retry until real)
    _after(int(apply_delay_ms), lambda: _apply_saved_try(0))

    # Apply on config/map (tab becomes visible)
    try:
        paned_widget.bind("<Configure>", lambda e: _apply_saved_try(0), add="+")
    except Exception:
        pass
    try:
        paned_widget.bind("<Map>", lambda e: _after(80, lambda: _apply_saved_try(0)), add="+")
    except Exception:
        pass

    # Drag tracking (ONLY these cause saves)
    try:
        paned_widget.bind("<ButtonPress-1>", _on_press, add="+")
    except Exception:
        pass
    try:
        paned_widget.bind("<B1-Motion>", _on_motion, add="+")
    except Exception:
        pass
    try:
        paned_widget.bind("<ButtonRelease-1>", _on_release, add="+")
    except Exception:
        pass

    # (Optional safety) root catch, but gated by state["dragging"] so it won't fire on close clicks
    try:
        if root is not None and hasattr(root, "bind_all"):
            root.bind_all("<ButtonRelease-1>", _on_release, add="+")
    except Exception:
        pass


# =========================
# Clipboard parsing helpers
# =========================

def _parse_clipboard(clip: str) -> List[List[str]]:
    if not isinstance(clip, str):
        return []
    clip = clip.replace("\r\n", "\n").replace("\r", "\n")

    tab_count = clip.count("\t")
    comma_count = clip.count(",")

    try:
        if tab_count > 0 and tab_count >= comma_count:
            reader = csv.reader(io.StringIO(clip), delimiter="\t", quotechar='"')
        else:
            reader = csv.reader(io.StringIO(clip), delimiter=",", quotechar='"')
        return [row for row in reader]
    except Exception:
        if "\t" in clip:
            return [line.split("\t") for line in clip.split("\n")]
        return [[line] for line in clip.split("\n")]


def _selected_anchor(sheet_obj) -> tuple[int, int]:
    r0 = c0 = None
    try:
        r0, c0 = sheet_obj.get_currently_selected()
    except Exception:
        r0 = c0 = None

    if not isinstance(r0, int) or r0 < 0:
        try:
            sel_rows = sheet_obj.get_selected_rows() or []
            if sel_rows:
                r0 = int(sel_rows[0])
        except Exception:
            r0 = None

    if not isinstance(r0, int) or r0 < 0:
        r0 = 0
    if not isinstance(c0, int) or c0 < 0:
        c0 = 0
    return r0, c0


def _get_clip_rows_from_root(tk_root) -> List[List[str]]:
    try:
        clip = tk_root.clipboard_get()
    except Exception:
        return []
    if not clip:
        return []
    return _parse_clipboard(clip)


# =========================
# Paste implementations
# =========================

def _do_plain_paste_at(sheet_obj, tk_root, r0: int, c0: int, headers_only_cols: Optional[int] = None):
    rows = _get_clip_rows_from_root(tk_root)
    if not rows:
        return "break"

    if r0 is None or r0 < 0:
        r0 = 0
    if c0 is None or c0 < 0:
        c0 = 0

    try:
        total_rows = sheet_obj.get_total_rows()
    except Exception:
        total_rows = 0

    need_rows = r0 + len(rows)
    if need_rows > total_rows:
        try:
            sheet_obj.insert_rows(total_rows, number_of_rows=(need_rows - total_rows))
        except Exception:
            try:
                sheet_obj.insert_rows(total_rows, amount=(need_rows - total_rows))
            except Exception:
                pass

    for r_off, row in enumerate(rows):
        for c_off, val in enumerate(row):
            dest_c = c0 + c_off
            if headers_only_cols is not None and dest_c >= headers_only_cols:
                continue
            try:
                sheet_obj.set_cell_data(r0 + r_off, dest_c, val)
            except Exception:
                pass

    try:
        if hasattr(sheet_obj, "select_cell"):
            sheet_obj.select_cell(r0, c0)
        else:
            sheet_obj.set_currently_selected(r0, c0)
        sheet_obj.see(r0, c0)
        sheet_obj.refresh()
    except Exception:
        pass

    return "break"


def _do_plain_paste(sheet_obj, tk_root, headers_only_cols: Optional[int] = None):
    r0, c0 = _selected_anchor(sheet_obj)
    return _do_plain_paste_at(sheet_obj, tk_root, r0, c0, headers_only_cols=headers_only_cols)


# =========================
# Bindings (paste + RC menu)
# =========================

def bind_plaintext_paste(sheet_obj, tk_root, headers_only_cols: Optional[int] = None, *, save_callback=None):
    def _paste_plain_evt(_evt=None):
        res = _do_plain_paste(sheet_obj, tk_root, headers_only_cols=headers_only_cols)
        try:
            if callable(save_callback):
                save_callback()
        except Exception:
            pass
        return res

    for w in filter(None, (
        sheet_obj,
        getattr(sheet_obj, "MT", None),
        getattr(sheet_obj, "RI", None),
        getattr(sheet_obj, "CH", None),
        getattr(sheet_obj, "Toplevel", None),
    )):
        try:
            w.unbind("<Control-v>"); w.unbind("<Control-V>")
            w.unbind("<Control-Shift-v>"); w.unbind("<Control-Shift-V>")
        except Exception:
            pass
        try:
            w.bind("<Control-v>", _paste_plain_evt)
            w.bind("<Control-V>", _paste_plain_evt)
            w.bind("<Control-Shift-v>", _paste_plain_evt)
            w.bind("<Control-Shift-V>", _paste_plain_evt)
        except Exception:
            pass


def ensure_rc_menu_plain(
    sheet_obj,
    tk_root,
    headers_only_cols: Optional[int] = None,
    *,
    save_callback=None,
):
    import tkinter as tk

    try:
        sheet_obj.disable_bindings(("right_click_popup_menu",))
    except Exception:
        pass

    last_anchor = {"row": None, "col": None}

    def _popup(evt):
        try:
            sel = sheet_obj.get_currently_selected()
            if isinstance(sel, (tuple, list)) and len(sel) >= 2:
                r, c = sel[0], sel[1]
                if isinstance(r, int) and r >= 0:
                    last_anchor["row"] = r
                if isinstance(c, int) and c >= 0:
                    last_anchor["col"] = c
        except Exception:
            pass

        def _paste_from_menu():
            r0 = last_anchor.get("row")
            c0 = last_anchor.get("col")
            res = _do_plain_paste_at(
                sheet_obj,
                tk_root,
                r0 if isinstance(r0, int) and r0 >= 0 else 0,
                c0 if isinstance(c0, int) and c0 >= 0 else 0,
                headers_only_cols=headers_only_cols,
            )
            try:
                if callable(save_callback):
                    save_callback()
            except Exception:
                pass
            return res

        def _copy_from_menu():
            try:
                sheet_obj.copy()
            except Exception:
                pass

        def _undo_from_menu():
            try:
                sheet_obj.undo()
                sheet_obj.refresh()
            except Exception:
                pass

        m = tk.Menu(sheet_obj.MT, tearoff=0)
        m.add_command(label="Paste", command=_paste_from_menu)
        m.add_command(label="Copy", command=_copy_from_menu)
        m.add_separator()
        if save_callback:
            m.add_command(label="Save", command=save_callback)
        m.add_command(label="Undo", command=_undo_from_menu)

        try:
            m.tk_popup(evt.x_root, evt.y_root)
        finally:
            try:
                m.grab_release()
            except Exception:
                pass

    for w in filter(None, (
        sheet_obj,
        getattr(sheet_obj, "MT", None),
        getattr(sheet_obj, "RI", None),
        getattr(sheet_obj, "CH", None),
        getattr(sheet_obj, "top_left_corner", None),
    )):
        try:
            w.bind("<Button-3>", _popup)
            w.bind("<Button-2>", _popup)
        except Exception:
            pass


# =========================
# One-call wiring utility
# =========================

def wire_sheet_defaults(
    sheet_obj,
    tk_root,
    *,
    save_callback=None,
    table_name: str = "",
    ncols: int = 0,
):
    bind_plaintext_paste(sheet_obj, tk_root, save_callback=save_callback)
    ensure_rc_menu_plain(sheet_obj, tk_root, save_callback=save_callback)

    if table_name and ncols > 0:
        try:
            restore_column_widths(sheet_obj, table_name=table_name, ncols=ncols)
        except Exception:
            pass
        try:
            attach_column_width_persistence(sheet_obj, table_name=table_name, ncols=ncols)
        except Exception:
            pass


