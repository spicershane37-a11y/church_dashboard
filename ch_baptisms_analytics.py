# ch_baptisms_analytics.py
# Baptisms analytics (real cards)
#
# Goal:
# - Same pattern as attendance/offering analytics:
#     - UI card(s)
#     - debounced scheduler
#     - background worker pattern
#     - event handler updates sg.Image(s)
#
# Cards (current):
#   1) Total Baptisms (big number)
#   2) Baptisms (Last 365 Days) (big number)
#   3) Baptisms By Year (horizontal table)

from __future__ import annotations

import threading
from typing import Tuple

import ch_analytics
from ch_ui_shared import sg, COLORS, frame_kwargs, sheet_to_matrix, pretty_to_iso_date


# -----------------------
# Public UI element keys
# -----------------------
BAP_TOTAL_IMG_KEY = "-BAP_TOTAL_IMG-"
BAP_T365_IMG_KEY = "-BAP_T365_IMG-"
BAP_BY_YEAR_IMG_KEY = "-BAP_BY_YEAR_IMG-"

BAP_ANALYTICS_STATUS_KEY = "-BAP_ANALYTICS_STATUS-"

# Background analytics event
BAP_ANALYTICS_DONE_EVENT = "-BAP_ANALYTICS_DONE-"

# -----------------------
# ctx keys (stored in window._ch_ctx)
# -----------------------
BAP_SHEET_KEY = "bap_sheet"
BAP_HEADERS_KEY = "bap_headers"

_BAP_ANALYTICS_AFTER_ID_KEY = "bap_analytics_after_id"
_BAP_ANALYTICS_GEN_KEY = "bap_analytics_gen"
_BAP_ANALYTICS_BUSY_KEY = "bap_analytics_busy"
_BAP_ANALYTICS_RERUN_KEY = "bap_analytics_rerun"

# Resize-fit cache + wiring
_BAP_ANALYTICS_WIRED_KEY = "bap_analytics_wired"
_BAP_ANALYTICS_REFIT_AFTER_KEY = "bap_analytics_refit_after"

_BAP_PNG_RAW_TOTAL_KEY = "bap_png_raw_total"
_BAP_PNG_RAW_T365_KEY = "bap_png_raw_t365"
_BAP_PNG_RAW_BY_YEAR_KEY = "bap_png_raw_by_year"


# -----------------------
# UI cards / panel
# -----------------------
def build_baptisms_analytics_cards():
    """
    Layout:
      Row 1: [Total] [Last 365]
      Row 2: [By Year] (full width)
    """
    status = sg.Text(
        "",
        key=BAP_ANALYTICS_STATUS_KEY,
        background_color=COLORS["bg_app"],
        text_color=COLORS.get("text_muted", "#444444"),
        pad=(0, 6),
    )

    total_img = sg.Image(
        data=b"",
        key=BAP_TOTAL_IMG_KEY,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
    )
    t365_img = sg.Image(
        data=b"",
        key=BAP_T365_IMG_KEY,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
    )
    by_year_img = sg.Image(
        data=b"",
        key=BAP_BY_YEAR_IMG_KEY,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
    )

    total_card = sg.Frame(
        "",
        [[total_img]],
        **frame_kwargs(card=True),
        expand_x=True,
        pad=(0, 0),
        element_justification="center",
    )

    t365_card = sg.Frame(
        "",
        [[t365_img]],
        **frame_kwargs(card=True),
        expand_x=True,
        pad=(0, 0),
        element_justification="center",
    )

    by_year_card = sg.Frame(
        "",
        [[by_year_img]],
        **frame_kwargs(card=True),
        expand_x=True,
        pad=(0, 0),
        element_justification="center",
    )

    return [
        [status],
        [
            sg.Column([[total_card]], expand_x=True, pad=(0, 0), background_color=COLORS["bg_app"]),
            sg.Column([[t365_card]], expand_x=True, pad=(10, 0), background_color=COLORS["bg_app"]),
        ],
        [by_year_card],
    ]


