# ch_attendance_analytics.py
# Attendance analytics UI (cards + background render)
#
# Key behavior:
# - PNGs are fit to the CURRENT analytics pane width.
# - Titles live INSIDE the PNGs (NOT in the PSG layout).
# - Bottom table:
#   1) Yearly Total Attendance (full years), Years across the top (NO averaging/fill)

from __future__ import annotations

import io
import threading
from datetime import date, datetime
from typing import Optional, Tuple, Dict, Any, List

import ch_store
import ch_analytics

from ch_ui_shared import (
    sg, COLORS, frame_kwargs,
    sheet_to_matrix,
)

# -----------------------
# Public UI element keys
# -----------------------
ATT_MONTHLY_CHART_IMG_KEY = "-ATT_MONTHLY_CHART_IMG-"
ATT_MONTHLY_TABLE_IMG_KEY = "-ATT_MONTHLY_TABLE_IMG-"
ATT_YEARLY_CHART_IMG_KEY = "-ATT_YEARLY_CHART_IMG-"
ATT_YEARLY_TOTALS_TABLE_IMG_KEY = "-ATT_YEARLY_TOTALS_TABLE_IMG-"    # yearly totals (years across)

ATT_ANALYTICS_DONE_EVENT = "-ATT_ANALYTICS_DONE-"
_ATT_ANALYTICS_RESIZE_EVENT = "-ATT_ANALYTICS_RESIZE-"

# -----------------------
# ctx keys (stored in window._ch_ctx)
# -----------------------
ATT_SHEET_KEY = "att_sheet"
ATT_HEADERS_KEY = "att_headers"

_ATT_ANALYTICS_AFTER_ID_KEY = "att_analytics_after_id"
_ATT_ANALYTICS_GEN_KEY = "att_analytics_gen"
_ATT_ANALYTICS_BUSY_KEY = "att_analytics_busy"
_ATT_ANALYTICS_RERUN_KEY = "att_analytics_rerun"

_ATT_ANALYTICS_ALIGN_WIRED_KEY = "att_analytics_align_wired"
_ATT_ANALYTICS_RESIZE_WIRED_KEY = "att_analytics_resize_wired"
_ATT_RESIZE_AFTER_ID_KEY = "att_resize_after_id"

# Cache raw PNG bytes (refit on resize without recompute)
_ATT_RAW_MONTHLY_CHART_KEY = "att_raw_monthly_chart_png"
_ATT_RAW_MONTHLY_TABLE_KEY = "att_raw_monthly_table_png"
_ATT_RAW_YEARLY_CHART_KEY = "att_raw_yearly_chart_png"
_ATT_RAW_YEARLY_TOTALS_TABLE_KEY = "att_raw_yearly_totals_table_png"  # years across

# Do NOT shrink yearly chart; user wants it to fill container
_YEARLY_CHART_WIDTH_SCALE = 1.00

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
# Optional matplotlib (attendance PNG render lives HERE now)
# -----------------------
try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # type: ignore
except Exception:
    plt = None  # type: ignore


_NO_COUNT_TOKENS = {
    "", "no count", "nocount", "no-count", "no_count",
    "n/a", "na", "none", "-", "--",
}

_MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# -----------------------
# Date parsing (tolerant)
# -----------------------
def _parse_iso_date(s: str) -> Optional[date]:
    s = (s or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except Exception:
            return None
    return None


def _pretty_to_iso(s: str) -> Optional[str]:
    s = (s or "").strip()
    if not s:
        return None

    d = _parse_iso_date(s)
    if d is not None:
        return d.strftime("%Y-%m-%d")

    try:
        d2 = datetime.strptime(s, "%m/%d/%Y").date()
        return d2.strftime("%Y-%m-%d")
    except Exception:
        pass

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


# ============================================================
# ATTENDANCE PNG RENDER HELPERS (UNIFORM TITLES + SPACING)
# ============================================================

# ONE true title style (same for every attendance PNG)
_TITLE_FONT_PTS = 20          # keep bold + consistent across charts/tables
_TITLE_Y = 0.965              # figure-relative Y for title placement
_TITLE_TOP = 0.86             # subplots top when a title exists (controls whitespace under title)

# Figure sizing baseline (IMPORTANT for title-size consistency after "fit to pane width")
_STD_CARD_W_IN = 9.5
_STD_DPI = 120

# Charts/table margins (consistent across all renders)
_L = 0.08
_R = 0.98
_B_CHART = 0.14
_B_TABLE = 0.08

# Per-image "card" decoration:
# - small white bottom breathing room
# - thin black border line
_PNG_BOTTOM_PAD_PX = 6
_PNG_BORDER_PX = 1


def _apply_title_fig(fig, title: str) -> None:
    if not title:
        return
    try:
        fig.suptitle(
            title,
            fontweight="bold",
            fontsize=float(_TITLE_FONT_PTS),
            x=0.5,
            y=float(_TITLE_Y),
            ha="center",
            va="top",
        )
    except Exception:
        pass


def _fig_to_png_bytes(fig, *, dpi: int = _STD_DPI) -> bytes:
    """
    IMPORTANT:
    - Do NOT use bbox_inches="tight" here. It creates variable whitespace
      (especially for tables), which is exactly the "second card has more gap" issue.
    - We control spacing via subplots_adjust only, so every card is uniform.
    """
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
) -> bytes:
    if plt is None:
        return b""
    try:
        nrows = max(1, len(cell_text))
        ncols = max(1, len(col_labels))

        # Height depends on rows, width is FIXED (key for consistent title sizing after scaling).
        h_in = max(2.2, 0.42 * nrows + 1.2)

        fig, ax = plt.subplots(figsize=(float(fig_w_in), float(h_in)))
        ax.axis("off")

        has_title = bool((title or "").strip())
        if has_title:
            _apply_title_fig(fig, title)
            fig.subplots_adjust(left=_L, right=_R, top=_TITLE_TOP, bottom=_B_TABLE)
        else:
            fig.subplots_adjust(left=_L, right=_R, top=0.96, bottom=_B_TABLE)

        # Table fills the axes area (title is figure-level, so no weird gap).
        tbl = ax.table(
            cellText=cell_text,
            colLabels=col_labels,
            cellLoc="center",
            colLoc="center",
            bbox=[0.0, 0.0, 1.0, 1.0],
        )

        tbl.auto_set_font_size(False)
        tbl.set_fontsize(int(font_size))
        tbl.scale(1.0, 1.25)

        for (r, _c), cell in tbl.get_celld().items():
            cell.set_linewidth(0.6)
            if r == 0:
                cell.set_text_props(weight="bold")
                cell.set_linewidth(1.0)

        return _fig_to_png_bytes(fig, dpi=dpi)
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return b""


def _render_monthly_attendance_chart_png(monthly: Dict[str, Any], *, max_years: int = 5, dpi: int = _STD_DPI) -> bytes:
    if plt is None:
        return b""
    try:
        if not monthly or not monthly.get("ok"):
            return b""

        years_all: List[int] = list(monthly.get("years") or [])
        by_year: Dict[int, Dict[int, Optional[float]]] = monthly.get("by_year") or {}
        if not years_all:
            return b""

        years = [int(y) for y in years_all][-int(max_years):]
        if not years:
            return b""

        fig, ax = plt.subplots(figsize=(float(_STD_CARD_W_IN), 3.6))

        _apply_title_fig(fig, "Average Weekly Attendance")
        fig.subplots_adjust(left=_L, right=_R, top=_TITLE_TOP, bottom=_B_CHART)

        xs = list(range(1, 13))
        for y in years:
            ys: List[float] = []
            mask_x: List[int] = []
            for m in xs:
                v = (by_year.get(y, {}) or {}).get(m)
                if v is None:
                    continue
                mask_x.append(m)
                ys.append(float(v))
            if mask_x:
                ax.plot(mask_x, ys, marker="o", linewidth=2, label=str(y))

        ax.set_xticks(xs)
        ax.set_xticklabels(_MONTH_ABBR)
        ax.set_ylabel("Avg weekly total")
        ax.grid(True, linestyle=":", linewidth=0.7, alpha=0.7)
        ax.legend(loc="upper left", fontsize=9, ncol=2)

        return _fig_to_png_bytes(fig, dpi=dpi)
    except Exception:
        return b""


