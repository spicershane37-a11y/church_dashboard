# ch_baptisms.py
# Baptisms screen:
# - baptisms.csv (one row per baptism)
# - UI shows Pretty Date, storage saves ISO YYYY-MM-DD
#
# UX:
# - Default visible rows: 100
# - Users can type directly into the sheet OR use the popup to add a baptism
# - "+100 rows" appends 100 blank rows to the sheet AND persists them to CSV
# - Buttons live BELOW the sheet (not in the right panel)

from __future__ import annotations

import ch_store
import ch_sheet_utils as su
import ch_baptisms_analytics as bap_analytics

from ch_ui_shared import (
    sg, COLORS, frame_kwargs,
    mount_table, style_sheet,
    pretty_to_iso_date, iso_to_pretty_date,
)

_BAP_ADD_100 = "-BAP_ADD_100-"
_BAP_NEW = "-BAP_NEW-"
_BAP_STATUS = "-BAP_STATUS-"

_BAP_SPLIT_WIRED_KEY = "bap_split_wired"


def _calendar_button_safe(**kwargs):
    """
    Safe CalendarButton wrapper (matches the Dashboard behavior).
    Some PSG builds don't support begin_at_sunday_plus.
    """
    try:
        return sg.CalendarButton(**kwargs, begin_at_sunday_plus=True)
    except TypeError:
        try:
            return sg.CalendarButton(**kwargs)
        except Exception:
            return sg.Button("Pick Date", key="-BAP_CAL_FALLBACK-")


