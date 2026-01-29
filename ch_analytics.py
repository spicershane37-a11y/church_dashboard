# ch_analytics.py
# Analytics layer (COMPUTE ONLY)
#
# Design goals:
# - NO UI imports (no PySimpleGUI, no tksheet)
# - NO rendering (no matplotlib). Rendering belongs in the UI analytics modules.
# - Be tolerant of messy inputs (money strings, "No Count", blanks)
# - Avoid "phantom years" with no real data
#
# NOTE:
# - Attendance rendering/titles live in ch_attendance_analytics.py.
# - Offering rendering/titles live in ch_offerings_analytics.py.
# - This module keeps compute only.

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple


# -----------------------
# Shared parsing helpers
# -----------------------

_NO_COUNT_TOKENS = {
    "", "no count", "nocount", "no-count", "no_count",
    "n/a", "na", "none", "-", "--",
}

_MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Short titles requested (renderer should use these)
AVG_OFFERING_BY_MONTH_TITLE = "Average Offering By Month"
AVG_GIVING_PER_PERSON_WEEKLY_TITLE = "Average Giving Per Person (Weekly)"

# Baptisms titles
BAPTISMS_TOTAL_TITLE = "Total Baptisms"
BAPTISMS_T365_TITLE = "Baptisms (Last 365 Days)"
BAPTISMS_BY_YEAR_TITLE = "Baptisms By Year"


def _to_int_or_none(v: str) -> Optional[int]:
    s = (v or "").strip()
    if not s:
        return None
    if s.lower() in _NO_COUNT_TOKENS:
        return None
    try:
        return int(s.replace(",", ""))
    except Exception:
        return None


def _week_row_is_blank(s1: str, s2: str) -> bool:
    # Blank week row = BOTH service cells empty/whitespace.
    return (not (s1 or "").strip()) and (not (s2 or "").strip())


def _to_float_money_or_none(v: str) -> Optional[float]:
    s = (v or "").strip()
    if not s:
        return None
    if s.lower() in _NO_COUNT_TOKENS:
        return None
    try:
        neg = False
        if s.startswith("(") and s.endswith(")"):
            neg = True
            s = s[1:-1].strip()
        s = s.replace("$", "").replace(",", "").strip()
        if s.startswith("-"):
            neg = True
            s = s[1:].strip()
        if not s:
            return None
        x = float(s)
        return -x if neg else x
    except Exception:
        return None


def _rolling_fill_missing(values: List[Optional[int]], window: int = 9) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    hist: List[float] = []

    for v in values:
        if v is not None:
            fv = float(v)
            out.append(fv)
            hist.append(fv)
            continue

        tail = hist[-window:] if window > 0 else hist
        out.append((sum(tail) / len(tail)) if tail else None)

    return out


def _mean_ignore_none(xs: List[Optional[float]]) -> Optional[float]:
    vals = [x for x in xs if x is not None]
    if not vals:
        return None
    return sum(vals) / len(vals)


def _parse_iso_yyyy_mm_dd_maybe(s: str) -> str:
    ss = (s or "").strip()
    if len(ss) >= 10 and ss[4] == "-" and ss[7] == "-":
        return ss[:10]
    return ""


def _parse_iso_yyyy_mm_maybe(s: str) -> str:
    ss = (s or "").strip()
    if len(ss) >= 7 and ss[4] == "-":
        return ss[:7]
    return ""


def _month_key(iso_yyyy_mm_dd: str) -> str:
    return (iso_yyyy_mm_dd or "")[:7]


def _year_key(iso_yyyy_mm_dd: str) -> str:
    return (iso_yyyy_mm_dd or "")[:4]


def _iso_date_to_date_obj(iso_yyyy_mm_dd: str) -> Optional[date]:
    """
    iso_yyyy_mm_dd expected "YYYY-MM-DD".
    """
    s = (iso_yyyy_mm_dd or "").strip()
    if len(s) < 10:
        return None
    try:
        y = int(s[:4])
        m = int(s[5:7])
        d = int(s[8:10])
        return date(y, m, d)
    except Exception:
        return None


# ============================================================
# ATTENDANCE: compute only (render lives elsewhere)
# ============================================================