def _render_monthly_attendance_table_png(monthly: Dict[str, Any], *, max_years: int = 6, dpi: int = _STD_DPI) -> bytes:
    try:
        if not monthly or not monthly.get("ok"):
            return b""

        years: List[int] = list(monthly.get("years") or [])
        by_year: Dict[int, Dict[int, Optional[float]]] = monthly.get("by_year") or {}
        year_avg: Dict[int, Optional[float]] = monthly.get("year_avg") or {}
        if not years:
            return b""

        years = years[-int(max_years):]

        cols = ["Year"] + _MONTH_ABBR + ["Avg"]
        rows: List[List[str]] = []

        for y in years:
            rr: List[str] = [str(y)]
            mm = by_year.get(y, {}) or {}
            for m in range(1, 13):
                v = mm.get(m)
                rr.append("" if v is None else f"{float(v):.0f}")
            vavg = year_avg.get(y)
            rr.append("" if vavg is None else f"{float(vavg):.0f}")
            rows.append(rr)

        # IMPORTANT: same title as the chart + same title style + same width baseline.
        return _render_table_png(
            title="Average Weekly Attendance",
            col_labels=cols,
            cell_text=rows,
            dpi=dpi,
            font_size=9,
            fig_w_in=float(_STD_CARD_W_IN),
        )
    except Exception:
        return b""


def _render_yearly_total_attendance_chart_png(yearly: Dict[str, Any], *, max_years: int = 10, dpi: int = _STD_DPI) -> bytes:
    if plt is None:
        return b""
    try:
        if not yearly or not yearly.get("ok"):
            return b""

        years: List[int] = list(yearly.get("years") or [])
        totals: Dict[int, float] = yearly.get("totals") or {}
        if not years:
            return b""

        years = years[-int(max_years):]
        xs_num = list(range(len(years)))
        ys = [float(totals.get(y, 0.0)) for y in years]

        fig, ax = plt.subplots(figsize=(float(_STD_CARD_W_IN), 4.8))

        _apply_title_fig(fig, "Yearly Total Attendance")
        fig.subplots_adjust(left=_L, right=_R, top=_TITLE_TOP, bottom=_B_CHART)

        ax.plot(xs_num, ys, marker="o", linewidth=2)
        ax.set_xticks(xs_num)
        ax.set_xticklabels([str(y) for y in years])

        ax.set_ylabel("Total (sum of weeks)")
        ax.grid(True, axis="y", linestyle=":", linewidth=0.7, alpha=0.7)

        try:
            ax.margins(x=0.02)
        except Exception:
            pass

        try:
            if ys:
                ymin = min(ys)
                ymax = max(ys)
                if ymax > ymin:
                    pad = (ymax - ymin) * 0.08
                    ax.set_ylim(ymin - pad, ymax + pad)
        except Exception:
            pass

        return _fig_to_png_bytes(fig, dpi=dpi)
    except Exception:
        return b""


def _render_yearly_totals_horizontal_png(
    yearly: Dict[str, Any],
    *,
    width_px: int,             # kept for signature compatibility, but we standardize width below
    max_years: int = 10,
    dpi: int = _STD_DPI,
) -> bytes:
    """
    Years across the top; totals on one row.
    Uses SAME title styling + SAME baseline width as other cards.

    FIX:
    - Reserve a bit MORE room for the suptitle (lower 'top')
    - Lower the table bbox slightly so its top border can't run into the title area
    """
    if plt is None:
        return b""
    try:
        if not yearly or (not yearly.get("ok")):
            return b""

        years: List[int] = list(yearly.get("years") or [])
        totals: Dict[int, float] = yearly.get("totals") or {}
        if not years:
            return b""

        years = years[-int(max_years):]
        cols = [str(int(y)) for y in years]
        row = [f"{float(totals.get(int(y), 0.0)):,.0f}" for y in years]

        # FORCE the same baseline width as other cards (fixes "title looks smaller")
        w_in = float(_STD_CARD_W_IN)
        h_in = 1.60

        fig, ax = plt.subplots(figsize=(w_in, h_in))
        ax.axis("off")

        _apply_title_fig(fig, "Yearly Total Attendance")

        # More breathing room for title for THIS compact table
        fig.subplots_adjust(left=0.02, right=0.98, top=0.82, bottom=_B_TABLE)

        # Lower table slightly inside axes so its border never touches the title area
        tbl = ax.table(
            cellText=[row],
            colLabels=cols,
            cellLoc="center",
            colLoc="center",
            bbox=[0.0, 0.02, 1.0, 0.90],
        )
        tbl.auto_set_font_size(False)
        tbl.set_fontsize(10)
        tbl.scale(1.0, 1.32)

        for (r, _c), cell in tbl.get_celld().items():
            cell.set_linewidth(0.8)
            if r == 0:
                cell.set_text_props(weight="bold")
                cell.set_linewidth(1.1)

        return _fig_to_png_bytes(fig, dpi=dpi)
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return b""


