# ch_dashboard.py
# Dashboard layout + settings + open folder
#
# IMPORTANT:
# - Dashboard must NOT import per-tab refreshers (no cross-tab dependencies).
# - ch_ui.py owns startup refresh (refresh_attendance / refresh_offerings / refresh_baptisms).
# - After changing Settings, we signal ch_ui.py to refresh tabs via a simple event.

from __future__ import annotations

from datetime import date

import ch_store
from ch_ui_shared import (
    sg, COLORS, btn, frame_kwargs,
    get_start_date_iso, set_start_date_iso,
    default_start_date_iso, parse_any_date_to_iso,
    iso_to_pretty_date, open_app_folder,
    fmt_money_2dp,
)


def build_dashboard_layout():
    start_iso = get_start_date_iso()
    if not start_iso:
        start_iso = default_start_date_iso()
        set_start_date_iso(start_iso)

    top_row = [
        sg.Push(background_color=COLORS["bg_app"]),
        sg.Text(
            "Look back starts at:",
            background_color=COLORS["bg_app"],
            text_color=COLORS.get("text_muted", "#444444"),
        ),
        sg.Text(
            iso_to_pretty_date(start_iso),
            key="-LOOKBACK_LABEL-",
            background_color=COLORS["bg_app"],
            text_color=COLORS.get("brand", "#2E7D32"),
        ),
    ]

    container = sg.Frame(
        "",
        [[
            sg.Column(
                [
                    [sg.Text("Dashboard (summary later)",
                             text_color=COLORS.get("text_muted", "#444444"),
                             background_color=COLORS["bg_app"])],
                    [sg.Text("Attendance auto-fills Sundays. Date column is locked (blue).",
                             text_color=COLORS.get("text_muted", "#444444"),
                             background_color=COLORS["bg_app"])],
                ],
                expand_x=True,
                expand_y=True,
                background_color=COLORS["bg_app"],
                pad=(10, 10),
            )
        ]],
        **frame_kwargs(card=True),
        expand_x=True,
        expand_y=True,
    )

    bottom_row = [
        sg.Push(background_color=COLORS["bg_app"]),
        btn("Settings", key="-SETTINGS-", kind="primary", size=(10, 1), font=("Segoe UI", 10, "bold")),
        btn("Open Folder", key="-OPENFOLDER-", kind="primary", size=(12, 1), font=("Segoe UI", 10, "bold")),
    ]

    return [
        top_row,
        [container],
        bottom_row,
    ]


def _calendar_button_safe(**kwargs):
    try:
        return sg.CalendarButton(**kwargs, begin_at_sunday_plus=True)
    except TypeError:
        try:
            return sg.CalendarButton(**kwargs)
        except Exception:
            return sg.Button("Pick Date", key="-SET_CAL_FALLBACK-")


def _money_to_float(s: str):
    try:
        ss = (s or "").strip()
        if not ss:
            return None
        ss = ss.replace("$", "").replace(",", "")
        return float(ss)
    except Exception:
        return None


def _years_for_lookback(start_iso: str):
    try:
        sy = int((start_iso or "")[:4])
    except Exception:
        sy = date.today().year
    ey = date.today().year
    if sy > ey:
        sy = ey
    return list(range(sy, ey + 1))


