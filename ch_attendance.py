# ch_attendance.py
# Attendance tab (sheet + analytics panel via ch_attendance_analytics.py)
#
# Rules:
# - CSV stores ISO dates only: "YYYY-MM-DD"
# - UI displays long pretty dates: "January 18th 2026"
# - Save only on commit-based events (end_edit_cell / paste / delete / undo)
# - Total recalcs after commit
#
# Analytics:
# - Right side UI + rendering + events are handled by ch_attendance_analytics.py
#   (this file only mounts the panel and passes sheet/headers into ctx)

from __future__ import annotations

from datetime import date, datetime, timedelta

import ch_store
import ch_sheet_utils as su  # ✅ pane (splitter) persistence lives here now
import ch_attendance_analytics as att_analytics  # ✅ source of truth for analytics

from ch_ui_shared import (
    sg, COLORS, frame_kwargs,
    mount_table, style_sheet, sheet_to_matrix,
    recalc_attendance_totals,
)

_ATT_SHEET_KEY = "att_sheet"
_ATT_HEADERS_KEY = "att_headers"
_ATT_SPLIT_WIRED_KEY = "att_split_wired"

# Debounce / background state keys (stored in window._ch_ctx)
_ATT_SAVE_AFTER_ID_KEY = "att_save_after_id"


# -----------------------
# Date format (UI pretty)
# -----------------------
def _ordinal_suffix(n: int) -> str:
    if 11 <= (n % 100) <= 13:
        return "th"
    last = n % 10
    if last == 1:
        return "st"
    if last == 2:
        return "nd"
    if last == 3:
        return "rd"
    return "th"