def build_baptisms_analytics_panel(*, size: Tuple[int, int] = (360, 900)):
    cards_stack = build_baptisms_analytics_cards()

    analytics_scroll = sg.Column(
        cards_stack,
        key="-BAP_ANALYTICS_SCROLL-",
        scrollable=True,
        vertical_scroll_only=True,
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        background_color=COLORS["bg_app"],
        size=size,
    )

    return sg.Frame(
        "Analytics",
        [[analytics_scroll]],
        **frame_kwargs(),
        expand_x=True,
        expand_y=True,
        pad=(0, 0),
        element_justification="left",
    )


# -----------------------
# Safe UI updates
# -----------------------
def _safe_update_img(window, key: str, data: bytes):
    try:
        if key in window.AllKeysDict:
            window[key].update(data=data)
    except Exception:
        pass


def _safe_update_text(window, key: str, text: str):
    try:
        if key in window.AllKeysDict:
            window[key].update(text or "")
    except Exception:
        pass


def _after_cancel(window, after_id) -> None:
    try:
        if after_id:
            window.TKroot.after_cancel(after_id)
    except Exception:
        pass


# -----------------------
# PNG helpers (render only)
# -----------------------
def _fit_png_to_element(window, img_key: str, raw_png: bytes) -> bytes:
    """
    Best-effort: resize a PNG to the current Image element size.
    If Pillow isn't available or sizing fails, returns raw_png.
    """
    if not raw_png:
        return b""

    # If widget isn't ready, just return raw.
    try:
        w = window[img_key].Widget
        target_w = int(w.winfo_width() or 0)
        target_h = int(w.winfo_height() or 0)
        if target_w <= 10 or target_h <= 10:
            return raw_png
    except Exception:
        return raw_png

    try:
        from io import BytesIO
        from PIL import Image  # type: ignore

        im = Image.open(BytesIO(raw_png)).convert("RGBA")
        iw, ih = im.size
        if iw <= 0 or ih <= 0:
            return raw_png

        # fit (contain)
        scale = min(target_w / float(iw), target_h / float(ih))
        if scale <= 0:
            return raw_png

        nw = max(1, int(iw * scale))
        nh = max(1, int(ih * scale))

        if (nw, nh) == (iw, ih):
            return raw_png

        im2 = im.resize((nw, nh), resample=Image.LANCZOS)
        out = BytesIO()
        im2.save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return raw_png


def _render_stat_card_png(title: str, value: str, *, dpi: int = 140) -> Tuple[bytes, str]:
    try:
        import io as _io
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return b"", "matplotlib not available"

    fig = None
    try:
        fig = plt.figure(figsize=(4.8, 1.7), dpi=int(dpi))
        ax = fig.add_subplot(111)
        ax.axis("off")

        ax.text(
            0.5, 0.72, title,
            ha="center", va="center",
            fontsize=11, fontweight="bold", alpha=0.85,
        )
        ax.text(
            0.5, 0.30, value,
            ha="center", va="center",
            fontsize=28, fontweight="bold",
        )

        buf = _io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.18)
        return buf.getvalue(), ""
    except Exception as e:
        return b"", str(e)
    finally:
        try:
            if fig is not None:
                import matplotlib.pyplot as plt
                plt.close(fig)
        except Exception:
            pass


