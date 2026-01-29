# ch_offerings_analytics.py
# Offering analytics UI (cards + background render + resize-safe PNG caching)

from __future__ import annotations

import io
import threading
from typing import Tuple, Dict, Any, List, Optional

import ch_store
import ch_analytics

from ch_ui_shared import (
    sg, COLORS, frame_kwargs,
    sheet_to_matrix,
    pretty_to_iso_month,
)

# -----------------------
# Public UI element keys (must match layout)
# -----------------------
OFF_YEARLY_TABLE_IMG_KEY = "-OFF_YEARLY_TABLE_IMG-"
OFF_ANALYTICS_STATUS_KEY = "-OFF_ANALYTICS_STATUS-"  # layout removed; kept for compatibility/no-op safety

OFF_AVG_MONTH_TABLE_IMG_KEY = "-OFF_AVG_MONTH_TABLE_IMG-"
OFF_AVG_MONTH_STATUS_KEY = "-OFF_AVG_MONTH_STATUS-"  # layout removed; kept for compatibility/no-op safety

# NEW: average giving per person card
OFF_GPP_TABLE_IMG_KEY = "-OFF_GPP_TABLE_IMG-"
OFF_GPP_STATUS_KEY = "-OFF_GPP_STATUS-"  # layout removed; kept for compatibility/no-op safety

OFF_ANALYTICS_DONE_EVENT = "-OFF_ANALYTICS_DONE-"
_OFF_ANALYTICS_RESIZE_EVENT = "-OFF_ANALYTICS_RESIZE-"

# -----------------------
# ctx keys (stored in window._ch_ctx)
# -----------------------
OFF_SHEET_KEY = "off_sheet"
OFF_HEADERS_KEY = "off_headers"

_OFF_ANALYTICS_AFTER_ID_KEY = "off_analytics_after_id"
_OFF_ANALYTICS_GEN_KEY = "off_analytics_gen"
_OFF_ANALYTICS_BUSY_KEY = "off_analytics_busy"
_OFF_ANALYTICS_RERUN_KEY = "off_analytics_rerun"

_OFF_ANALYTICS_ALIGN_WIRED_KEY = "off_analytics_align_wired"
_OFF_ANALYTICS_RESIZE_WIRED_KEY = "off_analytics_resize_wired"
_OFF_RESIZE_AFTER_ID_KEY = "off_resize_after_id"

# Cache raw PNG bytes (refit on resize without recompute)
_OFF_RAW_YEARLY_TABLE_KEY = "off_raw_yearly_table_png"
_OFF_RAW_AVG_MONTH_TABLE_KEY = "off_raw_avg_month_table_png"
_OFF_RAW_GPP_TABLE_KEY = "off_raw_gpp_table_png"

# -----------------------
# Optional Pillow (PNG scaling + border/pad)
# -----------------------
try:
    from PIL import Image  # type: ignore
    from PIL import ImageOps  # type: ignore
    _PIL_OK = True
except Exception:
    Image = None  # type: ignore
    ImageOps = None  # type: ignore
    _PIL_OK = False

# -----------------------
# Optional matplotlib (render lives HERE for consistent card look)
# -----------------------
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # type: ignore
except Exception:
    plt = None  # type: ignore

_MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# ============================================================
# PNG RENDER HELPERS (UNIFORM TITLES + SPACING)
# ============================================================

_TITLE_FONT_PTS = 20
_TITLE_Y = 0.985        # title closer to top
_TITLE_TOP = 0.86

_STD_CARD_W_IN = 9.5
_STD_DPI = 120

_L = 0.06
_R = 0.98
_B_TABLE = 0.08

_PNG_BOTTOM_PAD_PX = 6
_PNG_BORDER_PX = 1

# Gray header shading
_HEADER_FACE_COLOR = "#E5E7EB"


def _apply_title_fig(fig, title: str, *, title_y: float | None = None) -> None:
    if not title:
        return
    try:
        fig.suptitle(
            title,
            fontweight="bold",
            fontsize=float(_TITLE_FONT_PTS),
            x=0.5,
            y=float(title_y if title_y is not None else _TITLE_Y),
            ha="center",
            va="top",
        )
    except Exception:
        pass