# -----------------------
# UI cards
# -----------------------
def build_attendance_analytics_cards():
    def _card_monthly():
        chart = sg.Image(data=b"", key=ATT_MONTHLY_CHART_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        table = sg.Image(data=b"", key=ATT_MONTHLY_TABLE_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        return sg.Frame(
            "",
            [[chart], [table]],
            **frame_kwargs(),
            expand_x=True,
            pad=(0, 0),
            element_justification="center",
        )

    def _card_yearly():
        chart = sg.Image(data=b"", key=ATT_YEARLY_CHART_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        yearly_totals = sg.Image(data=b"", key=ATT_YEARLY_TOTALS_TABLE_IMG_KEY, pad=(0, 0), background_color=COLORS["bg_app"])
        return sg.Frame(
            "",
            [[chart], [yearly_totals]],
            **frame_kwargs(),
            expand_x=True,
            pad=(0, 0),
            element_justification="center",
        )

    return [[_card_monthly()], [_card_yearly()]]


def build_attendance_analytics_panel(*, size: Tuple[int, int] = (360, 900)):
    cards_stack = build_attendance_analytics_cards()
    analytics_scroll = sg.Column(
        cards_stack,
        key="-ATT_ANALYTICS_SCROLL-",
        scrollable=True,
        vertical_scroll_only=True,
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        size=size,
        element_justification="center",
    )
    return sg.Frame(
        "Analytics",
        [[analytics_scroll]],
        **frame_kwargs(),
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        element_justification="center",
    )


# -----------------------
# Tk wiring
# -----------------------
def _after_cancel(window, after_id) -> None:
    try:
        if after_id:
            window.TKroot.after_cancel(after_id)
    except Exception:
        pass


def wire_attendance_analytics_left_align(window) -> None:
    """
    Kept name for compatibility, but we CENTER the images so all PNG titles
    look aligned in the analytics pane.
    """
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_ATT_ANALYTICS_ALIGN_WIRED_KEY):
        return

    for k in (
        ATT_MONTHLY_CHART_IMG_KEY,
        ATT_MONTHLY_TABLE_IMG_KEY,
        ATT_YEARLY_CHART_IMG_KEY,
        ATT_YEARLY_TOTALS_TABLE_IMG_KEY,
    ):
        try:
            if k in window.AllKeysDict:
                w = window[k].Widget  # Tk Label
                try:
                    w.configure(anchor="center", justify="center")
                except Exception:
                    pass
        except Exception:
            pass

    ctx[_ATT_ANALYTICS_ALIGN_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


def wire_attendance_analytics_resize_watch(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_ATT_ANALYTICS_RESIZE_WIRED_KEY):
        return
    if "-ATT_ANALYTICS_SCROLL-" not in getattr(window, "AllKeysDict", {}):
        return
    try:
        w = window["-ATT_ANALYTICS_SCROLL-"].Widget
    except Exception:
        return

    def _on_cfg(_evt=None):
        try:
            window.write_event_value(_ATT_ANALYTICS_RESIZE_EVENT, True)
        except Exception:
            pass

    try:
        w.bind("<Configure>", _on_cfg, add="+")
    except Exception:
        pass

    ctx[_ATT_ANALYTICS_RESIZE_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


# -----------------------
# PNG fit + decorate helpers
# -----------------------
def _safe_update_img(window, key: str, data: bytes):
    try:
        if key in window.AllKeysDict:
            window[key].update(data=data)
    except Exception:
        pass


def _clear_analytics_images(window) -> None:
    _safe_update_img(window, ATT_MONTHLY_CHART_IMG_KEY, b"")
    _safe_update_img(window, ATT_MONTHLY_TABLE_IMG_KEY, b"")
    _safe_update_img(window, ATT_YEARLY_CHART_IMG_KEY, b"")
    _safe_update_img(window, ATT_YEARLY_TOTALS_TABLE_IMG_KEY, b"")


def _contents_changed(window) -> None:
    """
    Force scrollregion recalculation after images update.
    """
    try:
        if "-ATT_ANALYTICS_SCROLL-" not in getattr(window, "AllKeysDict", {}):
            return

        col = window["-ATT_ANALYTICS_SCROLL-"]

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
        if "-ATT_ANALYTICS_SCROLL-" in window.AllKeysDict:
            w = window["-ATT_ANALYTICS_SCROLL-"].Widget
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
    border_edges: Tuple[int, int, int, int],  # (left, top, right, bottom) each 0/1
) -> bytes:
    """
    Adds:
      - white bottom padding (inside)
      - thin black border (outside), with per-edge control
    """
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

    raw_m_chart = ctx.get(_ATT_RAW_MONTHLY_CHART_KEY) or b""
    raw_m_table = ctx.get(_ATT_RAW_MONTHLY_TABLE_KEY) or b""
    raw_y_chart = ctx.get(_ATT_RAW_YEARLY_CHART_KEY) or b""
    raw_y_years = ctx.get(_ATT_RAW_YEARLY_TOTALS_TABLE_KEY) or b""

    # Monthly card: chart on top (full border)
    m_chart_fit = _fit_png_to_width(raw_m_chart, target_w)
    m_chart_fit = _decorate_png(
        m_chart_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 1, 1, 1),
    )
    _safe_update_img(window, ATT_MONTHLY_CHART_IMG_KEY, m_chart_fit)

    # Monthly card: table below (no top border -> avoid double line)
    m_table_fit = _fit_png_to_width(raw_m_table, target_w)
    m_table_fit = _decorate_png(
        m_table_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 0, 1, 1),
    )
    _safe_update_img(window, ATT_MONTHLY_TABLE_IMG_KEY, m_table_fit)

    # Yearly card: chart on top
    y_w = int(max(120, round(float(target_w) * float(_YEARLY_CHART_WIDTH_SCALE))))
    y_chart_fit = _fit_png_to_width(raw_y_chart, y_w)
    y_chart_fit = _decorate_png(
        y_chart_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 1, 1, 1),
    )
    _safe_update_img(window, ATT_YEARLY_CHART_IMG_KEY, y_chart_fit)

    # Yearly card: horizontal table below (no top border)
    y_years_fit = _fit_png_to_width(raw_y_years, target_w)
    y_years_fit = _decorate_png(
        y_years_fit,
        bottom_pad_px=_PNG_BOTTOM_PAD_PX,
        border_px=_PNG_BORDER_PX,
        border_edges=(1, 0, 1, 1),
    )
    _safe_update_img(window, ATT_YEARLY_TOTALS_TABLE_IMG_KEY, y_years_fit)

    _contents_changed(window)