def _render_by_year_table_png(years: list[int], counts: list[int], *, dpi: int = 140) -> Tuple[bytes, str]:
    """
    Horizontal table:
      Header: years
      Row: counts
    """
    try:
        import io as _io
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return b"", "matplotlib not available"

    fig = None
    try:
        fig = plt.figure(figsize=(8.8, 2.1), dpi=int(dpi))
        ax = fig.add_subplot(111)
        ax.axis("off")

        title = ch_analytics.BAPTISMS_BY_YEAR_TITLE if hasattr(ch_analytics, "BAPTISMS_BY_YEAR_TITLE") else "Baptisms By Year"
        ax.text(0.02, 0.92, title, ha="left", va="center", fontsize=12, fontweight="bold")

        if not years:
            ax.text(0.5, 0.45, "No baptism dates yet", ha="center", va="center", fontsize=12, alpha=0.75)
        else:
            col_labels = [str(y) for y in years]
            cell_text = [[str(c) for c in counts]]

            tbl = ax.table(
                cellText=cell_text,
                colLabels=col_labels,
                cellLoc="center",
                loc="center",
            )
            tbl.auto_set_font_size(False)
            tbl.set_fontsize(11)

            # Slightly taller rows for readability
            try:
                tbl.scale(1.0, 1.5)
            except Exception:
                pass

            # Light styling
            for (r, c), cell in tbl.get_celld().items():
                try:
                    cell.set_linewidth(0.6)
                except Exception:
                    pass
                if r == 0:  # header row
                    try:
                        cell.set_text_props(fontweight="bold")
                    except Exception:
                        pass

        buf = _io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.18)
        return buf.getvalue(), ""
    except Exception as e:
        return b"", str(e)
    finally:
        try:
            if fig is not None:
                import matplotlib.pyplot as plt
                plt.close(fig)
        except Exception:
            pass


def _compute_baptisms_analytics_images(headers: list[str], rows_oldest: list[list[str]]):
    """
    Runs off the UI thread.
    Computes + renders:
      - total baptisms
      - trailing 365 days baptisms
      - baptisms by year (horizontal table)
    """
    # Compute (compute-only module)
    total_res = ch_analytics.compute_total_baptisms(
        headers=headers,
        rows_oldest=rows_oldest,
        pretty_to_iso_date_fn=pretty_to_iso_date,
    )
    t365_res = ch_analytics.compute_baptisms_trailing_365_days(
        headers=headers,
        rows_oldest=rows_oldest,
        pretty_to_iso_date_fn=pretty_to_iso_date,
    )
    by_year_res = ch_analytics.compute_baptisms_by_year(
        headers=headers,
        rows_oldest=rows_oldest,
        pretty_to_iso_date_fn=pretty_to_iso_date,
    )

    if not total_res.get("ok", False):
        return b"", b"", b"", (total_res.get("reason") or "Compute error")
    if not t365_res.get("ok", False):
        return b"", b"", b"", (t365_res.get("reason") or "Compute error")
    if not by_year_res.get("ok", False):
        return b"", b"", b"", (by_year_res.get("reason") or "Compute error")

    total = int(total_res.get("total") or 0)
    t365 = int(t365_res.get("trailing_365_days") or 0)

    years = list(by_year_res.get("years") or [])
    rows = list(by_year_res.get("rows") or [])
    counts_by_year: list[int] = []
    if years and rows:
        # rows = [{"year": y, "count": n}, ...]
        m = {int(r.get("year")): int(r.get("count") or 0) for r in rows if isinstance(r, dict) and r.get("year") is not None}
        counts_by_year = [int(m.get(int(y), 0)) for y in years]

    # Render (UI-side)
    title_total = ch_analytics.BAPTISMS_TOTAL_TITLE if hasattr(ch_analytics, "BAPTISMS_TOTAL_TITLE") else "Total Baptisms"
    title_t365 = ch_analytics.BAPTISMS_T365_TITLE if hasattr(ch_analytics, "BAPTISMS_T365_TITLE") else "Baptisms (Last 365 Days)"

    png_total, err1 = _render_stat_card_png(title_total, str(total), dpi=140)
    png_t365, err2 = _render_stat_card_png(title_t365, str(t365), dpi=140)
    png_by_year, err3 = _render_by_year_table_png([int(y) for y in years], [int(c) for c in counts_by_year], dpi=140)

    err = ""
    for e in (err1, err2, err3):
        if e:
            err = e
            break

    return png_total or b"", png_t365 or b"", png_by_year or b"", err or ""