def _fig_to_png_bytes(fig, *, dpi: int = _STD_DPI) -> bytes:
    if plt is None:
        return b""
    buf = io.BytesIO()
    try:
        fig.savefig(
            buf,
            format="png",
            dpi=int(dpi),
            bbox_inches=None,
            pad_inches=0.0,
            facecolor="white",
        )
    finally:
        try:
            plt.close(fig)
        except Exception:
            pass
    return buf.getvalue()


def _render_table_png(
    *,
    title: str,
    col_labels: List[str],
    cell_text: List[List[str]],
    dpi: int = _STD_DPI,
    font_size: int = 10,
    fig_w_in: float = _STD_CARD_W_IN,
    header_font_size: int | None = None,
    body_font_size: int | None = None,
    scale_y: float = 1.25,
    body_pad: float = 0.02,
    auto_shrink_body: bool = False,
    min_body_font_size: int = 7,
    fig_h_in: float | None = None,
    title_top: float | None = None,
    title_y: float | None = None,
) -> bytes:
    if plt is None:
        return b""
    try:
        nrows = max(1, len(cell_text))
        ncols = max(1, len(col_labels))

        # Fixed width, variable height.
        if fig_h_in is not None:
            h_in = float(fig_h_in)
        else:
            if nrows <= 1:
                h_in = 2.0
            else:
                h_in = max(2.2, 0.38 * nrows + 1.35)

        fig, ax = plt.subplots(figsize=(float(fig_w_in), float(h_in)))
        ax.axis("off")

        has_title = bool((title or "").strip())
        if has_title:
            _apply_title_fig(fig, title, title_y=title_y)
            fig.subplots_adjust(
                left=_L,
                right=_R,
                top=float(title_top if title_top is not None else _TITLE_TOP),
                bottom=_B_TABLE,
            )
        else:
            fig.subplots_adjust(left=_L, right=_R, top=0.96, bottom=_B_TABLE)

        tbl = ax.table(
            cellText=cell_text,
            colLabels=col_labels,
            cellLoc="center",
            colLoc="center",
            bbox=[0.0, 0.0, 1.0, 1.0],
        )

        tbl.auto_set_font_size(False)
        tbl.set_fontsize(int(font_size))
        tbl.scale(1.0, float(scale_y))

        hf = int(header_font_size) if header_font_size is not None else int(font_size)
        bf = int(body_font_size) if body_font_size is not None else int(font_size)

        # Optional: auto-shrink body font to fit long values (helps $100,000+).
        if auto_shrink_body:
            max_len = 0
            for row in cell_text or []:
                for s in (row or []):
                    ss = str(s or "")
                    if len(ss) > max_len:
                        max_len = len(ss)

            # tighter per-column char budget when there are lots of columns
            if ncols >= 11:
                target_chars = 10
            elif ncols >= 9:
                target_chars = 11
            else:
                target_chars = 12

            if max_len > 0:
                shrink = min(1.0, float(target_chars) / float(max_len))
                bf2 = int(round(float(bf) * shrink))
                bf = max(int(min_body_font_size), min(int(bf), int(bf2)))

        for (r, _c), cell in tbl.get_celld().items():
            cell.set_linewidth(0.6)

            # tighter padding = more usable width inside the cell
            try:
                cell.PAD = float(body_pad)
            except Exception:
                pass

            if r == 0:
                try:
                    cell.set_facecolor(_HEADER_FACE_COLOR)
                except Exception:
                    pass
                cell.set_text_props(weight="bold")
                try:
                    cell.get_text().set_fontsize(int(hf))
                except Exception:
                    pass
                cell.set_linewidth(1.0)
            else:
                try:
                    cell.get_text().set_fontsize(int(bf))
                except Exception:
                    pass

        return _fig_to_png_bytes(fig, dpi=dpi)
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return b""


def _money_2dp(v: Any) -> str:
    if v is None:
        return ""
    try:
        return f"${float(v):,.2f}"
    except Exception:
        return ""