def _open_settings_popup(parent_window):
    cur_iso = get_start_date_iso()
    if not cur_iso:
        cur_iso = default_start_date_iso()

    # budgets
    years = _years_for_lookback(cur_iso)
    saved = ch_store.load_offering_budgets() or {}

    budget_rows = []
    for y in years:
        key = f"-BUD_{y}-"
        v = saved.get(y)
        disp = fmt_money_2dp(str(v)) if v is not None else ""
        budget_rows.append(
            [
                sg.Text(str(y), size=(6, 1)),
                sg.Text("$", size=(2, 1)),
                sg.Input(disp, key=key, size=(16, 1), justification="right"),
            ]
        )

    budgets_block = sg.Frame(
        "Offering annual budget (by year)",
        [[
            sg.Column(
                budget_rows if budget_rows else [[sg.Text("No years in range.")]],
                scrollable=True,
                vertical_scroll_only=True,
                size=(420, 260),
                expand_x=True,
            )
        ]],
        **frame_kwargs(card=True),
        expand_x=True,
    )

    layout = [
        [sg.Text("Settings", font=("Segoe UI", 14, "bold"))],

        [sg.Frame(
            "Look back start date",
            [[
                sg.Input(cur_iso, key="-SET_START_DATE-", size=(14, 1), readonly=True),
                _calendar_button_safe(
                    button_text="Pick Date",
                    target="-SET_START_DATE-",
                    format="%Y-%m-%d",
                    close_when_date_chosen=True,
                    no_titlebar=False,
                ),
                sg.Push(),
                sg.Text("Tip: pick any day. Attendance auto-fills Sundays from that date.",
                        text_color=COLORS.get("text_muted", "#444444")),
            ]],
            **frame_kwargs(card=True),
            expand_x=True,
        )],

        [budgets_block],

        [sg.Push(), sg.Button("Format Budgets", key="-SET_FMT_BUD-"),
         sg.Button("Save", key="-SET_SAVE-"), sg.Button("Cancel", key="-SET_CANCEL-")],
        [sg.Text("", key="-SET_STATUS-", text_color=COLORS.get("text_ok", "#0F5132"))],
    ]

    win = sg.Window(
        "Settings",
        layout,
        modal=True,
        keep_on_top=True,
        resizable=True,
        size=(680, 520),
        finalize=True,
    )

    try:
        while True:
            ev, vals = win.read()
            if ev in (sg.WIN_CLOSED, "-SET_CANCEL-"):
                break

            if ev == "-SET_FMT_BUD-":
                # pretty-format all budget inputs to dollars/cents
                for y in years:
                    k = f"-BUD_{y}-"
                    try:
                        win[k].update(fmt_money_2dp(vals.get(k, "")))
                    except Exception:
                        pass
                continue

            if ev == "-SET_SAVE-":
                picked = (vals.get("-SET_START_DATE-") or "").strip()
                iso = parse_any_date_to_iso(picked)
                if not iso:
                    win["-SET_STATUS-"].update("Pick a date first.")
                    continue

                if not set_start_date_iso(iso):
                    win["-SET_STATUS-"].update("Save error: could not persist lookback date.")
                    continue

                # budgets by year
                out = {}
                for y in years:
                    k = f"-BUD_{y}-"
                    raw = (vals.get(k) or "").strip()
                    if not raw:
                        continue
                    fv = _money_to_float(raw)
                    if fv is None:
                        win["-SET_STATUS-"].update(f"Budget format error for {y}.")
                        out = None
                        break
                    out[y] = float(fv)

                if out is None:
                    continue

                try:
                    ch_store.save_offering_budgets(out)
                except Exception:
                    win["-SET_STATUS-"].update("Save error: could not persist budgets.")
                    continue

                # reformat inputs so it looks professional after save
                for y in years:
                    k = f"-BUD_{y}-"
                    try:
                        win[k].update(fmt_money_2dp(vals.get(k, "")))
                    except Exception:
                        pass

                win["-SET_STATUS-"].update(f"Saved: {iso_to_pretty_date(iso)}")

                # ✅ No imports. Ask the main loop to refresh tabs.
                try:
                    parent_window.write_event_value("-CH_REFRESH_ALL-", {"source": "dashboard_settings"})
                except Exception:
                    # If write_event_value isn't available, just fall back to no-op.
                    pass

                break

            if ev == "-SET_CAL_FALLBACK-":
                sg.popup_ok("Calendar button not available in this build.", keep_on_top=True)

    finally:
        try:
            win.close()
        except Exception:
            pass


def handle_dashboard_event(ev, window) -> bool:
    if ev == "-OPENFOLDER-":
        _ok, msg = open_app_folder()
        try:
            window["-STATUS-"].update(msg)
        except Exception:
            pass
        return True

    if ev == "-SETTINGS-":
        _open_settings_popup(window)
        try:
            window["-LOOKBACK_LABEL-"].update(iso_to_pretty_date(get_start_date_iso() or ""))
        except Exception:
            pass
        return True

    return False