# -----------------------
# Worker compute (compute in ch_analytics, render in THIS FILE)
# -----------------------
def _compute_analytics_images(headers: list[str], rows_oldest: list[list[str]]):
    m_chart = m_table = y_chart = y_years_table = b""
    err = ""
    try:
        monthly = ch_analytics.compute_monthly_attendance_averages_by_year(
            headers=list(headers),
            rows_oldest=rows_oldest,
            pretty_to_iso_date_fn=lambda s: (_pretty_to_iso(s) or ""),
            roll_window=9,
            fill_missing=True,
        )
        m_chart = _render_monthly_attendance_chart_png(monthly, max_years=5) or b""
        m_table = _render_monthly_attendance_table_png(monthly, max_years=6) or b""

        yearly = ch_analytics.compute_yearly_total_attendance(
            headers=list(headers),
            rows_oldest=rows_oldest,
            pretty_to_iso_date_fn=lambda s: (_pretty_to_iso(s) or ""),
            roll_window=9,
            fill_missing=False,
        )
        y_chart = _render_yearly_total_attendance_chart_png(yearly, max_years=10) or b""

        # Yearly totals table (years across) — render at the SAME baseline width for uniform title sizing
        y_years_table = _render_yearly_totals_horizontal_png(
            yearly,
            width_px=int(float(_STD_CARD_W_IN) * float(_STD_DPI)),
            max_years=10,
        ) or b""
    except Exception as e:
        err = str(e)

    return m_chart, m_table, y_chart, y_years_table, err