def _pct_1dp(v: Any) -> str:
    if v is None:
        return ""
    try:
        return f"{(float(v) * 100.0):.1f}%"
    except Exception:
        return ""


def _render_yearly_budget_vs_actual_table_png(yearly: Dict[str, Any], *, max_years: int = 12) -> bytes:
    if not yearly or not yearly.get("ok"):
        return b""
    rows_in: List[Dict[str, Any]] = list(yearly.get("rows") or [])
    if not rows_in:
        return b""

    rows_in = rows_in[-int(max_years):]
    table_rows: List[List[str]] = []
    for r in rows_in:
        table_rows.append([
            str(r.get("year", "")),
            _money_2dp(r.get("budget")),
            _money_2dp(r.get("actual")),
            _money_2dp(r.get("diff")),
            _pct_1dp(r.get("pct")),
        ])

    return _render_table_png(
        title="Yearly Offering (Budget vs Actual)",
        col_labels=["Year", "Budget", "Actual", "Diff", "% Diff"],
        cell_text=table_rows,
        dpi=_STD_DPI,
        font_size=10,
        header_font_size=10,
        body_font_size=10,
        scale_y=1.25,
        body_pad=0.03,
        fig_w_in=float(_STD_CARD_W_IN),
    )


def _render_avg_offering_by_calendar_month_table_png(avg_stats: Dict[str, Any]) -> bytes:
    if not avg_stats or not avg_stats.get("ok"):
        return b""
    rows_in: List[Dict[str, Any]] = list(avg_stats.get("rows") or [])
    if not rows_in:
        return b""

    # Calendar order if month_num exists
    try:
        rows_in = sorted(rows_in, key=lambda r: int(r.get("month_num") or 0))
    except Exception:
        pass

    month_labels: List[str] = []
    avg_row: List[str] = []
    for r in rows_in:
        month_labels.append(str(r.get("month_name", "")))
        avg_row.append(_money_2dp(r.get("avg")))

    # Horizontal table: months across the top, one row of averages.
    return _render_table_png(
        title="Average Offering By Month",
        col_labels=month_labels,
        cell_text=[avg_row],
        dpi=_STD_DPI,
        font_size=10,
        header_font_size=10,
        body_font_size=8,      # small numbers baseline
        scale_y=0.80,          # shorter row heights to match the card above
        body_pad=0.003,        # tighter padding helps large $ values fit
        auto_shrink_body=True,
        min_body_font_size=7,
        fig_w_in=float(_STD_CARD_W_IN),
        fig_h_in=1.75,
        title_top=0.70,
        title_y=0.985,
    )


# ============================================================
# Average Giving Per Person (Weekly) — RENDER ONLY (compute is in ch_analytics)
# ============================================================

def _render_giving_per_person_weekly_horizontal_png(stats: Dict[str, Any], *, max_years: int = 12) -> bytes:
    """
    Horizontal table:
      header = years (plus "All Years")
      row    = avg $/person/week
    """
    if not stats or not stats.get("ok"):
        return b""

    rows_in: List[Dict[str, Any]] = list(stats.get("rows") or [])
    if not rows_in:
        return b""

    rows_in = rows_in[-int(max_years):]

    years: List[str] = []
    vals: List[str] = []

    for r in rows_in:
        years.append(str(r.get("year", "")))

        # Be tolerant of key naming coming from analytics:
        v = (
            r.get("avg_per_person_weekly")
            if r.get("avg_per_person_weekly") is not None
            else r.get("giving_per_person_weekly")
        )
        vals.append(_money_2dp(v))

    overall = (
        stats.get("overall_avg_per_person_weekly")
        if stats.get("overall_avg_per_person_weekly") is not None
        else stats.get("overall_avg")
    )

    years.append("All Years")
    vals.append(_money_2dp(overall))

    return _render_table_png(
        title="Average Giving Per Person (Weekly)",
        col_labels=years,
        cell_text=[vals],
        dpi=_STD_DPI,
        font_size=10,
        header_font_size=10,
        body_font_size=8,
        scale_y=0.80,
        body_pad=0.003,
        auto_shrink_body=True,
        min_body_font_size=7,
        fig_w_in=float(_STD_CARD_W_IN),
        fig_h_in=1.75,
        title_top=0.70,
        title_y=0.985,
    )