def compute_monthly_attendance_averages_by_year(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_date_fn,
    roll_window: int = 9,
    fill_missing: bool = True,
) -> Dict[str, Any]:
    try:
        i1 = headers.index("1st Service")
        i2 = headers.index("2nd Service")
    except Exception:
        return {"ok": False, "reason": "Missing service columns"}

    parsed: List[Tuple[str, str, str]] = []
    for r in rows_oldest or []:
        d0 = (r[0] if r else "") or ""
        iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue

        iso10 = iso[:10]
        s1s = (r[i1] if i1 < len(r) else "") or ""
        s2s = (r[i2] if i2 < len(r) else "") or ""
        parsed.append((iso10, s1s, s2s))

    if not parsed:
        return {
            "ok": True,
            "years": [],
            "months": list(_MONTH_ABBR),
            "by_year": {},
            "year_avg": {},
            "meta": {"fill_missing": bool(fill_missing), "roll_window": int(roll_window)},
        }

    total_rows_by_month: Dict[str, int] = {}
    nonblank_rows_by_month: Dict[str, int] = {}

    for iso10, s1s, s2s in parsed:
        mm = _month_key(iso10)
        total_rows_by_month[mm] = total_rows_by_month.get(mm, 0) + 1
        if not _week_row_is_blank(s1s, s2s):
            nonblank_rows_by_month[mm] = nonblank_rows_by_month.get(mm, 0) + 1

    complete_months: Set[str] = set()
    for mm, total in total_rows_by_month.items():
        if total < 4:
            continue
        if nonblank_rows_by_month.get(mm, 0) == total:
            complete_months.add(mm)

    iso_dates: List[str] = []
    s1_raw: List[Optional[int]] = []
    s2_raw: List[Optional[int]] = []

    for iso10, s1s, s2s in parsed:
        if _month_key(iso10) not in complete_months:
            continue
        iso_dates.append(iso10)
        s1_raw.append(_to_int_or_none(s1s))
        s2_raw.append(_to_int_or_none(s2s))

    if not iso_dates:
        return {
            "ok": True,
            "years": [],
            "months": list(_MONTH_ABBR),
            "by_year": {},
            "year_avg": {},
            "meta": {
                "fill_missing": bool(fill_missing),
                "roll_window": int(roll_window),
                "complete_month_rule": "month included if no fully-blank weeks (>=4 Sundays)",
            },
        }

    if fill_missing:
        s1_vals = _rolling_fill_missing(s1_raw, window=roll_window)
        s2_vals = _rolling_fill_missing(s2_raw, window=roll_window)
    else:
        s1_vals = [None if v is None else float(v) for v in s1_raw]
        s2_vals = [None if v is None else float(v) for v in s2_raw]

    by_year_month_vals: Dict[int, Dict[int, List[float]]] = {}
    years_with_any_data: Set[int] = set()

    for iso, v1, v2 in zip(iso_dates, s1_vals, s2_vals):
        try:
            y = int(iso[:4])
            m = int(iso[5:7])
        except Exception:
            continue

        if v1 is None and v2 is None:
            continue

        years_with_any_data.add(y)
        total = float(v1 or 0.0) + float(v2 or 0.0)

        ym = by_year_month_vals.setdefault(y, {})
        ym.setdefault(m, []).append(total)

    years_sorted = sorted(years_with_any_data)
    by_year: Dict[int, Dict[int, Optional[float]]] = {}
    year_avg: Dict[int, Optional[float]] = {}

    for y in years_sorted:
        months_map: Dict[int, Optional[float]] = {}
        all_vals: List[float] = []
        for m in range(1, 13):
            vals = (by_year_month_vals.get(y, {}) or {}).get(m, [])
            if vals:
                avg = sum(vals) / float(len(vals))
                months_map[m] = avg
                all_vals.extend(vals)
            else:
                months_map[m] = None
        by_year[y] = months_map
        year_avg[y] = (sum(all_vals) / float(len(all_vals))) if all_vals else None

    return {
        "ok": True,
        "years": years_sorted,
        "months": list(_MONTH_ABBR),
        "by_year": by_year,
        "year_avg": year_avg,
        "meta": {
            "fill_missing": bool(fill_missing),
            "roll_window": int(roll_window),
            "complete_month_rule": "month included if no fully-blank weeks (>=4 Sundays)",
        },
    }


