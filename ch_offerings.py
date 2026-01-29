# ch_offerings.py
# Offering tab (sheet + analytics)
#
# Owns:
# - building the Offering tab layout
# - loading/saving offering.csv (ISO YYYY-MM)
# - recomputing derived cols (Difference / YTD Difference) and money formatting
# - save only on commit-based events (end_edit_cell / paste / delete / undo / cut)
#
# Assumes ch_ui.py calls refresh_offerings(window) after finalize=True.

from __future__ import annotations

from datetime import date

import ch_store
import ch_sheet_utils as su  # splitter (pane) persistence lives here
import ch_offerings_analytics as oa  # offerings analytics: UI + background rendering

from ch_ui_shared import (
    sg, COLORS, frame_kwargs,
    mount_table, style_sheet,
    sheet_to_matrix,
    iso_to_pretty_month, pretty_to_iso_month,
    fmt_money_2dp, _to_float_money,
)

# ctx keys (stored in window._ch_ctx)
_OFF_SHEET_KEY = "off_sheet"
_OFF_HEADERS_KEY = "off_headers"

# Debounce keys
_OFF_SAVE_AFTER_ID_KEY = "off_save_after_id"

# Splitter persistence wiring
_OFF_SPLIT_WIRED_KEY = "off_split_wired"

# Diff coloring
_POS_FG = "#15803D"
_NEG_FG = "#B91C1C"