# ============================================================
# UI cards (Frames)
# ============================================================

def build_offerings_analytics_cards():
    def _card_yearly_table():
        img = sg.Image(data=b"", key=OFF_YEARLY_TABLE_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        return sg.Frame(
            "",
            [[img]],
            **frame_kwargs(),
            expand_x=True,
            pad=(0, 0),
            element_justification="center",
        )

    def _card_avg_giving_by_month():
        img = sg.Image(data=b"", key=OFF_AVG_MONTH_TABLE_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        return sg.Frame(
            "",
            [[img]],
            **frame_kwargs(),
            expand_x=True,
            pad=(0, 0),
            element_justification="center",
        )

    def _card_giving_per_person():
        img = sg.Image(data=b"", key=OFF_GPP_TABLE_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        return sg.Frame(
            "",
            [[img]],
            **frame_kwargs(),
            expand_x=True,
            pad=(0, 0),
            element_justification="center",
        )

    return [
        [_card_yearly_table()],
        [_card_avg_giving_by_month()],
        [_card_giving_per_person()],
    ]


def build_offerings_analytics_panel(*, size: Tuple[int, int] = (360, 900)):
    cards_stack = build_offerings_analytics_cards()
    analytics_scroll = sg.Column(
        cards_stack,
        key="-OFF_ANALYTICS_SCROLL-",
        scrollable=True,
        vertical_scroll_only=True,
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        size=size,
        element_justification="center",
    )

    # REMOVE "Analytics" frame title so there is no extra top band
    return sg.Frame(
        "",
        [[analytics_scroll]],
        **frame_kwargs(),
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        element_justification="center",
    )


# ============================================================
# Tk wiring (align + resize watch)
# ============================================================

def _after_cancel(window, after_id) -> None:
    try:
        if after_id:
            window.TKroot.after_cancel(after_id)
    except Exception:
        pass


def wire_offerings_analytics_center_align(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_OFF_ANALYTICS_ALIGN_WIRED_KEY):
        return

    for k in (OFF_YEARLY_TABLE_IMG_KEY, OFF_AVG_MONTH_TABLE_IMG_KEY, OFF_GPP_TABLE_IMG_KEY):
        try:
            if k in window.AllKeysDict:
                w = window[k].Widget  # Tk Label
                try:
                    w.configure(anchor="center", justify="center")
                except Exception:
                    pass
        except Exception:
            pass

    ctx[_OFF_ANALYTICS_ALIGN_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


def wire_offerings_analytics_resize_watch(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_OFF_ANALYTICS_RESIZE_WIRED_KEY):
        return
    if "-OFF_ANALYTICS_SCROLL-" not in getattr(window, "AllKeysDict", {}):
        return
    try:
        w = window["-OFF_ANALYTICS_SCROLL-"].Widget
    except Exception:
        return

    def _on_cfg(_evt=None):
        try:
            window.write_event_value(_OFF_ANALYTICS_RESIZE_EVENT, True)
        except Exception:
            pass

    try:
        w.bind("<Configure>", _on_cfg, add="+")
    except Exception:
        pass

    ctx[_OFF_ANALYTICS_RESIZE_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


# ============================================================
# PNG fit + decorate helpers
# ============================================================

def _safe_update_img(window, key: str, data: bytes):
    try:
        if key in window.AllKeysDict:
            window[key].update(data=data)
    except Exception:
        pass


def _safe_update_text(window, key: str, text: str):
    # Status rows removed from layout; keep this no-op-safe
    try:
        if key in window.AllKeysDict:
            window[key].update(text or "")
    except Exception:
        pass


def _contents_changed(window) -> None:
    try:
        if "-OFF_ANALYTICS_SCROLL-" not in getattr(window, "AllKeysDict", {}):
            return

        col = window["-OFF_ANALYTICS_SCROLL-"]
        try:
            col.Widget.update_idletasks()
        except Exception:
            pass
        try:
            col.contents_changed()
        except Exception:
            pass

        def _late():
            try:
                col.Widget.update_idletasks()
            except Exception:
                pass
            try:
                col.contents_changed()
            except Exception:
                pass

        try:
            window.TKroot.after(80, _late)
        except Exception:
            _late()
    except Exception:
        pass


def _get_target_width_px(window, *, fallback: int = 360) -> int:
    try:
        if "-OFF_ANALYTICS_SCROLL-" in window.AllKeysDict:
            w = window["-OFF_ANALYTICS_SCROLL-"].Widget
            ww = int(w.winfo_width() or 0)
            if ww > 120:
                return max(120, ww - 8)
    except Exception:
        pass
    return int(fallback)


def _fit_png_to_width(png: bytes, target_w: int) -> bytes:
    if (not png) or (not _PIL_OK) or (target_w <= 0):
        return png or b""
    try:
        im = Image.open(io.BytesIO(png))
        w, h = im.size
        if w <= 0 or h <= 0:
            return png
        if abs(int(w) - int(target_w)) <= 2:
            return png

        scale = float(target_w) / float(w)
        new_w = int(max(1, round(w * scale)))
        new_h = int(max(1, round(h * scale)))

        im2 = im.resize((new_w, new_h), resample=Image.LANCZOS)
        out = io.BytesIO()
        im2.save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return png


def _decorate_png(
    png: bytes,
    *,
    bottom_pad_px: int,
    border_px: int,
    border_edges: Tuple[int, int, int, int],  # (left, top, right, bottom)
) -> bytes:
    if (not png) or (not _PIL_OK):
        return png or b""
    try:
        im = Image.open(io.BytesIO(png))
        im = im.convert("RGBA")

        bp = max(0, int(bottom_pad_px or 0))
        if bp > 0:
            w, h = im.size
            base = Image.new("RGBA", (w, h + bp), (255, 255, 255, 255))
            base.paste(im, (0, 0))
            im = base

        l, t, r, b = border_edges
        bl = int(border_px) if l else 0
        bt = int(border_px) if t else 0
        br = int(border_px) if r else 0
        bb = int(border_px) if b else 0

        if bl or bt or br or bb:
            im = ImageOps.expand(im, border=(bl, bt, br, bb), fill=(0, 0, 0, 255))

        out = io.BytesIO()
        im.save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return png


def _apply_images_from_cache(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    target_w = _get_target_width_px(window, fallback=360)

    raw_yearly = ctx.get(_OFF_RAW_YEARLY_TABLE_KEY) or b""
    raw_avg = ctx.get(_OFF_RAW_AVG_MONTH_TABLE_KEY) or b""
    raw_gpp = ctx.get(_OFF_RAW_GPP_TABLE_KEY) or b""

    yearly_fit = _fit_png_to_width(raw_yearly, target_w)
    yearly_fit = _decorate_png(
        yearly_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 1, 1, 1),
    )
    _safe_update_img(window, OFF_YEARLY_TABLE_IMG_KEY, yearly_fit)

    avg_fit = _fit_png_to_width(raw_avg, target_w)
    avg_fit = _decorate_png(
        avg_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 0, 1, 1),
    )
    _safe_update_img(window, OFF_AVG_MONTH_TABLE_IMG_KEY, avg_fit)

    gpp_fit = _fit_png_to_width(raw_gpp, target_w)
    gpp_fit = _decorate_png(
        gpp_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 0, 1, 1),
    )
    _safe_update_img(window, OFF_GPP_TABLE_IMG_KEY, gpp_fit)

    _contents_changed(window)


# ============================================================
# Worker compute (compute in ch_analytics, render in THIS FILE)
# ============================================================

def _compute_analytics_images(headers: list[str], rows_oldest: list[list[str]]):
    yearly_png = b""
    avg_png = b""
    gpp_png = b""
    yearly_err = ""
    avg_err = ""
    gpp_err = ""

    try:
        yearly = ch_analytics.compute_yearly_offering_budget_vs_actual(
            headers=list(headers),
            rows_oldest=rows_oldest,
            pretty_to_iso_month_fn=lambda s: (pretty_to_iso_month(s) or ""),
        )
        yearly_png = _render_yearly_budget_vs_actual_table_png(yearly, max_years=12) or b""
    except Exception as e:
        yearly_err = str(e)

    # attendance matrix for the offering-derived analytics
    att_rows = []
    try:
        att_rows = ch_store.load_attendance_matrix()
    except Exception:
        att_rows = []

    try:
        complete_months = ch_analytics.compute_complete_months_from_attendance(
            headers=list(ch_store.ATTENDANCE_FIELDS),
            rows_oldest=att_rows or [],
            pretty_to_iso_date_fn=None,
        )

        avg_stats = ch_analytics.compute_average_offering_by_calendar_month(
            headers=list(headers),
            rows_oldest=rows_oldest,
            pretty_to_iso_month_fn=lambda s: (pretty_to_iso_month(s) or ""),
            complete_months=complete_months,
        )
        avg_png = _render_avg_offering_by_calendar_month_table_png(avg_stats) or b""
    except Exception as e:
        avg_err = str(e)

    try:
        fn = getattr(ch_analytics, "compute_avg_giving_per_person_weekly_by_year", None)
        if not callable(fn):
            raise AttributeError("Missing ch_analytics.compute_avg_giving_per_person_weekly_by_year()")

        gpp_stats = fn(
            offering_headers=list(headers),
            offering_rows_oldest=rows_oldest,
            pretty_to_iso_month_fn=lambda s: (pretty_to_iso_month(s) or ""),
            attendance_headers=list(ch_store.ATTENDANCE_FIELDS),
            attendance_rows_oldest=att_rows or [],
            pretty_to_iso_date_fn=None,
        )
        gpp_png = _render_giving_per_person_weekly_horizontal_png(gpp_stats, max_years=12) or b""
    except Exception as e:
        gpp_err = str(e)

    return yearly_png, yearly_err, avg_png, avg_err, gpp_png, gpp_err


# ============================================================
# Debounced scheduling
# ============================================================

def schedule_offerings_analytics(window, *, delay_ms: int = 900) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    _after_cancel(window, ctx.get(_OFF_ANALYTICS_AFTER_ID_KEY))

    def _kickoff():
        wire_offerings_analytics_center_align(window)
        wire_offerings_analytics_resize_watch(window)

        ctx2 = getattr(window, "_ch_ctx", {}) or {}
        ctx2[_OFF_ANALYTICS_AFTER_ID_KEY] = None

        needed = (OFF_YEARLY_TABLE_IMG_KEY, OFF_AVG_MONTH_TABLE_IMG_KEY, OFF_GPP_TABLE_IMG_KEY)
        try:
            if not all((k in window.AllKeysDict) for k in needed):
                return
        except Exception:
            return

        sheet = ctx2.get(OFF_SHEET_KEY)
        headers = ctx2.get(OFF_HEADERS_KEY) or list(ch_store.OFFERING_FIELDS)

        if sheet is None:
            _safe_update_img(window, OFF_YEARLY_TABLE_IMG_KEY, b"")
            _safe_update_text(window, OFF_ANALYTICS_STATUS_KEY, "")
            _safe_update_img(window, OFF_AVG_MONTH_TABLE_IMG_KEY, b"")
            _safe_update_text(window, OFF_AVG_MONTH_STATUS_KEY, "")
            _safe_update_img(window, OFF_GPP_TABLE_IMG_KEY, b"")
            _safe_update_text(window, OFF_GPP_STATUS_KEY, "")
            return

        if ctx2.get(_OFF_ANALYTICS_BUSY_KEY):
            ctx2[_OFF_ANALYTICS_RERUN_KEY] = True
            try:
                window._ch_ctx = ctx2  # type: ignore[attr-defined]
            except Exception:
                pass
            return

        snap = sheet_to_matrix(sheet, len(headers))
        rows_oldest = list(reversed(snap or []))

        gen = int(ctx2.get(_OFF_ANALYTICS_GEN_KEY) or 0) + 1
        ctx2[_OFF_ANALYTICS_GEN_KEY] = gen
        ctx2[_OFF_ANALYTICS_BUSY_KEY] = True
        ctx2[_OFF_ANALYTICS_RERUN_KEY] = False

        try:
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass

        def worker(gen_id: int, headers_copy: list[str], rows_copy: list[list[str]]):
            yearly_png, yearly_err, avg_png, avg_err, gpp_png, gpp_err = _compute_analytics_images(headers_copy, rows_copy)
            try:
                window.write_event_value(
                    OFF_ANALYTICS_DONE_EVENT,
                    (gen_id, yearly_png, yearly_err, avg_png, avg_err, gpp_png, gpp_err),
                )
            except Exception:
                pass

        threading.Thread(target=worker, args=(gen, list(headers), rows_oldest), daemon=True).start()

    try:
        ctx[_OFF_ANALYTICS_AFTER_ID_KEY] = window.TKroot.after(int(delay_ms), _kickoff)
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        _kickoff()


def update_offerings_analytics(window) -> None:
    schedule_offerings_analytics(window, delay_ms=0)


# ============================================================
# Event handler (main loop)
# ============================================================

def handle_offerings_analytics_event(ev, window, vals=None) -> bool:
    if ev == _OFF_ANALYTICS_RESIZE_EVENT:
        ctx = getattr(window, "_ch_ctx", {}) or {}
        _after_cancel(window, ctx.get(_OFF_RESIZE_AFTER_ID_KEY))

        def _do_refit():
            ctx2 = getattr(window, "_ch_ctx", {}) or {}
            ctx2[_OFF_RESIZE_AFTER_ID_KEY] = None
            try:
                window._ch_ctx = ctx2  # type: ignore[attr-defined]
            except Exception:
                pass
            wire_offerings_analytics_center_align(window)
            _apply_images_from_cache(window)
            _contents_changed(window)

        try:
            ctx[_OFF_RESIZE_AFTER_ID_KEY] = window.TKroot.after(120, _do_refit)
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            _do_refit()

        return True

    if ev != OFF_ANALYTICS_DONE_EVENT:
        return False

    wire_offerings_analytics_center_align(window)
    wire_offerings_analytics_resize_watch(window)

    payload = None
    try:
        payload = (vals or {}).get(OFF_ANALYTICS_DONE_EVENT)
    except Exception:
        payload = None

    if not payload:
        return True

    try:
        gen_id, yearly_png, yearly_err, avg_png, avg_err, gpp_png, gpp_err = payload
    except Exception:
        return True

    ctx = getattr(window, "_ch_ctx", {}) or {}
    cur_gen = int(ctx.get(_OFF_ANALYTICS_GEN_KEY) or 0)
    if int(gen_id) != cur_gen:
        return True

    ctx[_OFF_RAW_YEARLY_TABLE_KEY] = yearly_png or b""
    ctx[_OFF_RAW_AVG_MONTH_TABLE_KEY] = avg_png or b""
    ctx[_OFF_RAW_GPP_TABLE_KEY] = gpp_png or b""

    # status rows removed, but keep these calls safe in case keys exist elsewhere
    _safe_update_text(window, OFF_ANALYTICS_STATUS_KEY, yearly_err or "")
    _safe_update_text(window, OFF_AVG_MONTH_STATUS_KEY, avg_err or "")
    _safe_update_text(window, OFF_GPP_STATUS_KEY, gpp_err or "")

    ctx[_OFF_ANALYTICS_BUSY_KEY] = False
    rerun = bool(ctx.get(_OFF_ANALYTICS_RERUN_KEY))
    ctx[_OFF_ANALYTICS_RERUN_KEY] = False

    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass

    _apply_images_from_cache(window)
    _contents_changed(window)

    if rerun:
        schedule_offerings_analytics(window, delay_ms=150)

    return True