def compute_yearly_total_attendance(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_date_fn,
    roll_window: int = 9,
    fill_missing: bool = False,
) -> Dict[str, Any]:
    try:
        i1 = headers.index("1st Service")
        i2 = headers.index("2nd Service")
    except Exception:
        return {"ok": False, "reason": "Missing service columns"}

    parsed: List[Tuple[str, str, str]] = []
    for r in rows_oldest or []:
        d0 = (r[0] if r else "") or ""
        iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue

        iso10 = iso[:10]
        s1s = (r[i1] if i1 < len(r) else "") or ""
        s2s = (r[i2] if i2 < len(r) else "") or ""
        parsed.append((iso10, s1s, s2s))

    if not parsed:
        return {"ok": True, "years": [], "totals": {}, "meta": {"fill_missing": bool(fill_missing), "roll_window": int(roll_window)}}

    total_rows_by_year: Dict[int, int] = {}
    nonblank_rows_by_year: Dict[int, int] = {}

    for iso10, s1s, s2s in parsed:
        try:
            y = int(_year_key(iso10))
        except Exception:
            continue
        total_rows_by_year[y] = total_rows_by_year.get(y, 0) + 1
        if not _week_row_is_blank(s1s, s2s):
            nonblank_rows_by_year[y] = nonblank_rows_by_year.get(y, 0) + 1

    full_years: Set[int] = set()
    for y, total in total_rows_by_year.items():
        if total < 52:
            continue
        if nonblank_rows_by_year.get(y, 0) == total:
            full_years.add(y)

    if not full_years:
        return {
            "ok": True,
            "years": [],
            "totals": {},
            "meta": {
                "fill_missing": bool(fill_missing),
                "roll_window": int(roll_window),
                "full_year_rule": ">=52 Sundays AND no fully-blank weeks",
            },
        }

    iso_dates: List[str] = []
    s1_raw: List[Optional[int]] = []
    s2_raw: List[Optional[int]] = []

    for iso10, s1s, s2s in parsed:
        try:
            y = int(_year_key(iso10))
        except Exception:
            continue
        if y not in full_years:
            continue
        iso_dates.append(iso10)
        s1_raw.append(_to_int_or_none(s1s))
        s2_raw.append(_to_int_or_none(s2s))

    if fill_missing:
        s1_vals = _rolling_fill_missing(s1_raw, window=roll_window)
        s2_vals = _rolling_fill_missing(s2_raw, window=roll_window)
    else:
        s1_vals = [None if v is None else float(v) for v in s1_raw]
        s2_vals = [None if v is None else float(v) for v in s2_raw]

    totals: Dict[int, float] = {}
    years_with_any_data: Set[int] = set()

    for iso, v1, v2 in zip(iso_dates, s1_vals, s2_vals):
        try:
            y = int(iso[:4])
        except Exception:
            continue

        # Totals: treat missing (None) as zero so totals aren't inflated
        years_with_any_data.add(y)
        total_week = float(v1 or 0.0) + float(v2 or 0.0)
        totals[y] = totals.get(y, 0.0) + total_week

    years_sorted = sorted(years_with_any_data)
    return {
        "ok": True,
        "years": years_sorted,
        "totals": totals,
        "meta": {
            "fill_missing": bool(fill_missing),
            "roll_window": int(roll_window),
            "full_year_rule": ">=52 Sundays AND no fully-blank weeks",
        },
    }


# ============================================================
# OFFERING: yearly budget vs actual (compute only)
# ============================================================

def compute_yearly_offering_budget_vs_actual(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_month_fn,
) -> Dict[str, Any]:
    if not headers:
        return {"ok": False, "reason": "Missing headers"}

    try:
        i_month = headers.index("Month")
    except Exception:
        i_month = 0

    i_off = headers.index("Offering") if "Offering" in headers else -1
    i_bud = headers.index("Budgeted Offering") if "Budgeted Offering" in headers else -1

    totals_actual: Dict[int, float] = {}
    totals_budget: Dict[int, float] = {}
    years_with_any_data: Set[int] = set()

    for r in rows_oldest or []:
        rr = list(r or [])
        mm0 = (rr[i_month] if i_month < len(rr) else "") or ""
        iso_mm = (pretty_to_iso_month_fn(mm0) or "").strip()
        if not iso_mm:
            iso_mm = _parse_iso_yyyy_mm_maybe(mm0)
        if not iso_mm:
            continue
        iso_mm = iso_mm[:7]

        try:
            yr = int(iso_mm[:4])
        except Exception:
            continue

        off_v = _to_float_money_or_none(rr[i_off] if (i_off >= 0 and i_off < len(rr)) else "")
        bud_v = _to_float_money_or_none(rr[i_bud] if (i_bud >= 0 and i_bud < len(rr)) else "")

        if off_v is None and bud_v is None:
            continue

        years_with_any_data.add(yr)
        if off_v is not None:
            totals_actual[yr] = totals_actual.get(yr, 0.0) + float(off_v)
        if bud_v is not None:
            totals_budget[yr] = totals_budget.get(yr, 0.0) + float(bud_v)

    years = sorted(years_with_any_data)
    out_rows: List[Dict[str, Any]] = []
    for y in years:
        actual = totals_actual.get(y)
        budget = totals_budget.get(y)
        diff = None
        pct = None
        if (actual is not None) and (budget is not None):
            diff = float(actual) - float(budget)
            if float(budget) != 0.0:
                pct = diff / float(budget)
        out_rows.append({"year": y, "actual": actual, "budget": budget, "diff": diff, "pct": pct})

    return {"ok": True, "years": years, "rows": out_rows}


