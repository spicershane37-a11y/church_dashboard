# ch_store.py
# Storage layer for Church Dashboard:
# - APP_DIR resolution + app.ini settings
# - tolerant CSV read/write
# - schemas + ensure_app_files()
# - load/save/import helpers used by the UI
#
# Notes:
# - Attendance is WEEKLY and keyed by Date (YYYY-MM-DD). Do NOT auto-add month rows.
# - Column-width prefs are handled in ch_sheet_utils (not here).

from __future__ import annotations

import os
import csv
import configparser
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from datetime import date


# =========================
# App data folder (APP_DIR)
# =========================

DEFAULT_DATA_DIR_NAME = "Church Dashboard Data"


def _resolve_app_dir() -> Path:
    base = os.environ.get("APPDATA")
    if base:
        return Path(base) / DEFAULT_DATA_DIR_NAME
    return Path.home() / DEFAULT_DATA_DIR_NAME


APP_DIR = _resolve_app_dir()


# =========================
# Settings (APP_DIR/app.ini)
# =========================

SETTINGS_PATH = APP_DIR / "app.ini"
_SETTINGS_SECTION = "settings"

_DEFAULT_START_MONTH = "2018-01"  # legacy
_DEFAULT_START_DATE = ""         # new (UI chooses default if unset)


def _ensure_settings_file() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if SETTINGS_PATH.exists():
        return
    cfg = configparser.ConfigParser()
    cfg[_SETTINGS_SECTION] = {
        "start_month": _DEFAULT_START_MONTH,
        "start_date": _DEFAULT_START_DATE,
    }
    with SETTINGS_PATH.open("w", encoding="utf-8") as f:
        cfg.write(f)


def _read_cfg() -> configparser.ConfigParser:
    _ensure_settings_file()
    cfg = configparser.ConfigParser()
    try:
        cfg.read(SETTINGS_PATH, encoding="utf-8")
    except Exception:
        pass
    if _SETTINGS_SECTION not in cfg:
        cfg[_SETTINGS_SECTION] = {}
    return cfg


def _write_cfg(cfg: configparser.ConfigParser) -> None:
    try:
        with SETTINGS_PATH.open("w", encoding="utf-8") as f:
            cfg.write(f)
    except Exception:
        pass


def get_start_month() -> str:
    cfg = _read_cfg()
    try:
        v = (cfg.get(_SETTINGS_SECTION, "start_month", fallback=_DEFAULT_START_MONTH) or "").strip()
    except Exception:
        v = _DEFAULT_START_MONTH
    return v or _DEFAULT_START_MONTH


def set_start_month(yyyy_mm: str) -> None:
    cfg = _read_cfg()
    cfg[_SETTINGS_SECTION]["start_month"] = (yyyy_mm or "").strip()
    _write_cfg(cfg)


def get_start_date() -> str:
    """
    Returns YYYY-MM-DD or "" if unset.
    If a legacy APP_DIR/settings.ini exists, import start_date once.
    """
    cfg = _read_cfg()
    try:
        v = (cfg.get(_SETTINGS_SECTION, "start_date", fallback=_DEFAULT_START_DATE) or "").strip()
    except Exception:
        v = _DEFAULT_START_DATE

    if v:
        return v

    # one-time migration from older fallback file
    try:
        legacy = APP_DIR / "settings.ini"
        if legacy.exists():
            for line in legacy.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("#") or "=" not in line:
                    continue
                k, val = line.split("=", 1)
                if k.strip().lower() == "start_date":
                    vv = (val or "").strip()
                    if vv:
                        cfg[_SETTINGS_SECTION]["start_date"] = vv
                        _write_cfg(cfg)
                        return vv
    except Exception:
        pass

    return ""


def set_start_date(yyyy_mm_dd: str) -> None:
    """
    Persist YYYY-MM-DD.
    After setting it, seed MONTH-based tables (Offering) for the full range.
    """
    yyyy_mm_dd = (yyyy_mm_dd or "").strip()
    cfg = _read_cfg()
    cfg[_SETTINGS_SECTION]["start_date"] = yyyy_mm_dd
    _write_cfg(cfg)

    try:
        ensure_monthly_range_rows()
    except Exception:
        pass


def current_month_str() -> str:
    d = date.today()
    return f"{d.year:04d}-{d.month:02d}"


# =========================
# CSV low-level helpers
# =========================