def _parse_iso_date(s: str) -> date | None:
    s = (s or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except Exception:
            return None
    return None


def _iso_to_pretty(iso: str) -> str:
    d = _parse_iso_date(iso)
    if d is None:
        return (iso or "").strip()
    return f"{d.strftime('%B')} {d.day}{_ordinal_suffix(d.day)} {d.year}"


def _pretty_to_iso(s: str) -> str | None:
    """
    Accept:
      - ISO: 2026-01-18
      - old pretty: 01/18/2026
      - long pretty: January 18th 2026  (also allows comma)
    Return ISO or None.
    """
    s = (s or "").strip()
    if not s:
        return None

    d = _parse_iso_date(s)
    if d is not None:
        return d.strftime("%Y-%m-%d")

    # old numeric pretty
    try:
        d2 = datetime.strptime(s, "%m/%d/%Y").date()
        return d2.strftime("%Y-%m-%d")
    except Exception:
        pass

    # long pretty
    try:
        ss = s.replace(",", " ").strip()
        parts = [p for p in ss.split() if p.strip()]
        if len(parts) < 3:
            return None

        month_s = parts[0].strip()
        day_s = parts[1].strip().lower()
        year_s = parts[2].strip()

        for suf in ("st", "nd", "rd", "th"):
            if day_s.endswith(suf):
                day_s = day_s[:-len(suf)]
                break

        day_i = int(day_s)
        year_i = int(year_s)

        try:
            m = datetime.strptime(month_s, "%B").month
        except Exception:
            m = datetime.strptime(month_s[:3], "%b").month

        return date(year_i, m, day_i).strftime("%Y-%m-%d")
    except Exception:
        return None


# -----------------------
# Splitter persistence (via ch_sheet_utils)
# -----------------------
def _wire_attendance_splitter(window) -> None:
    """
    Uses sg.Pane (Tk PanedWindow underneath) if available.
    Persists sash px into APP_DIR/sheet_prefs.json (one-time setup per screen).
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_ATT_SPLIT_WIRED_KEY):
        return

    try:
        paned = window["-ATT_PANE-"].Widget  # Tk PanedWindow
    except Exception:
        ctx[_ATT_SPLIT_WIRED_KEY] = True
        try:
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            pass
        return

    try:
        su.wire_pane_sash_persistence(
            paned,
            pane_key="pane_attendance_split_px",
            tk_root=getattr(window, "TKroot", None),
            min_px=260,
            margin_px=260,
            apply_delay_ms=150,
        )
    except Exception:
        pass

    ctx[_ATT_SPLIT_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


# -----------------------
# Tk helpers
# -----------------------
def _after_cancel(window, after_id) -> None:
    try:
        if after_id:
            window.TKroot.after_cancel(after_id)
    except Exception:
        pass


# -----------------------
# Layout
# -----------------------
def build_attendance_layout(attendance_mount):
    """
    - Attendance tksheet fills its container.
    - Split is user-draggable (if sg.Pane exists in this PSG build).
    - Analytics panel comes from ch_attendance_analytics.py (source of truth).
    """
    att_mount_wrap = sg.Column(
        [[attendance_mount]],
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    left = sg.Frame(
        "Attendance",
        [[att_mount_wrap]],
        **frame_kwargs(),
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        element_justification="left",
    )

    # ✅ Analytics panel from source-of-truth module
    right = att_analytics.build_attendance_analytics_panel(size=(360, 900))

    left_col = sg.Column(
        [[left]],
        key="-ATT_LEFT_COL-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    right_col = sg.Column(
        [[right]],
        key="-ATT_RIGHT_COL-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    if hasattr(sg, "Pane"):
        try:
            pane = sg.Pane(
                [left_col, right_col],
                orientation="h",
                key="-ATT_PANE-",
                expand_x=True,
                expand_y=True,
                pad=(0, 0),
                background_color=COLORS["bg_app"],
            )
            return [[pane]]
        except Exception:
            pass

    root = sg.Column(
        [[left_col, sg.VSeperator(pad=(0, 0)), right_col]],
        key="-ATT_ROOT-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )
    return [[root]]


# -----------------------
# Sunday seeding
# -----------------------
def _next_sunday(d: date) -> date:
    add = (6 - d.weekday()) % 7
    return d + timedelta(days=add)


def _iter_sundays(start_iso: str, end_d: date):
    d0 = _parse_iso_date(start_iso)
    if d0 is None:
        return
    d = _next_sunday(d0)
    while d <= end_d:
        yield d.strftime("%Y-%m-%d")
        d = d + timedelta(days=7)


def _default_start_iso() -> str:
    return _next_sunday(date(2018, 1, 1)).strftime("%Y-%m-%d")


def _ensure_sunday_rows(rows: list[list[str]], ncols: int, start_iso: str, end_d: date) -> list[list[str]]:
    by_day: dict[str, list[str]] = {}
    for r in (rows or []):
        rr = (list(r) + [""] * ncols)[:ncols]
        k = (rr[0] or "").strip()
        if len(k) >= 10 and k[4] == "-" and k[7] == "-":
            k = k[:10]
            rr[0] = k
        if k and k not in by_day:
            by_day[k] = rr

    out: list[list[str]] = []
    for iso in _iter_sundays(start_iso, end_d) or []:
        out.append(by_day.get(iso) or ([iso] + [""] * (ncols - 1)))
    return out


# -----------------------
# View + styling
# -----------------------
def build_attendance_view() -> tuple[list[str], list[list[str]]]:
    headers = list(ch_store.ATTENDANCE_FIELDS)
    ncols = len(headers)

    try:
        rows = ch_store.load_attendance_matrix()
    except Exception:
        rows = []

    start_iso = (ch_store.get_start_date() or "").strip()
    if not start_iso or _parse_iso_date(start_iso) is None:
        start_iso = _default_start_iso()
        try:
            ch_store.set_start_date(start_iso)
        except Exception:
            pass

    seeded_oldest = _ensure_sunday_rows(rows or [], ncols, start_iso, date.today())
    seeded_oldest = recalc_attendance_totals(headers, seeded_oldest)

    view_rows: list[list[str]] = []
    for rr in reversed(seeded_oldest):
        row = (list(rr) + [""] * ncols)[:ncols]
        row[0] = _iso_to_pretty(row[0])
        view_rows.append(row)

    if not view_rows:
        today_iso = date.today().strftime("%Y-%m-%d")
        view_rows = [[_iso_to_pretty(today_iso)] + [""] * (ncols - 1)]

    return headers, view_rows


def _apply_attendance_locks(sheet, headers: list[str], rows: list[list[str]]):
    if sheet is None:
        return

    try:
        i_date = headers.index("Date")
    except Exception:
        i_date = 0
    try:
        i_total = headers.index("Total")
    except Exception:
        i_total = -1

    try:
        if hasattr(sheet, "readonly") and hasattr(sheet, "span"):
            sheet.readonly(sheet.span(None, i_date, None, i_date + 1), readonly=True, redraw=False)
    except Exception:
        try:
            if hasattr(sheet, "readonly_cols"):
                sheet.readonly_cols(cols=[i_date], readonly=True)
        except Exception:
            pass

    if i_total >= 0:
        for r_i in range(len(rows or [])):
            try:
                if hasattr(sheet, "readonly") and hasattr(sheet, "span"):
                    sheet.readonly(sheet.span(r_i, i_total), readonly=True, redraw=False)
            except Exception:
                try:
                    if hasattr(sheet, "readonly_cells"):
                        sheet.readonly_cells(r_i, i_total, readonly=True)
                except Exception:
                    pass

    try:
        sheet.refresh()
    except Exception:
        pass


def _apply_attendance_alignment(sheet, headers: list[str]):
    if sheet is None:
        return
    try:
        i_date = headers.index("Date")
    except Exception:
        i_date = 0

    others = [i for i in range(len(headers)) if i != i_date]

    try:
        if hasattr(sheet, "align_columns"):
            try:
                sheet.align_columns(columns=[i_date], align="left")
            except Exception:
                pass
            try:
                if others:
                    sheet.align_columns(columns=others, align="center")
            except Exception:
                pass
            return
    except Exception:
        pass

    try:
        if hasattr(sheet, "align_cols"):
            try:
                sheet.align_cols(cols=[i_date], align="left")
            except Exception:
                pass
            try:
                if others:
                    sheet.align_cols(cols=others, align="center")
            except Exception:
                pass
    except Exception:
        pass


# -----------------------
# Totals + Save on commit
# -----------------------
def _recalc_totals_in_sheet(sheet, headers: list[str]) -> None:
    if sheet is None:
        return
    try:
        i1 = headers.index("1st Service")
        i2 = headers.index("2nd Service")
        it = headers.index("Total")
    except Exception:
        return

    def _to_int(x: str):
        try:
            x = (x or "").replace(",", "").strip()
            return int(x) if x else None
        except Exception:
            return None

    try:
        data = sheet.get_sheet_data() or []
    except Exception:
        data = []

    changed = False
    for r_i, r in enumerate(data):
        try:
            a = _to_int(r[i1] if i1 < len(r) else "")
            b = _to_int(r[i2] if i2 < len(r) else "")
            new_total = ""
            if (a is not None) or (b is not None):
                new_total = str((a or 0) + (b or 0))

            cur = (r[it] if it < len(r) else "") or ""
            if str(cur) != str(new_total):
                try:
                    sheet.set_cell_data(r_i, it, new_total)
                    changed = True
                except Exception:
                    pass
        except Exception:
            continue

    if changed:
        try:
            sheet.refresh()
        except Exception:
            pass


def _schedule_save(window, *, delay_ms: int = 300) -> None:
    """
    Debounced save (runs on UI thread, but only after user pauses).
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}

    _after_cancel(window, ctx.get(_ATT_SAVE_AFTER_ID_KEY))

    def _do_save():
        ctx2 = getattr(window, "_ch_ctx", {}) or {}
        ctx2[_ATT_SAVE_AFTER_ID_KEY] = None
        try:
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            _save_attendance_from_sheet(window)
        except Exception:
            pass

    try:
        ctx[_ATT_SAVE_AFTER_ID_KEY] = window.TKroot.after(int(delay_ms), _do_save)
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        _do_save()