# -----------------------
# Debounced scheduling
# -----------------------
def schedule_attendance_analytics(window, *, delay_ms: int = 900) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    _after_cancel(window, ctx.get(_ATT_ANALYTICS_AFTER_ID_KEY))

    def _kickoff():
        wire_attendance_analytics_left_align(window)
        wire_attendance_analytics_resize_watch(window)

        ctx2 = getattr(window, "_ch_ctx", {}) or {}
        ctx2[_ATT_ANALYTICS_AFTER_ID_KEY] = None

        needed = (
            ATT_MONTHLY_CHART_IMG_KEY,
            ATT_MONTHLY_TABLE_IMG_KEY,
            ATT_YEARLY_CHART_IMG_KEY,
            ATT_YEARLY_TOTALS_TABLE_IMG_KEY,
        )
        try:
            if not all((k in window.AllKeysDict) for k in needed):
                return
        except Exception:
            return

        sheet = ctx2.get(ATT_SHEET_KEY)
        headers = ctx2.get(ATT_HEADERS_KEY) or list(ch_store.ATTENDANCE_FIELDS)

        if sheet is None:
            _clear_analytics_images(window)
            return

        if ctx2.get(_ATT_ANALYTICS_BUSY_KEY):
            ctx2[_ATT_ANALYTICS_RERUN_KEY] = True
            try:
                window._ch_ctx = ctx2  # type: ignore[attr-defined]
            except Exception:
                pass
            return

        snap = sheet_to_matrix(sheet, len(headers))
        rows_oldest = list(reversed(snap or []))

        gen = int(ctx2.get(_ATT_ANALYTICS_GEN_KEY) or 0) + 1
        ctx2[_ATT_ANALYTICS_GEN_KEY] = gen
        ctx2[_ATT_ANALYTICS_BUSY_KEY] = True
        ctx2[_ATT_ANALYTICS_RERUN_KEY] = False

        try:
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass

        def worker(gen_id: int, headers_copy: list[str], rows_copy: list[list[str]]):
            m_chart, m_table, y_chart, y_years, err = _compute_analytics_images(headers_copy, rows_copy)
            try:
                window.write_event_value(
                    ATT_ANALYTICS_DONE_EVENT,
                    (gen_id, m_chart, m_table, y_chart, y_years, err),
                )
            except Exception:
                pass

        threading.Thread(target=worker, args=(gen, list(headers), rows_oldest), daemon=True).start()

    try:
        ctx[_ATT_ANALYTICS_AFTER_ID_KEY] = window.TKroot.after(int(delay_ms), _kickoff)
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        _kickoff()


def update_attendance_analytics(window) -> None:
    schedule_attendance_analytics(window, delay_ms=0)


# -----------------------
# Event handler (main loop)
# -----------------------
def handle_attendance_analytics_event(ev, window, vals=None) -> bool:
    if ev == _ATT_ANALYTICS_RESIZE_EVENT:
        ctx = getattr(window, "_ch_ctx", {}) or {}
        _after_cancel(window, ctx.get(_ATT_RESIZE_AFTER_ID_KEY))

        def _do_refit():
            ctx2 = getattr(window, "_ch_ctx", {}) or {}
            ctx2[_ATT_RESIZE_AFTER_ID_KEY] = None
            try:
                window._ch_ctx = ctx2  # type: ignore[attr-defined]
            except Exception:
                pass
            wire_attendance_analytics_left_align(window)
            _apply_images_from_cache(window)
            _contents_changed(window)

        try:
            ctx[_ATT_RESIZE_AFTER_ID_KEY] = window.TKroot.after(120, _do_refit)
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            _do_refit()

        return True

    if ev != ATT_ANALYTICS_DONE_EVENT:
        return False

    wire_attendance_analytics_left_align(window)
    wire_attendance_analytics_resize_watch(window)

    payload = None
    try:
        payload = (vals or {}).get(ATT_ANALYTICS_DONE_EVENT)
    except Exception:
        payload = None

    if not payload:
        return True

    try:
        gen_id, m_chart, m_table, y_chart, y_years, _err = payload
    except Exception:
        return True

    ctx = getattr(window, "_ch_ctx", {}) or {}
    cur_gen = int(ctx.get(_ATT_ANALYTICS_GEN_KEY) or 0)
    if int(gen_id) != cur_gen:
        return True

    ctx[_ATT_RAW_MONTHLY_CHART_KEY] = m_chart or b""
    ctx[_ATT_RAW_MONTHLY_TABLE_KEY] = m_table or b""
    ctx[_ATT_RAW_YEARLY_CHART_KEY] = y_chart or b""
    ctx[_ATT_RAW_YEARLY_TOTALS_TABLE_KEY] = y_years or b""

    ctx[_ATT_ANALYTICS_BUSY_KEY] = False
    rerun = bool(ctx.get(_ATT_ANALYTICS_RERUN_KEY))
    ctx[_ATT_ANALYTICS_RERUN_KEY] = False

    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass

    _apply_images_from_cache(window)
    _contents_changed(window)

    if rerun:
        schedule_attendance_analytics(window, delay_ms=150)

    return True







