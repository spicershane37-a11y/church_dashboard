# ch_ui.py
# App shell: window build + event loop.

from __future__ import annotations

import ch_store
from ch_ui_shared import sg, apply_global_theme, COLORS, FONT

from ch_dashboard import build_dashboard_layout, handle_dashboard_event
from ch_attendance import build_attendance_layout, handle_attendance_event, refresh_attendance
from ch_offerings import build_offerings_layout, handle_offerings_event, refresh_offerings
from ch_baptisms import build_baptisms_layout, handle_baptisms_event, refresh_baptisms

from ch_baptisms_analytics import handle_baptisms_analytics_event


def _build_window(app_version: str = "0.1.0"):
    if callable(apply_global_theme):
        try:
            apply_global_theme()
        except Exception:
            pass

    ch_store.ensure_app_files()

    header = [
        sg.Text(
            "Church Dashboard",
            font=FONT["xl"],
            text_color=COLORS.get("brand", "#2E7D32"),
            background_color=COLORS["bg_app"],
            pad=(0, 0),
        ),
        sg.Push(background_color=COLORS["bg_app"]),
    ]

    attendance_mount = sg.Column(
        [[sg.Text("Loading…", background_color=COLORS["bg_app"], text_color=COLORS.get("brand", "#2E7D32"))]],
        key="-ATT_MOUNT-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    offering_mount = sg.Column(
        [[sg.Text("Loading…", background_color=COLORS["bg_app"], text_color=COLORS.get("brand", "#2E7D32"))]],
        key="-OFF_MOUNT-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    baptisms_mount = sg.Column(
        [[sg.Text("Loading…", background_color=COLORS["bg_app"], text_color=COLORS.get("brand", "#2E7D32"))]],
        key="-BAP_MOUNT-",
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        element_justification="left",
    )

    dashboard_layout = build_dashboard_layout()
    attendance_layout = build_attendance_layout(attendance_mount)
    offerings_layout = build_offerings_layout(offering_mount)
    baptisms_layout = build_baptisms_layout(baptisms_mount)

    tabs = sg.TabGroup(
        [[
            sg.Tab("Dashboard", dashboard_layout, background_color=COLORS["bg_app"], pad=(0, 0), element_justification="left"),
            sg.Tab("Attendance", attendance_layout, background_color=COLORS["bg_app"], pad=(0, 0), element_justification="left"),
            sg.Tab("Offering", offerings_layout, background_color=COLORS["bg_app"], pad=(0, 0), element_justification="left"),
            sg.Tab("Baptisms", baptisms_layout, background_color=COLORS["bg_app"], pad=(0, 0), element_justification="left"),
        ]],
        expand_x=True,
        expand_y=True,
        background_color=COLORS["bg_app"],
        pad=(0, 0),
    )

    status_bar = sg.Text(
        "",
        key="-STATUS-",
        text_color=COLORS.get("text_ok", "#0F5132"),
        background_color=COLORS["bg_app"],
        pad=(0, 0),
    )

    layout = [
        header,
        [tabs],
        [status_bar],
    ]

    window = sg.Window(
        f"Church Dashboard {app_version}",
        layout,
        finalize=True,
        resizable=True,
        background_color=COLORS["bg_app"],
        size=(1200, 800),
        enable_close_attempted_event=True,
        margins=(0, 0),
    )

    try:
        window._ch_ctx = {}  # type: ignore[attr-defined]
    except Exception:
        pass

    try:
        refresh_attendance(window)
    except Exception:
        pass

    try:
        refresh_offerings(window)
    except Exception:
        pass

    try:
        refresh_baptisms(window)
    except Exception:
        pass

    return window


def run_event_loop(window) -> int:
    while True:
        ev, vals = window.read(timeout=250)

        if ev in (sg.WINDOW_CLOSE_ATTEMPTED_EVENT, sg.WIN_CLOSED):
            break

        if ev == "-CH_REFRESH_ALL-":
            try:
                refresh_attendance(window)
            except Exception:
                pass
            try:
                refresh_offerings(window)
            except Exception:
                pass
            try:
                refresh_baptisms(window)
            except Exception:
                pass
            continue

        if handle_dashboard_event(ev, window):
            continue

        try:
            if handle_attendance_event(ev, window, vals):
                continue
        except TypeError:
            if handle_attendance_event(ev, window):  # type: ignore[misc]
                continue

        try:
            if handle_offerings_event(ev, window, vals):
                continue
        except TypeError:
            if handle_offerings_event(ev, window):  # type: ignore[misc]
                continue

        try:
            if handle_baptisms_analytics_event(ev, window, vals):
                continue
        except Exception:
            pass

        if handle_baptisms_event(ev, window):
            continue

    try:
        window.close()
    except Exception:
        pass
    return 0


def build_window_and_run(*, app_version: str = "0.1.0", create_only: bool = False, window=None):
    if window is None:
        window = _build_window(app_version=app_version)

    if create_only:
        return window

    return run_event_loop(window)