# -----------------------
# Resize-fit wiring (no recompute)
# -----------------------
def _wire_resize_refit(window) -> None:
    ctx = getattr(window, "_ch_ctx", {}) or {}
    if ctx.get(_BAP_ANALYTICS_WIRED_KEY):
        return

    try:
        widget = window["-BAP_ANALYTICS_SCROLL-"].Widget
    except Exception:
        ctx[_BAP_ANALYTICS_WIRED_KEY] = True
        try:
            window._ch_ctx = ctx  # type: ignore[attr-defined]
        except Exception:
            pass
        return

    def _refit_now():
        ctx2 = getattr(window, "_ch_ctx", {}) or {}
        ctx2[_BAP_ANALYTICS_REFIT_AFTER_KEY] = None

        raw_total = ctx2.get(_BAP_PNG_RAW_TOTAL_KEY) or b""
        raw_t365 = ctx2.get(_BAP_PNG_RAW_T365_KEY) or b""
        raw_by_year = ctx2.get(_BAP_PNG_RAW_BY_YEAR_KEY) or b""

        if raw_total:
            _safe_update_img(window, BAP_TOTAL_IMG_KEY, _fit_png_to_element(window, BAP_TOTAL_IMG_KEY, raw_total))
        if raw_t365:
            _safe_update_img(window, BAP_T365_IMG_KEY, _fit_png_to_element(window, BAP_T365_IMG_KEY, raw_t365))
        if raw_by_year:
            _safe_update_img(window, BAP_BY_YEAR_IMG_KEY, _fit_png_to_element(window, BAP_BY_YEAR_IMG_KEY, raw_by_year))

        try:
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass

    def _schedule(_evt=None):
        try:
            ctx2 = getattr(window, "_ch_ctx", {}) or {}
            old = ctx2.get(_BAP_ANALYTICS_REFIT_AFTER_KEY)
            if old:
                try:
                    window.TKroot.after_cancel(old)
                except Exception:
                    pass
            ctx2[_BAP_ANALYTICS_REFIT_AFTER_KEY] = window.TKroot.after(120, _refit_now)
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass

    try:
        widget.bind("<Configure>", _schedule, add="+")
    except Exception:
        pass

    ctx[_BAP_ANALYTICS_WIRED_KEY] = True
    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass


# -----------------------
# Debounced scheduling
# -----------------------
def schedule_baptisms_analytics(window, *, delay_ms: int = 900) -> None:
    """
    Debounced + background analytics update.
    Mirrors the pattern used in Attendance/Offering.
    """
    _wire_resize_refit(window)

    ctx = getattr(window, "_ch_ctx", {}) or {}
    _after_cancel(window, ctx.get(_BAP_ANALYTICS_AFTER_ID_KEY))

    def _kickoff():
        ctx2 = getattr(window, "_ch_ctx", {}) or {}
        ctx2[_BAP_ANALYTICS_AFTER_ID_KEY] = None

        sheet = ctx2.get(BAP_SHEET_KEY)
        headers = ctx2.get(BAP_HEADERS_KEY) or ["Date", "Name"]

        if sheet is None:
            _safe_update_text(window, BAP_ANALYTICS_STATUS_KEY, "Analytics: sheet not ready.")
            _safe_update_img(window, BAP_TOTAL_IMG_KEY, b"")
            _safe_update_img(window, BAP_T365_IMG_KEY, b"")
            _safe_update_img(window, BAP_BY_YEAR_IMG_KEY, b"")
            return

        if ctx2.get(_BAP_ANALYTICS_BUSY_KEY):
            ctx2[_BAP_ANALYTICS_RERUN_KEY] = True
            try:
                window._ch_ctx = ctx2  # type: ignore[attr-defined]
            except Exception:
                pass
            return

        snap = sheet_to_matrix(sheet, len(headers))
        rows_oldest = list(reversed(snap or []))

        gen = int(ctx2.get(_BAP_ANALYTICS_GEN_KEY) or 0) + 1
        ctx2[_BAP_ANALYTICS_GEN_KEY] = gen
        ctx2[_BAP_ANALYTICS_BUSY_KEY] = True
        ctx2[_BAP_ANALYTICS_RERUN_KEY] = False

        try:
            window._ch_ctx = ctx2  # type: ignore[attr-defined]
        except Exception:
            pass

        def worker(gen_id: int, headers_copy: list[str], rows_copy: list[list[str]]):
            png_total, png_t365, png_by_year, err = _compute_baptisms_analytics_images(headers_copy, rows_copy)
            try:
                window.write_event_value(BAP_ANALYTICS_DONE_EVENT, (gen_id, png_total, png_t365, png_by_year, err))
            except Exception:
                pass

        threading.Thread(target=worker, args=(gen, list(headers), rows_oldest), daemon=True).start()

    try:
        ctx[_BAP_ANALYTICS_AFTER_ID_KEY] = window.TKroot.after(int(delay_ms), _kickoff)
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        _kickoff()