def _wire_offerings_splitter(window) -> None:
    """
    If the layout is using sg.Pane, persist the sash position to sheet_prefs.json.
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_OFF_SPLIT_WIRED_KEY):
        return

    try:
        paned = window["-OFF_PANE-"].Widget  # Tk PanedWindow
    except Exception:
        ctx[_OFF_SPLIT_WIRED_KEY] = True
        try:
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            pass
        return

    try:
        su.wire_pane_sash_persistence(
            paned,
            pane_key="offering_split_px",
            tk_root=getattr(window, "TKroot", None),
            min_px=260,
            margin_px=260,
            apply_delay_ms=150,
        )
    except Exception:
        pass

    ctx[_OFF_SPLIT_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


def build_offerings_layout(offering_mount):
    left = sg.Frame(
        "Offering",
        [[offering_mount]],
        **frame_kwargs(),
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        element_justification="left",
    )

    right = oa.build_offerings_analytics_panel(size=(360, 900))

    left_col = sg.Column(
        [[left]],
        key="-OFF_LEFT_COL-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    right_col = sg.Column(
        [[right]],
        key="-OFF_RIGHT_COL-",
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
                key="-OFF_PANE-",
                expand_x=True,
                expand_y=True,
                pad=(0, 0),
                background_color=COLORS["bg_app"],
            )
            return [[pane]]
        except Exception:
            pass

    return [[
        left_col,
        sg.VSeperator(pad=(0, 0)),
        right_col,
    ]]


def _month_str_from_date(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _iter_months(start_yyyy_mm: str, end_yyyy_mm: str):
    try:
        sy = int(start_yyyy_mm[:4])
        sm = int(start_yyyy_mm[5:7])
        ey = int(end_yyyy_mm[:4])
        em = int(end_yyyy_mm[5:7])
    except Exception:
        return
    y, m = sy, sm
    while (y < ey) or (y == ey and m <= em):
        yield f"{y:04d}-{m:02d}"
        m += 1
        if m >= 13:
            m = 1
            y += 1


def _ensure_month_range_rows(
    rows: list[list[str]],
    ncols: int,
    start_yyyy_mm: str,
    end_yyyy_mm: str,
) -> list[list[str]]:
    by_month: dict[str, list[str]] = {}

    for r in (rows or []):
        rr = (list(r) + [""] * ncols)[:ncols]
        k = (rr[0] or "").strip()
        if len(k) >= 7 and k[4] == "-":
            k = k[:7]
            rr[0] = k
        if k and k not in by_month:
            by_month[k] = rr

    out: list[list[str]] = []
    for mm in _iter_months(start_yyyy_mm, end_yyyy_mm):
        out.append(by_month.get(mm) or ([mm] + [""] * (ncols - 1)))
    return out


def _compute_offering_derived(headers: list[str], rows_oldest: list[list[str]]) -> list[list[str]]:
    """
    Takes ISO month rows oldest->newest. Fills:
    - Budgeted Offering (from annual budgets if present)
    - Difference
    - YTD Difference
    Returns rows oldest->newest.
    """
    if not headers:
        return rows_oldest

    try:
        i_month = headers.index("Month")
    except Exception:
        i_month = 0
    try:
        i_off = headers.index("Offering")
    except Exception:
        i_off = -1
    try:
        i_bud = headers.index("Budgeted Offering")
    except Exception:
        i_bud = -1
    try:
        i_diff = headers.index("Difference")
    except Exception:
        i_diff = -1
    try:
        i_ytd = headers.index("YTD Difference")
    except Exception:
        i_ytd = -1

    try:
        budgets = ch_store.load_offering_budgets()
    except Exception:
        budgets = {}

    ytd_by_year: dict[int, float] = {}
    out: list[list[str]] = []

    for r in (rows_oldest or []):
        rr = (list(r) + [""] * len(headers))[: len(headers)]
        mm = (rr[i_month] or "").strip()
        if len(mm) >= 7 and mm[4] == "-":
            mm = mm[:7]
            rr[i_month] = mm

        yr = None
        try:
            if len(mm) >= 4 and mm[:4].isdigit():
                yr = int(mm[:4])
        except Exception:
            yr = None

        if i_diff >= 0:
            rr[i_diff] = ""
        if i_ytd >= 0:
            rr[i_ytd] = ""

        bud_v = _to_float_money(rr[i_bud]) if i_bud >= 0 else None
        if yr is not None and i_bud >= 0 and yr in budgets:
            try:
                bud_v = float(budgets[yr]) / 12.0
                rr[i_bud] = f"{bud_v:.2f}"
            except Exception:
                pass

        off_v = _to_float_money(rr[i_off]) if i_off >= 0 else None
        if bud_v is None and i_bud >= 0:
            bud_v = _to_float_money(rr[i_bud])

        if (off_v is not None) and (bud_v is not None) and (yr is not None):
            diff = float(off_v) - float(bud_v)
            if i_diff >= 0:
                rr[i_diff] = f"{diff:.2f}"
            ytd_by_year[yr] = ytd_by_year.get(yr, 0.0) + diff
            if i_ytd >= 0:
                rr[i_ytd] = f"{ytd_by_year[yr]:.2f}"
        else:
            if yr is not None:
                ytd_by_year.setdefault(yr, ytd_by_year.get(yr, 0.0))

        out.append(rr)

    return out


def build_offerings_view() -> tuple[list[str], list[list[str]]]:
    headers, rows = ch_store.load_table("offering")
    headers = list(headers or ch_store.OFFERING_FIELDS)

    ncols = len(headers)

    sd = (ch_store.get_start_date() or "").strip()
    if not sd or len(sd) < 7:
        sm = (ch_store.get_start_month() or "").strip()
        start_month = sm[:7] if (len(sm) >= 7 and sm[4] == "-") else "2018-01"
    else:
        start_month = sd[:7]

    end_month = _month_str_from_date(date.today())

    seeded_oldest = _ensure_month_range_rows(rows or [], ncols, start_month, end_month)
    computed_oldest = _compute_offering_derived(headers, seeded_oldest)

    money_cols = set()
    for name in ("Offering", "Budgeted Offering", "Difference", "YTD Difference"):
        if name in headers:
            money_cols.add(headers.index(name))

    view_rows: list[list[str]] = []
    for rr in reversed(computed_oldest):
        row = (list(rr) + [""] * ncols)[:ncols]
        row[0] = iso_to_pretty_month((row[0] or "").strip())
        for c in money_cols:
            if 0 <= c < len(row):
                row[c] = fmt_money_2dp(row[c], dollar=True)
        view_rows.append(row)

    if not view_rows:
        view_rows = [[iso_to_pretty_month(end_month)] + [""] * (ncols - 1)]

    return headers, view_rows


def _apply_offering_alignment(sheet, headers: list[str]):
    """
    Center all numeric columns (everything except Month col 0).
    """
    if sheet is None:
        return

    cols = list(range(1, len(headers or [])))
    if not cols:
        return

    try:
        if hasattr(sheet, "align_columns"):
            sheet.align_columns(columns=cols, align="center")
            return
    except Exception:
        pass

    try:
        if hasattr(sheet, "align_cols"):
            sheet.align_cols(cols=cols, align="center")
            return
    except Exception:
        pass

    try:
        mt = getattr(sheet, "MT", None)
        if mt is not None and hasattr(mt, "align_columns"):
            mt.align_columns(columns=cols, align="center")
            return
    except Exception:
        pass


def _apply_offering_diff_colors(sheet, headers: list[str], rows: list[list[str]]):
    if sheet is None:
        return

    diff_cols: list[int] = []
    for name in ("Difference", "YTD Difference"):
        if name in headers:
            try:
                diff_cols.append(int(headers.index(name)))
            except Exception:
                pass
    if not diff_cols:
        return

    for r_i in range(len(rows or [])):
        for c_i in diff_cols:
            try:
                if hasattr(sheet, "dehighlight") and hasattr(sheet, "span"):
                    sheet.dehighlight(sheet.span(r_i, c_i), redraw=False)
            except Exception:
                pass

            v = None
            try:
                cell = ""
                if r_i < len(rows) and c_i < len(rows[r_i]):
                    cell = rows[r_i][c_i]
                v = _to_float_money(cell)
            except Exception:
                v = None

            if v is None or float(v) == 0.0:
                continue

            fg = _POS_FG if float(v) > 0 else _NEG_FG
            try:
                if hasattr(sheet, "highlight") and hasattr(sheet, "span"):
                    sheet.highlight(sheet.span(r_i, c_i), fg=fg, redraw=False)
                elif hasattr(sheet, "highlight_cells"):
                    sheet.highlight_cells(row=r_i, column=c_i, fg=fg)
            except Exception:
                pass

    try:
        sheet.refresh()
    except Exception:
        pass


def _apply_offering_locks(sheet, headers: list[str], rows: list[list[str]]):
    if sheet is None:
        return

    try:
        if hasattr(sheet, "readonly") and hasattr(sheet, "span"):
            sheet.readonly(sheet.span(None, 0, None, 1), readonly=True, redraw=False)
    except Exception:
        try:
            if hasattr(sheet, "readonly_cols"):
                sheet.readonly_cols(cols=[0], readonly=True)
        except Exception:
            pass

    lock_cols = []
    for name in ("Difference", "YTD Difference"):
        if name in headers:
            lock_cols.append(headers.index(name))

    bud_col = headers.index("Budgeted Offering") if "Budgeted Offering" in headers else -1

    try:
        budgets = ch_store.load_offering_budgets()
    except Exception:
        budgets = {}

    for r_i in range(len(rows or [])):
        for c_i in lock_cols:
            try:
                if hasattr(sheet, "readonly") and hasattr(sheet, "span"):
                    sheet.readonly(sheet.span(r_i, c_i), readonly=True, redraw=False)
            except Exception:
                try:
                    if hasattr(sheet, "readonly_cells"):
                        sheet.readonly_cells(r_i, c_i, readonly=True)
                except Exception:
                    pass

    if bud_col >= 0 and budgets:
        for r_i, r in enumerate(rows or []):
            mm_pretty = (r[0] if r and len(r) else "") or ""
            iso = pretty_to_iso_month(mm_pretty) or ""
            if not iso or len(iso) < 4:
                continue
            try:
                yr = int(iso[:4])
            except Exception:
                continue
            if yr in budgets:
                try:
                    if hasattr(sheet, "readonly") and hasattr(sheet, "span"):
                        sheet.readonly(sheet.span(r_i, bud_col), readonly=True, redraw=False)
                except Exception:
                    try:
                        if hasattr(sheet, "readonly_cells"):
                            sheet.readonly_cells(r_i, bud_col, readonly=True)
                    except Exception:
                        pass

    try:
        sheet.refresh()
    except Exception:
        pass


def _after_cancel(window, after_id) -> None:
    try:
        if after_id:
            window.TKroot.after_cancel(after_id)
    except Exception:
        pass


def _save_offerings_from_sheet(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    sheet = ctx.get(_OFF_SHEET_KEY)
    headers = ctx.get(_OFF_HEADERS_KEY, ch_store.OFFERING_FIELDS)

    if sheet is None:
        return

    ncols = len(headers)
    matrix = sheet_to_matrix(sheet, ncols)

    out: list[list[str]] = []
    for r in matrix or []:
        rr = (list(r) + [""] * ncols)[:ncols]
        mm = pretty_to_iso_month(rr[0]) or (rr[0] or "").strip()
        rr[0] = mm[:7] if (len(mm) >= 7 and mm[4] == "-") else ""
        out.append(rr)

    while out and not any((c or "").strip() for c in out[-1]):
        out.pop()

    out.sort(key=lambda r: (r[0] or ""))

    ch_store.save_table("offering", out)


def _refresh_offerings_in_place(window):
    ctx = getattr(window, "_ch_ctx", {}) or {}
    headers, rows = build_offerings_view()

    sheet = ctx.get(_OFF_SHEET_KEY)
    if sheet is None:
        return

    ctx["_ch_programmatic_update"] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass

    try:
        sheet.set_sheet_data(rows, reset_col_positions=False, reset_row_positions=False)
        sheet.refresh()
        style_sheet(sheet, date_col=True)
        _apply_offering_locks(sheet, headers, rows)
        _apply_offering_diff_colors(sheet, headers, rows)
        _apply_offering_alignment(sheet, headers)
    except Exception:
        pass

    ctx[_OFF_HEADERS_KEY] = headers

    try:
        def _clear():
            try:
                ctx2 = getattr(window, "_ch_ctx", {}) or {}
                ctx2["_ch_programmatic_update"] = False
                window._ch_ctx = ctx2  # type: ignore[attr-defined]
            except Exception:
                pass

        window.TKroot.after(50, _clear)
    except Exception:
        ctx["_ch_programmatic_update"] = False
        try:
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            pass


def _schedule_save_and_refresh(window, *, delay_ms: int = 300) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    _after_cancel(window, ctx.get(_OFF_SAVE_AFTER_ID_KEY))

    def _do():
        ctx2 = getattr(window, "_ch_ctx", {}) or {}
        ctx2[_OFF_SAVE_AFTER_ID_KEY] = None
        try:
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass

        try:
            _save_offerings_from_sheet(window)
        except Exception:
            pass
        try:
            _refresh_offerings_in_place(window)
        except Exception:
            pass

    try:
        ctx[_OFF_SAVE_AFTER_ID_KEY] = window.TKroot.after(int(delay_ms), _do)
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        _do()


def _bind_offering_autosave(window, sheet):
    if sheet is None:
        return

    saving_flag = {"busy": False}

    def _commit(_ev=None):
        if saving_flag["busy"]:
            return
        saving_flag["busy"] = True
        try:
            _schedule_save_and_refresh(window, delay_ms=300)
            oa.schedule_offerings_analytics(window, delay_ms=900)
        finally:
            saving_flag["busy"] = False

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


def refresh_offerings(window) -> None:
    """
    Mount or refresh the Offering sheet.
    Call once after window finalize=True.
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}

    headers, rows = build_offerings_view()

    sheet = ctx.get(_OFF_SHEET_KEY)
    if sheet is None:
        sheet = mount_table(window, "-OFF_MOUNT-", headers, rows, table_name="offering")
        ctx[_OFF_SHEET_KEY] = sheet
        _bind_offering_autosave(window, sheet)

        try:
            _wire_offerings_splitter(window)
        except Exception:
            pass
    else:
        try:
            sheet.set_sheet_data(rows, reset_col_positions=False, reset_row_positions=False)
            sheet.refresh()
            style_sheet(sheet, date_col=True)
        except Exception:
            pass

        try:
            _wire_offerings_splitter(window)
        except Exception:
            pass

    ctx[_OFF_HEADERS_KEY] = headers

    try:
        _apply_offering_locks(sheet, headers, rows)
    except Exception:
        pass

    try:
        _apply_offering_diff_colors(sheet, headers, rows)
    except Exception:
        pass

    try:
        _apply_offering_alignment(sheet, headers)
    except Exception:
        pass

    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass

    oa.schedule_offerings_analytics(window, delay_ms=50)


def handle_offerings_event(ev, window, vals=None) -> bool:
    return oa.handle_offerings_analytics_event(ev, window, vals)