# -----------------------
# Save
# -----------------------
def _save_attendance_from_sheet(window) -> None:
    """
    Canonical save:
    - Writes ONLY what is currently in the grid (no merge with existing file).
    - Forces Date to ISO.
    - Sorts oldest -> newest (chronological).
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}
    sheet = ctx.get(_ATT_SHEET_KEY)

    headers = list(ch_store.ATTENDANCE_FIELDS)
    ncols = len(headers)

    if sheet is None:
        return

    try:
        if hasattr(sheet, "close_text_editor"):
            sheet.close_text_editor(set_data=True)
    except Exception:
        pass

    matrix = sheet_to_matrix(sheet, ncols)

    cleaned: list[list[str]] = []
    seen: set[str] = set()

    for r in (matrix or []):
        rr = (list(r) + [""] * ncols)[:ncols]
        iso = _pretty_to_iso(rr[0])
        if not iso:
            continue

        iso = iso[:10]
        if iso in seen:
            continue
        seen.add(iso)

        rr[0] = iso
        cleaned.append(rr)

    cleaned = recalc_attendance_totals(headers, cleaned)
    cleaned.sort(key=lambda r: (r[0] or ""))

    ch_store.save_attendance_matrix(cleaned)


def _bind_attendance_autosave(window, sheet, headers: list[str]):
    if sheet is None:
        return

    saving_flag = {"busy": False}

    def _commit(_ev=None):
        """
        Fast commit:
        - recalc totals in-sheet
        - debounce save + analytics (slow work happens after pause)

        IMPORTANT:
        We defer the work by 1 Tk "tick" so the final character commit finishes first.
        This prevents rare "123 -> 3" glitches when typing extremely fast.
        """
        if saving_flag["busy"]:
            return
        saving_flag["busy"] = True

        def _after_commit():
            try:
                try:
                    _recalc_totals_in_sheet(sheet, headers)
                except Exception:
                    pass

                _schedule_save(window, delay_ms=300)

                # ✅ analytics handled by ch_attendance_analytics.py
                try:
                    att_analytics.schedule_attendance_analytics(window, delay_ms=900)
                except Exception:
                    pass
            finally:
                saving_flag["busy"] = False

        try:
            window.TKroot.after(1, _after_commit)
        except Exception:
            _after_commit()

    try:
        if hasattr(sheet, "extra_bindings"):
            sheet.extra_bindings([
                ("end_edit_cell", _commit),
                ("paste", _commit),
                ("delete_key", _commit),
                ("delete", _commit),
                ("undo", _commit),
                ("cut", _commit),
            ])
    except Exception:
        pass


# -----------------------
# Public refresh
# -----------------------
def refresh_attendance(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}

    headers, rows = build_attendance_view()

    sheet = ctx.get(_ATT_SHEET_KEY)
    if sheet is None:
        try:
            host = window["-ATT_MOUNT-"].Widget
            host.pack_propagate(False)
            host.grid_propagate(False)
        except Exception:
            pass

        sheet = mount_table(window, "-ATT_MOUNT-", headers, rows, table_name="attendance")
        ctx[_ATT_SHEET_KEY] = sheet

        _bind_attendance_autosave(window, sheet, headers)

        try:
            _wire_attendance_splitter(window)
        except Exception:
            pass

    else:
        try:
            sheet.set_sheet_data(rows, reset_col_positions=False, reset_row_positions=False)
            sheet.refresh()
        except Exception:
            pass

        try:
            _wire_attendance_splitter(window)
        except Exception:
            pass

    try:
        style_sheet(sheet, date_col=True)
    except Exception:
        pass

    try:
        _apply_attendance_alignment(sheet, headers)
    except Exception:
        pass

    try:
        _apply_attendance_locks(sheet, headers, rows)
    except Exception:
        pass

    # store in ctx for this module
    ctx[_ATT_HEADERS_KEY] = headers

    # ✅ also expose to analytics module (these keys are what it reads)
    try:
        ctx[att_analytics.ATT_SHEET_KEY] = sheet
        ctx[att_analytics.ATT_HEADERS_KEY] = headers
    except Exception:
        pass

    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass

    # ✅ trigger analytics render (source-of-truth module)
    try:
        att_analytics.schedule_attendance_analytics(window, delay_ms=50)
    except Exception:
        pass


def handle_attendance_event(ev, window, vals=None) -> bool:
    # ✅ give analytics module first shot at its events (done + resize)
    try:
        if att_analytics.handle_attendance_analytics_event(ev, window, vals):
            return True
    except Exception:
        pass

    return False