CSV_WRITE_ENCODING = "utf-8-sig"
CSV_READ_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")


def _sniff_csv_dialect(sample: str) -> csv.Dialect:
    try:
        s = (sample or "").strip()
        if not s:
            return csv.excel
        return csv.Sniffer().sniff(s, delimiters=[",", "\t", ";", "|"])
    except Exception:
        return csv.excel


def _open_csv_for_read(path: Path):
    last_exc: Optional[Exception] = None
    for enc in CSV_READ_ENCODINGS:
        f = None
        try:
            f = path.open("r", encoding=enc, newline="")
            _ = f.read(4096)  # force decode
            f.seek(0)
            return f
        except Exception as e:
            last_exc = e
            try:
                if f is not None:
                    f.close()
            except Exception:
                pass
    if last_exc:
        raise last_exc
    return path.open("r", encoding="utf-8", newline="")


def _normalize_header_name(h: str) -> str:
    s = (h or "")
    if s.startswith("\ufeff"):
        s = s.lstrip("\ufeff")
    return s.strip()


def _normalize_row_dict_keys(row: Dict[str, str], key_map: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in (row or {}).items():
        nk = key_map.get(k) or _normalize_header_name(k)
        if nk in out:
            if not (out.get(nk, "") or "").strip() and (v or "").strip():
                out[nk] = v
        else:
            out[nk] = v
    return out


def _write_csv_direct(path: Path, headers: List[str], rows: Iterable[Iterable[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=CSV_WRITE_ENCODING, newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for row in rows:
            w.writerow(list(row)[: len(headers)])


def read_csv_matrix(path: Path, headers: List[str]) -> List[List[str]]:
    if not path.exists():
        return []

    out: List[List[str]] = []
    f = None
    try:
        f = _open_csv_for_read(path)

        sample = ""
        try:
            sample = f.read(8192)
            f.seek(0)
        except Exception:
            try:
                f.seek(0)
            except Exception:
                pass

        dialect = _sniff_csv_dialect(sample)
        rdr = csv.DictReader(f, dialect=dialect, skipinitialspace=True)
        if not rdr.fieldnames:
            return []

        raw_fields = list(rdr.fieldnames)
        norm_fields = [_normalize_header_name(h) for h in raw_fields]
        key_map = {raw_fields[i]: norm_fields[i] for i in range(len(raw_fields))}
        needs_norm = any(a != b for a, b in zip(raw_fields, norm_fields))

        if needs_norm:
            for r in rdr:
                rn = _normalize_row_dict_keys(r, key_map)
                out.append([rn.get(h, "") for h in headers])
        else:
            for r in rdr:
                out.append([r.get(h, "") for h in headers])
    finally:
        try:
            if f is not None:
                f.close()
        except Exception:
            pass

    return out


def write_csv_matrix(path: Path, headers: List[str], matrix: List[List[str]]) -> None:
    rows: List[List[str]] = []
    for row in matrix or []:
        rows.append([row[i] if i < len(row) else "" for i in range(len(headers))])
    _write_csv_direct(path, headers, rows)


# =========================
# Filenames + schemas
# =========================

ATTENDANCE_CSV = "attendance.csv"
OFFERING_CSV = "offering.csv"
BAPTISMS_CSV = "baptisms.csv"
OFFERING_BUDGETS_CSV = "offering_budgets.csv"

ATTENDANCE_PATH = APP_DIR / ATTENDANCE_CSV
OFFERING_PATH = APP_DIR / OFFERING_CSV
BAPTISMS_PATH = APP_DIR / BAPTISMS_CSV
OFFERING_BUDGETS_PATH = APP_DIR / OFFERING_BUDGETS_CSV

# ✅ Status moved to FAR RIGHT (after Total)
ATTENDANCE_FIELDS: List[str] = ["Date", "1st Service", "2nd Service", "Total", "Status"]

# Some older files used "Month" as the first header even though it contained dates.
# ✅ Updated to match the new order (Status last)
_ATTENDANCE_FIELDS_LEGACY: List[str] = ["Month", "1st Service", "2nd Service", "Total", "Status"]

OFFERING_FIELDS: List[str] = ["Month", "Offering", "Budgeted Offering", "Difference", "YTD Difference"]

BAPTISMS_FIELDS: List[str] = ["Date", "Name"]

OFFERING_BUDGETS_FIELDS: List[str] = ["Year", "Annual Budget"]


# =========================
# Ensure files exist
# =========================

def ensure_app_files() -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    _ensure_settings_file()
    _ensure_csv(ATTENDANCE_PATH, ATTENDANCE_FIELDS)
    _ensure_csv(OFFERING_PATH, OFFERING_FIELDS)
    _ensure_csv(BAPTISMS_PATH, BAPTISMS_FIELDS)
    _ensure_csv(OFFERING_BUDGETS_PATH, OFFERING_BUDGETS_FIELDS)

    # Monthly tables only (Offering)
    ensure_current_month_rows()

    try:
        ensure_monthly_range_rows()
    except Exception:
        pass


def _ensure_csv(path: Path, headers: List[str]) -> None:
    if path.exists():
        return
    write_csv_matrix(path, headers, [])


# =========================
# Money helpers
# =========================

def _to_float_money(s: str) -> Optional[float]:
    try:
        ss = (s or "").strip()
        if not ss:
            return None
        ss = ss.replace("$", "").replace(",", "")
        return float(ss)
    except Exception:
        return None


def _fmt_2dp(v: float) -> str:
    try:
        return f"{float(v):.2f}"
    except Exception:
        return ""


# =========================
# Offering budgets (by year)
# =========================

def load_offering_budgets() -> Dict[int, float]:
    rows = read_csv_matrix(OFFERING_BUDGETS_PATH, OFFERING_BUDGETS_FIELDS)
    out: Dict[int, float] = {}
    for r in rows or []:
        y = (r[0] if len(r) > 0 else "").strip()
        b = (r[1] if len(r) > 1 else "").strip()
        try:
            yi = int(y)
        except Exception:
            continue
        fv = _to_float_money(b)
        if fv is None:
            continue
        out[yi] = float(fv)
    return out


def save_offering_budgets(budgets: Dict[int, float]) -> None:
    rows: List[List[str]] = []
    for y in sorted((budgets or {}).keys()):
        v = budgets.get(y)
        if v is None:
            continue
        rows.append([str(int(y)), _fmt_2dp(float(v))])
    write_csv_matrix(OFFERING_BUDGETS_PATH, OFFERING_BUDGETS_FIELDS, rows)


def _apply_offering_derived(matrix: List[List[str]]) -> List[List[str]]:
    rows = list(matrix or [])
    ncols = len(OFFERING_FIELDS)
    budgets = load_offering_budgets()

    normed: List[List[str]] = []
    for r in rows:
        rr = (list(r) + [""] * ncols)[:ncols]
        mm = (rr[0] or "").strip()
        if len(mm) >= 7 and mm[4] == "-":
            rr[0] = mm[:7]
        normed.append(rr)

    normed.sort(key=lambda r: (r[0] or ""))

    ytd_by_year: Dict[int, float] = {}
    ytd_has: Dict[int, bool] = {}

    for rr in normed:
        mm = (rr[0] or "").strip()
        yr: Optional[int] = None
        try:
            if len(mm) >= 4 and mm[:4].isdigit():
                yr = int(mm[:4])
        except Exception:
            yr = None

        monthly_budget: Optional[float] = None
        if yr is not None and yr in budgets:
            monthly_budget = float(budgets[yr]) / 12.0
            rr[2] = _fmt_2dp(monthly_budget)

        off_v = _to_float_money(rr[1])

        if monthly_budget is None:
            monthly_budget = _to_float_money(rr[2])

        diff_v: Optional[float] = None
        if off_v is not None and monthly_budget is not None:
            diff_v = float(off_v) - float(monthly_budget)
            rr[3] = _fmt_2dp(diff_v)
        else:
            rr[3] = (rr[3] or "").strip()

        if yr is not None:
            if yr not in ytd_by_year:
                ytd_by_year[yr] = 0.0
                ytd_has[yr] = False
            if diff_v is not None:
                ytd_by_year[yr] += float(diff_v)
                ytd_has[yr] = True
            rr[4] = _fmt_2dp(ytd_by_year[yr]) if ytd_has.get(yr) else ""

    return normed


# =========================
# Load / Save (public)
# =========================

def load_attendance_matrix() -> List[List[str]]:
    m = read_csv_matrix(ATTENDANCE_PATH, ATTENDANCE_FIELDS)
    if m and any((r[0] if r else "").strip() for r in m):
        return m

    m2 = read_csv_matrix(ATTENDANCE_PATH, _ATTENDANCE_FIELDS_LEGACY)
    out: List[List[str]] = []
    for r in m2 or []:
        rr = (list(r) + [""] * len(ATTENDANCE_FIELDS))[: len(ATTENDANCE_FIELDS)]
        # Month->Date, then services/total, then Status
        out.append([rr[0], rr[1], rr[2], rr[3], rr[4]])
    return out


def save_attendance_matrix(matrix: List[List[str]]) -> None:
    write_csv_matrix(ATTENDANCE_PATH, ATTENDANCE_FIELDS, matrix)


def load_offering_matrix() -> List[List[str]]:
    rows = read_csv_matrix(OFFERING_PATH, OFFERING_FIELDS)
    return _apply_offering_derived(rows)


def save_offering_matrix(matrix: List[List[str]]) -> None:
    matrix2 = _apply_offering_derived(matrix or [])
    write_csv_matrix(OFFERING_PATH, OFFERING_FIELDS, matrix2)


def load_baptisms_matrix() -> List[List[str]]:
    return read_csv_matrix(BAPTISMS_PATH, BAPTISMS_FIELDS)


def save_baptisms_matrix(matrix: List[List[str]]) -> None:
    write_csv_matrix(BAPTISMS_PATH, BAPTISMS_FIELDS, matrix)


# =========================
# Merge / Upsert by key
# =========================

def merge_upsert_by_key(
    existing: List[List[str]],
    incoming: List[List[str]],
    *,
    key_col: int = 0,
    width: int | None = None,
) -> List[List[str]]:
    if width is None:
        width = max(
            max((len(r) for r in (existing or []) if isinstance(r, list)), default=0),
            max((len(r) for r in (incoming or []) if isinstance(r, list)), default=0),
        )

    def _norm(r: List[str]) -> List[str]:
        rr = list(r or [])
        if len(rr) < width:
            rr += [""] * (width - len(rr))
        return rr[:width]

    m: Dict[str, List[str]] = {}

    for r in (existing or []):
        rr = _norm(r)
        k = (rr[key_col] or "").strip()
        if k and k not in m:
            m[k] = rr

    for r in (incoming or []):
        rr = _norm(r)
        k = (rr[key_col] or "").strip()
        if k:
            m[k] = rr

    return [m[k] for k in sorted(m.keys())]


def merge_upsert_by_month(
    existing: List[List[str]],
    incoming: List[List[str]],
    *,
    month_col: int = 0,
    width: int | None = None,
) -> List[List[str]]:
    return merge_upsert_by_key(existing, incoming, key_col=month_col, width=width)


def _ensure_month_row(matrix: List[List[str]], fields: List[str], month: str) -> List[List[str]]:
    month = (month or "").strip()
    if not month:
        return matrix or []
    seen = set()
    out = []
    found = False
    for r in (matrix or []):
        rr = (list(r) + [""] * len(fields))[: len(fields)]
        k = (rr[0] or "").strip()
        if k:
            if k in seen:
                continue
            seen.add(k)
        if k == month:
            found = True
        out.append(rr)
    if not found:
        out.append([month] + [""] * (len(fields) - 1))
    out = merge_upsert_by_key([], out, key_col=0, width=len(fields))
    return out


def ensure_current_month_rows() -> None:
    m = current_month_str()
    o = load_offering_matrix()
    o = _ensure_month_row(o, OFFERING_FIELDS, m)
    save_offering_matrix(o)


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


def _ensure_month_range_keep_all(
    matrix: List[List[str]],
    fields: List[str],
    start_month: str,
    end_month: str,
) -> List[List[str]]:
    ncols = len(fields)
    m: Dict[str, List[str]] = {}

    for r in (matrix or []):
        rr = (list(r) + [""] * ncols)[:ncols]
        k = (rr[0] or "").strip()
        if len(k) >= 7 and k[4] == "-":
            k = k[:7]
            rr[0] = k
        if k and k not in m:
            m[k] = rr

    for mm in _iter_months(start_month, end_month):
        if mm not in m:
            m[mm] = [mm] + [""] * (ncols - 1)

    return [m[k] for k in sorted(m.keys())]


def ensure_monthly_range_rows() -> None:
    sd = get_start_date()
    if not sd or len(sd) < 7:
        return

    start_month = sd[:7]
    end_month = current_month_str()

    o = load_offering_matrix()
    o = _ensure_month_range_keep_all(o, OFFERING_FIELDS, start_month, end_month)
    save_offering_matrix(o)


def import_attendance_matrix(incoming: List[List[str]]) -> int:
    existing = load_attendance_matrix()
    merged = merge_upsert_by_key(existing, incoming, key_col=0, width=len(ATTENDANCE_FIELDS))
    save_attendance_matrix(merged)
    return len(merged)


def import_offering_matrix(incoming: List[List[str]]) -> int:
    existing = load_offering_matrix()
    merged = merge_upsert_by_key(existing, incoming, key_col=0, width=len(OFFERING_FIELDS))
    save_offering_matrix(merged)
    return len(merged)


def import_baptisms_matrix(incoming: List[List[str]]) -> int:
    existing = load_baptisms_matrix()
    seen = set()
    out: List[List[str]] = []

    def _norm_row(r: List[str]) -> Tuple[str, str]:
        d = (r[0] if len(r) > 0 else "").strip()
        n = (r[1] if len(r) > 1 else "").strip()
        return (d, n)

    for r in (existing or []):
        d, n = _norm_row(r)
        if d or n:
            key = (d, n)
            if key not in seen:
                seen.add(key)
                out.append([d, n])

    for r in (incoming or []):
        d, n = _norm_row(r)
        if d or n:
            key = (d, n)
            if key not in seen:
                seen.add(key)
                out.append([d, n])

    out.sort(key=lambda rr: ((rr[0] or ""), (rr[1] or "")))

    save_baptisms_matrix(out)
    return len(out)


# =========================
# Generic table helpers (for UI)
# =========================

_TABLES = {
    "attendance": {
        "path": ATTENDANCE_PATH,
        "fields": ATTENDANCE_FIELDS,
        "load": load_attendance_matrix,
        "save": save_attendance_matrix,
        "import": import_attendance_matrix,
    },
    "offering": {
        "path": OFFERING_PATH,
        "fields": OFFERING_FIELDS,
        "load": load_offering_matrix,
        "save": save_offering_matrix,
        "import": import_offering_matrix,
    },
    "baptisms": {
        "path": BAPTISMS_PATH,
        "fields": BAPTISMS_FIELDS,
        "load": load_baptisms_matrix,
        "save": save_baptisms_matrix,
        "import": import_baptisms_matrix,
    },
}


def list_tables() -> List[str]:
    return sorted(_TABLES.keys())


def get_table_fields(table_name: str) -> List[str]:
    t = _TABLES.get((table_name or "").strip().lower())
    if not t:
        raise KeyError(f"Unknown table: {table_name}")
    return list(t["fields"])


def load_table(table_name: str) -> Tuple[List[str], List[List[str]]]:
    t = _TABLES.get((table_name or "").strip().lower())
    if not t:
        raise KeyError(f"Unknown table: {table_name}")
    headers = list(t["fields"])
    rows = t["load"]() or []
    return headers, rows


def save_table(table_name: str, headers=None, rows: Optional[List[List[str]]] = None) -> None:
    """
    Convenience:
      - save_table("attendance", rows_matrix)
      - save_table("attendance", headers_unused, rows_matrix)
    """
    t = _TABLES.get((table_name or "").strip().lower())
    if not t:
        raise KeyError(f"Unknown table: {table_name}")

    if rows is None and isinstance(headers, list):
        t["save"](headers)  # headers is actually rows here
        return

    t["save"](rows or [])


def import_table(table_name: str, incoming_rows: List[List[str]]) -> int:
    t = _TABLES.get((table_name or "").strip().lower())
    if not t:
        raise KeyError(f"Unknown table: {table_name}")
    return int(t["import"](incoming_rows or []))


# =========================
# UI helpers: sorting/filter
# =========================

def sort_rows_newest_first(rows: List[List[str]]) -> List[List[str]]:
    rows = list(rows or [])
    return sorted(rows, key=lambda r: (r[0] if r and len(r) else ""), reverse=True)


def filter_rows_starting_from(rows: List[List[str]], start_key: str) -> List[List[str]]:
    sk = (start_key or "").strip()
    if not sk:
        return list(rows or [])
    out = []
    for r in (rows or []):
        k = (r[0] if r and len(r) else "") or ""
        if k and k >= sk:
            out.append(r)
    return out