# ============================================================
# OFFERING: completeness filter from attendance (compute only)
# ============================================================

def compute_complete_months_from_attendance(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_date_fn=None,
) -> Set[str]:
    try:
        i1 = headers.index("1st Service")
        i2 = headers.index("2nd Service")
    except Exception:
        return set()

    total_sundays: Dict[str, int] = {}
    nonblank_sundays: Dict[str, int] = {}

    for r in rows_oldest or []:
        d0 = (r[0] if r else "") or ""
        iso = ""
        if callable(pretty_to_iso_date_fn):
            iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue

        mm = _month_key(iso)
        total_sundays[mm] = total_sundays.get(mm, 0) + 1

        s1s = (r[i1] if i1 < len(r) else "") or ""
        s2s = (r[i2] if i2 < len(r) else "") or ""
        if not _week_row_is_blank(s1s, s2s):
            nonblank_sundays[mm] = nonblank_sundays.get(mm, 0) + 1

    complete: Set[str] = set()
    for mm, total in total_sundays.items():
        if total < 4:
            continue
        if nonblank_sundays.get(mm, 0) == total:
            complete.add(mm)

    return complete


# ============================================================
# OFFERING: average giving by calendar month (compute only)
# ============================================================

def compute_average_offering_by_calendar_month(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_month_fn,
    complete_months: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    complete_months = complete_months or set()

    try:
        i_month = headers.index("Month")
    except Exception:
        i_month = 0
    i_off = headers.index("Offering") if "Offering" in headers else -1

    by_cal_month: Dict[int, List[float]] = {m: [] for m in range(1, 13)}
    used_months: Set[str] = set()

    for r in rows_oldest or []:
        rr = list(r or [])
        mm0 = (rr[i_month] if i_month < len(rr) else "") or ""
        iso_mm = (pretty_to_iso_month_fn(mm0) or "").strip()
        if not iso_mm:
            iso_mm = _parse_iso_yyyy_mm_maybe(mm0)
        if not iso_mm:
            continue
        iso_mm = iso_mm[:7]

        if complete_months and iso_mm not in complete_months:
            continue

        try:
            m = int(iso_mm[5:7])
        except Exception:
            continue

        off_v = _to_float_money_or_none(rr[i_off] if (i_off >= 0 and i_off < len(rr)) else "")
        if off_v is None:
            continue

        by_cal_month[m].append(float(off_v))
        used_months.add(iso_mm)

    rows_out: List[Dict[str, Any]] = []
    for m in range(1, 13):
        vals = by_cal_month.get(m, [])
        avg = (sum(vals) / float(len(vals))) if vals else None
        rows_out.append({
            "month_num": m,
            "month_name": _MONTH_ABBR[m - 1],
            "avg": avg,
            "n": len(vals),  # renderer can ignore this
        })

    return {
        "ok": True,
        "rows": rows_out,
        "months_used": sorted(used_months),
    }


# ============================================================
# OFFERING + ATTENDANCE: average giving per person (weekly)
# ============================================================

def compute_avg_giving_per_person_weekly_by_year(
    *,
    offering_headers: List[str],
    offering_rows_oldest: List[List[str]],
    pretty_to_iso_month_fn,
    attendance_headers: List[str],
    attendance_rows_oldest: List[List[str]],
    pretty_to_iso_date_fn=None,
) -> Dict[str, Any]:
    """
    Shows ONLY years that meet BOTH:
      1) Attendance "full year": >=52 Sundays AND no fully-blank weeks
      2) Offering has a real numeric value for ALL 12 months of that year

    Averages rule:
      - "No Count" should NOT be included in averages (it should not act like zero)
      - (This function uses numeric weeks only when computing avg weekly attendance)

    Definition (Weekly, option B):
      weeks_counted(year) = count of weeks where attendance has at least one numeric service value
      total_offering_year = sum(monthly offering values for that year)  (12 numeric months required)
      avg_weekly_offering = total_offering_year / weeks_counted
      avg_weekly_attendance = total_attendance_year / weeks_counted
      avg_per_person_weekly = avg_weekly_offering / avg_weekly_attendance

    All Years:
      simple average of the per-year avg_per_person_weekly (not weighted)
    """
    # -------------------
    # Attendance (weekly)
    # -------------------
    try:
        ai1 = attendance_headers.index("1st Service")
        ai2 = attendance_headers.index("2nd Service")
    except Exception:
        return {"ok": False, "reason": "Missing attendance service columns"}

    total_rows_by_year: Dict[int, int] = {}
    nonblank_rows_by_year: Dict[int, int] = {}

    # For averages: exclude "No Count" (None) so it doesn't act like zero
    weeks_counted_by_year: Dict[int, int] = {}
    total_att_numeric_by_year: Dict[int, float] = {}

    for r in attendance_rows_oldest or []:
        d0 = (r[0] if r else "") or ""
        iso = ""
        if callable(pretty_to_iso_date_fn):
            iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue
        iso10 = iso[:10]

        try:
            y = int(_year_key(iso10))
        except Exception:
            continue

        s1s = (r[ai1] if ai1 < len(r) else "") or ""
        s2s = (r[ai2] if ai2 < len(r) else "") or ""

        total_rows_by_year[y] = total_rows_by_year.get(y, 0) + 1
        if not _week_row_is_blank(s1s, s2s):
            nonblank_rows_by_year[y] = nonblank_rows_by_year.get(y, 0) + 1

        v1 = _to_int_or_none(s1s)  # "No Count" -> None
        v2 = _to_int_or_none(s2s)  # "No Count" -> None

        # Averages: only count weeks where at least one service has a REAL number
        if v1 is None and v2 is None:
            continue

        weeks_counted_by_year[y] = weeks_counted_by_year.get(y, 0) + 1
        total_att_numeric_by_year[y] = total_att_numeric_by_year.get(y, 0.0) + float(v1 or 0.0) + float(v2 or 0.0)

    # Full-year attendance filter (uses "fully blank week" rule)
    full_att_years: Set[int] = set()
    for y, total in total_rows_by_year.items():
        if total < 52:
            continue
        if nonblank_rows_by_year.get(y, 0) == total:
            full_att_years.add(y)

    # -------------------
    # Offering (monthly)
    # -------------------
    if not offering_headers:
        return {"ok": False, "reason": "Missing offering headers"}

    try:
        oi_month = offering_headers.index("Month")
    except Exception:
        oi_month = 0

    if "Offering" not in offering_headers:
        return {"ok": False, "reason": "Missing Offering column"}
    oi_off = offering_headers.index("Offering")

    annual_offering_total: Dict[int, float] = {}
    months_with_numeric_offering: Dict[int, Set[int]] = {}

    for r in offering_rows_oldest or []:
        rr = list(r or [])
        mm0 = (rr[oi_month] if oi_month < len(rr) else "") or ""
        iso_mm = (pretty_to_iso_month_fn(mm0) or "").strip()
        if not iso_mm:
            iso_mm = _parse_iso_yyyy_mm_maybe(mm0)
        if not iso_mm:
            continue
        iso_mm = iso_mm[:7]

        try:
            y = int(iso_mm[:4])
            m = int(iso_mm[5:7])
        except Exception:
            continue

        off_v = _to_float_money_or_none(rr[oi_off] if oi_off < len(rr) else "")
        if off_v is None:
            continue

        annual_offering_total[y] = annual_offering_total.get(y, 0.0) + float(off_v)
        months_with_numeric_offering.setdefault(y, set()).add(int(m))

    # STRICT: require all 12 calendar months have a numeric offering value
    offering_full_years: Set[int] = set()
    for y, ms in (months_with_numeric_offering or {}).items():
        if len(ms) == 12:
            offering_full_years.add(y)

    # -------------------
    # Combine (strict)
    # -------------------
    eligible_years = sorted(set(full_att_years) & set(offering_full_years))

    rows: List[Dict[str, Any]] = []
    per_person_vals: List[Optional[float]] = []

    for y in eligible_years:
        weeks_counted = int(weeks_counted_by_year.get(y, 0) or 0)
        total_att = float(total_att_numeric_by_year.get(y, 0.0) or 0.0)
        total_off = annual_offering_total.get(y)

        # If there are somehow no numeric weeks, skip the year (avoid divide-by-zero and junk)
        if weeks_counted <= 0:
            continue

        avg_weekly_att = total_att / float(weeks_counted)

        avg_weekly_off = None
        if total_off is not None:
            avg_weekly_off = float(total_off) / float(weeks_counted)

        avg_per_person_weekly = None
        if (avg_weekly_off is not None) and float(avg_weekly_att) > 0.0:
            avg_per_person_weekly = float(avg_weekly_off) / float(avg_weekly_att)

        rows.append({
            "year": y,
            "avg_per_person_weekly": avg_per_person_weekly,
            # optional extras (renderer can ignore)
            "avg_weekly_offering": avg_weekly_off,
            "avg_weekly_attendance": avg_weekly_att,
            "weeks_counted": weeks_counted,
        })
        per_person_vals.append(avg_per_person_weekly)

    overall_avg_per_person_weekly = _mean_ignore_none(per_person_vals)

    return {
        "ok": True,
        "years": [r["year"] for r in rows],
        "rows": rows,
        "overall_avg_per_person_weekly": overall_avg_per_person_weekly,
        "meta": {
            "attendance_full_year_rule": ">=52 Sundays AND no fully-blank weeks",
            "offering_full_year_rule": "12 months with numeric Offering values (strict)",
            "averages_rule": "exclude No Count from averages (do not treat as zero)",
            "weekly_rule": "divide by weeks_counted (numeric attendance weeks)",
            "overall_rule": "simple average of per-year values (not weighted)",
        },
    }


# ============================================================
# BAPTISMS: totals + trailing 365 + by year (compute only)
# ============================================================

def compute_total_baptisms(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_date_fn=None,
) -> Dict[str, Any]:
    """
    Total baptisms = count of rows with a valid date (YYYY-MM-DD after parsing).
    """
    if not headers:
        headers = ["Date", "Name"]

    try:
        i_date = headers.index("Date")
    except Exception:
        i_date = 0

    count = 0
    for r in rows_oldest or []:
        d0 = (r[i_date] if i_date < len(r) else "") or ""
        iso = ""
        if callable(pretty_to_iso_date_fn):
            iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue
        if _iso_date_to_date_obj(iso[:10]) is None:
            continue
        count += 1

    return {"ok": True, "total": int(count)}


def compute_baptisms_trailing_365_days(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_date_fn=None,
    today: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Trailing 365 days (last 365 days, inclusive):
      include rows with valid date >= (today - 365 days) and <= today.
    """
    if today is None:
        today = date.today()
    start = today - timedelta(days=365)

    if not headers:
        headers = ["Date", "Name"]

    try:
        i_date = headers.index("Date")
    except Exception:
        i_date = 0

    count = 0
    for r in rows_oldest or []:
        d0 = (r[i_date] if i_date < len(r) else "") or ""
        iso = ""
        if callable(pretty_to_iso_date_fn):
            iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue

        dt = _iso_date_to_date_obj(iso[:10])
        if dt is None:
            continue

        if start <= dt <= today:
            count += 1

    return {
        "ok": True,
        "trailing_365_days": int(count),
        "meta": {"start": start.isoformat(), "end": today.isoformat()},
    }


def compute_baptisms_by_year(
    *,
    headers: List[str],
    rows_oldest: List[List[str]],
    pretty_to_iso_date_fn=None,
) -> Dict[str, Any]:
    """
    Baptisms by year (count of valid-dated rows per calendar year).
    Returns a horizontal-table-friendly structure.
    """
    if not headers:
        headers = ["Date", "Name"]

    try:
        i_date = headers.index("Date")
    except Exception:
        i_date = 0

    counts: Dict[int, int] = {}
    for r in rows_oldest or []:
        d0 = (r[i_date] if i_date < len(r) else "") or ""
        iso = ""
        if callable(pretty_to_iso_date_fn):
            iso = (pretty_to_iso_date_fn(d0) or "").strip()
        if not iso:
            iso = _parse_iso_yyyy_mm_dd_maybe(d0)
        if not iso:
            continue

        iso10 = iso[:10]
        dt = _iso_date_to_date_obj(iso10)
        if dt is None:
            continue

        y = int(dt.year)
        counts[y] = counts.get(y, 0) + 1

    years = sorted(counts.keys())
    rows = [{"year": y, "count": int(counts.get(y, 0))} for y in years]

    return {"ok": True, "years": years, "rows": rows, "counts": counts}