def _wire_baptisms_splitter(window) -> None:
    """
    Uses sg.Pane (Tk PanedWindow underneath) if available.
    Persists sash px into APP_DIR/sheet_prefs.json (one-time setup per screen).
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_BAP_SPLIT_WIRED_KEY):
        return

    try:
        paned = window["-BAP_PANE-"].Widget
    except Exception:
        ctx[_BAP_SPLIT_WIRED_KEY] = True
        try:
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            pass
        return

    try:
        su.wire_pane_sash_persistence(
            paned,
            pane_key="baptisms_split_px",
            tk_root=getattr(window, "TKroot", None),
            min_px=260,
            margin_px=260,
            apply_delay_ms=150,
        )
    except Exception:
        pass

    ctx[_BAP_SPLIT_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


def build_baptisms_layout(baptisms_mount):
    left = sg.Frame(
        "Baptisms",
        [[
            baptisms_mount,
        ], [
            sg.Button("+100 rows", key=_BAP_ADD_100, pad=(0, 0)),
            sg.Button("Record Baptism", key=_BAP_NEW, pad=(10, 0)),
            sg.Push(background_color=COLORS["bg_app"]),
        ], [
            sg.Text(
                "",
                key=_BAP_STATUS,
                background_color=COLORS["bg_app"],
                text_color=COLORS.get("text_muted", "#444444"),
                pad=(0, 6),
            )
        ]],
        **frame_kwargs(),
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        element_justification="left",
    )

    right = bap_analytics.build_baptisms_analytics_panel(size=(360, 900))

    left_col = sg.Column(
        [[left]],
        key="-BAP_LEFT_COL-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    right_col = sg.Column(
        [[right]],
        key="-BAP_RIGHT_COL-",
        expand_x=True,
        expand_y=True,
        pad=(10, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    if hasattr(sg, "Pane"):
        try:
            pane = sg.Pane(
                [left_col, right_col],
                orientation="h",
                key="-BAP_PANE-",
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


def _get_sheet_matrix_preserve(sheet_obj, ncols: int) -> list[list[str]]:
    """
    Pull all rows from the sheet WITHOUT trimming trailing blank rows.
    """
    if sheet_obj is None:
        return []
    try:
        raw = sheet_obj.get_sheet_data() or []
    except Exception:
        return []

    out: list[list[str]] = []
    for r in raw:
        rr = (list(r) + [""] * ncols)[:ncols]
        out.append([("" if v is None else str(v)) for v in rr])
    return out


def build_baptisms_view(*, min_rows: int = 100) -> tuple[list[str], list[list[str]]]:
    headers, rows = ch_store.load_table("baptisms")
    headers = list(headers or [])
    if len(headers) < 2:
        headers = ["Date", "Name"]

    ncols = 2
    normed: list[list[str]] = []

    for r in (rows or []):
        rr = (list(r) + [""] * ncols)[:ncols]
        iso = (rr[0] or "").strip()
        rr[0] = iso[:10] if (len(iso) >= 10 and iso[4] == "-" and iso[7] == "-") else ""
        rr[1] = (rr[1] or "").strip()

        rr[0] = iso_to_pretty_date(rr[0]) if rr[0] else ""
        normed.append(rr[:ncols])

    def _key(row: list[str]):
        iso = pretty_to_iso_date(row[0]) or ""
        return (1 if iso else 0, iso)

    normed.sort(key=_key, reverse=True)

    while len(normed) < int(min_rows):
        normed.append(["", ""])

    return headers[:ncols], normed


def _save_baptisms_rows(rows_ui: list[list[str]]) -> tuple[bool, str]:
    """
    Convert UI rows -> storage rows and write CSV.
    Keeps blank rows (per requirement).
    """
    try:
        out: list[list[str]] = []
        for r in rows_ui or []:
            rr = (list(r) + ["", ""])[:2]
            iso = pretty_to_iso_date(rr[0]) or (rr[0] or "").strip()
            rr[0] = iso[:10] if (len(iso) >= 10 and iso[4] == "-" and iso[7] == "-") else ""
            rr[1] = (rr[1] or "").strip()
            out.append(rr)

        ch_store.save_table("baptisms", out)
        return True, ""
    except Exception as e:
        return False, f"Save error: {e}"


def _save_baptisms_from_sheet(window) -> tuple[bool, str]:
    try:
        ctx = getattr(window, "_ch_ctx", {}) or {}
        sheet = ctx.get("bap_sheet", None)
        rows_ui = _get_sheet_matrix_preserve(sheet, 2)
        return _save_baptisms_rows(rows_ui)
    except Exception as e:
        return False, f"Save error: {e}"


def _bind_baptisms_autosave(window, sheet) -> None:
    if sheet is None:
        return

    try:
        ctx = getattr(window, "_ch_ctx", {}) or {}
        ctx.setdefault("_bap_autosave_after", None)

        def _do_save_now():
            ok, msg = _save_baptisms_from_sheet(window)
            try:
                if _BAP_STATUS in window.AllKeysDict:
                    window[_BAP_STATUS].update("" if ok else msg)
            except Exception:
                pass

            try:
                bap_analytics.schedule_baptisms_analytics(window, delay_ms=250)
            except Exception:
                pass

        def _schedule(_evt=None):
            try:
                old = ctx.get("_bap_autosave_after")
                if old:
                    try:
                        window.TKroot.after_cancel(old)
                    except Exception:
                        pass
                ctx["_bap_autosave_after"] = window.TKroot.after(800, _do_save_now)
                window._ch_ctx = ctx  # type: ignore[attr-defined]
            except Exception:
                pass

        for w in filter(None, (getattr(sheet, "MT", None), sheet)):
            try:
                w.bind("<KeyRelease>", _schedule, add="+")
                w.bind("<Return>", _schedule, add="+")
                w.bind("<FocusOut>", _schedule, add="+")
                w.bind("<ButtonRelease-1>", _schedule, add="+")
                w.bind("<Control-v>", _schedule, add="+")
                w.bind("<Control-V>", _schedule, add="+")
                w.bind("<<Paste>>", _schedule, add="+")
                w.bind("<<Modified>>", _schedule, add="+")
                w.bind("<<SheetModified>>", _schedule, add="+")
            except Exception:
                pass
    except Exception:
        pass


def _apply_baptisms_sheet_tweaks(sheet) -> None:
    if sheet is None:
        return

    try:
        if hasattr(sheet, "set_options"):
            try:
                sheet.set_options(stretch_columns_to_fit_width=True)
                return
            except Exception:
                pass
    except Exception:
        pass

    try:
        if hasattr(sheet, "column_width"):
            sheet.column_width(0, width=220)
            sheet.column_width(1, width=520)
    except Exception:
        pass


def refresh_baptisms(window) -> None:
    try:
        ctx = getattr(window, "_ch_ctx", {}) or {}
        headers, rows = build_baptisms_view(min_rows=100)

        sheet = ctx.get("bap_sheet", None)
        if sheet is None:
            sheet = mount_table(window, "-BAP_MOUNT-", headers, rows, table_name="baptisms")
            ctx["bap_sheet"] = sheet
            _apply_baptisms_sheet_tweaks(sheet)
            _bind_baptisms_autosave(window, sheet)

            try:
                _wire_baptisms_splitter(window)
            except Exception:
                pass
        else:
            try:
                sheet.set_sheet_data(rows, reset_col_positions=False, reset_row_positions=False)
                sheet.refresh()
            except Exception:
                pass

            try:
                _wire_baptisms_splitter(window)
            except Exception:
                pass

        try:
            style_sheet(sheet, date_col=True)
        except Exception:
            pass

        ctx["bap_headers"] = headers
        ctx[bap_analytics.BAP_SHEET_KEY] = sheet
        ctx[bap_analytics.BAP_HEADERS_KEY] = headers

        window._ch_ctx = ctx  # type: ignore[attr-defined]

        try:
            bap_analytics.update_baptisms_analytics(window)
        except Exception:
            pass
    except Exception:
        pass


def _append_blank_rows(window, n: int) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    sheet = ctx.get("bap_sheet", None)
    if sheet is None:
        return

    n = int(n or 0)
    if n <= 0:
        return

    try:
        data = sheet.get_sheet_data() or []
    except Exception:
        data = []

    for _ in range(n):
        data.append(["", ""])

    try:
        sheet.set_sheet_data(data, reset_col_positions=False, reset_row_positions=False)
    except Exception:
        pass

    try:
        sheet.refresh()
    except Exception:
        pass
    try:
        if hasattr(sheet, "MT") and hasattr(sheet.MT, "refresh"):
            sheet.MT.refresh()
    except Exception:
        pass
    try:
        window.refresh()
    except Exception:
        pass
    try:
        if hasattr(window, "TKroot") and window.TKroot is not None:
            window.TKroot.update_idletasks()
    except Exception:
        pass

    _save_baptisms_from_sheet(window)

    try:
        bap_analytics.schedule_baptisms_analytics(window, delay_ms=200)
    except Exception:
        pass


def _popup_record_baptism(window) -> tuple[bool, str]:
    layout = [
        [sg.Text("Name", size=(10, 1)), sg.Input(key="-NAME-", expand_x=True)],
        [
            sg.Text("Date", size=(10, 1)),
            sg.Input(key="-DATE-", expand_x=True),
            _calendar_button_safe(
                button_text="Pick Date",
                target="-DATE-",
                format="%Y-%m-%d",
                close_when_date_chosen=True,
                no_titlebar=False,
            ),
        ],
        [sg.Text(
            "Date examples: 2026-01-11  or  1/11/2026  or  January 11th, 2026",
            background_color=COLORS["bg_app"],
            text_color=COLORS.get("text_muted", "#444444"),
            pad=(0, 6),
        )],
        [sg.Push(), sg.Button("Cancel"), sg.Button("Add", bind_return_key=True)],
    ]

    win = sg.Window(
        "Record Baptism",
        layout,
        modal=True,
        finalize=True,
        background_color=COLORS["bg_app"],
        resizable=False,
    )

    while True:
        ev, vals = win.read()
        if ev in (sg.WIN_CLOSED, "Cancel"):
            win.close()
            return False, "Cancelled."

        if ev == "-BAP_CAL_FALLBACK-":
            sg.popup_ok("Calendar button not available in this build.", keep_on_top=True)
            continue

        if ev == "Add":
            name = (vals.get("-NAME-", "") or "").strip()
            iso = pretty_to_iso_date(vals.get("-DATE-", "") or "").strip()
            if not name:
                sg.popup("Please enter a name.", title="Missing name")
                continue
            if not iso or len(iso) < 10:
                sg.popup("Please enter a valid date.", title="Missing/invalid date")
                continue
            iso = iso[:10]
            win.close()

            ctx = getattr(window, "_ch_ctx", {}) or {}
            sheet = ctx.get("bap_sheet", None)
            if sheet is None:
                return False, "Sheet not ready."

            try:
                data = sheet.get_sheet_data() or []
            except Exception:
                data = []

            data.insert(0, [iso_to_pretty_date(iso), name])

            try:
                sheet.set_sheet_data(data, reset_col_positions=False, reset_row_positions=False)
                sheet.refresh()
            except Exception:
                pass

            ok, msg = _save_baptisms_from_sheet(window)

            try:
                bap_analytics.schedule_baptisms_analytics(window, delay_ms=200)
            except Exception:
                pass

            return (ok, "" if ok else msg)


def handle_baptisms_event(ev, window) -> bool:
    if ev == _BAP_ADD_100:
        _append_blank_rows(window, 100)
        try:
            if _BAP_STATUS in window.AllKeysDict:
                window[_BAP_STATUS].update("Added 100 rows.")
        except Exception:
            pass
        return True

    if ev == _BAP_NEW:
        ok, msg = _popup_record_baptism(window)
        try:
            if _BAP_STATUS in window.AllKeysDict:
                window[_BAP_STATUS].update("" if ok else msg)
        except Exception:
            pass
        return True

    return False