def update_baptisms_analytics(window) -> None:
    """
    Convenience: run analytics immediately (still background).
    """
    schedule_baptisms_analytics(window, delay_ms=0)


# -----------------------
# Event handler (main loop)
# -----------------------
def handle_baptisms_analytics_event(ev, window, vals=None) -> bool:
    """
    Handles background analytics results posted via write_event_value.
    Returns True if consumed.
    """
    if ev != BAP_ANALYTICS_DONE_EVENT:
        return False

    payload = None
    try:
        payload = (vals or {}).get(BAP_ANALYTICS_DONE_EVENT)
    except Exception:
        payload = None

    if not payload:
        return True

    try:
        gen_id, png_total, png_t365, png_by_year, err = payload
    except Exception:
        return True

    ctx = getattr(window, "_ch_ctx", {}) or {}
    cur_gen = int(ctx.get(_BAP_ANALYTICS_GEN_KEY) or 0)

    if int(gen_id) != cur_gen:
        return True

    # Cache RAW PNG bytes so resize can refit without recompute
    ctx[_BAP_PNG_RAW_TOTAL_KEY] = png_total or b""
    ctx[_BAP_PNG_RAW_T365_KEY] = png_t365 or b""
    ctx[_BAP_PNG_RAW_BY_YEAR_KEY] = png_by_year or b""

    # Fit to current element sizes (best-effort)
    if png_total:
        _safe_update_img(window, BAP_TOTAL_IMG_KEY, _fit_png_to_element(window, BAP_TOTAL_IMG_KEY, png_total))
    else:
        _safe_update_img(window, BAP_TOTAL_IMG_KEY, b"")

    if png_t365:
        _safe_update_img(window, BAP_T365_IMG_KEY, _fit_png_to_element(window, BAP_T365_IMG_KEY, png_t365))
    else:
        _safe_update_img(window, BAP_T365_IMG_KEY, b"")

    if png_by_year:
        _safe_update_img(window, BAP_BY_YEAR_IMG_KEY, _fit_png_to_element(window, BAP_BY_YEAR_IMG_KEY, png_by_year))
    else:
        _safe_update_img(window, BAP_BY_YEAR_IMG_KEY, b"")

    _safe_update_text(window, BAP_ANALYTICS_STATUS_KEY, err or "")

    ctx[_BAP_ANALYTICS_BUSY_KEY] = False
    rerun = bool(ctx.get(_BAP_ANALYTICS_RERUN_KEY))
    ctx[_BAP_ANALYTICS_RERUN_KEY] = False

    try:
        window._ch_ctx = ctx  # type: ignore[attr-defined]
    except Exception:
        pass

    if rerun:
        schedule_baptisms_analytics(window, delay_ms=150)

    return True


