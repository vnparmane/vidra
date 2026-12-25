"""AI Semantic Search, Natural-Language Query Parser, and Reference-Image Embedding."""
from __future__ import annotations

import calendar
import io
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage


MONTH_MAP = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

MAX_QUERY_LENGTH = 2000

INTENT_PATTERNS: list[tuple[str, str]] = [
    ("new_construction", r"\b(?:construct\w*|building\w*|built|structur\w*|roof\w*|site\w*|redevelop\w*)\b"),
    ("urban_expansion", r"\b(?:urban\w*|sprawl\w*|city|cities|settlement\w*|encroach\w*|expan\w*|suburb\w*|metropolitan|peri-?urban|town\s+growth)\b"),
    ("vegetation_loss", r"\b(?:deforest\w*|vegetation\s+(?:loss|decline|clearing)|tree\w*|forest\w*|clear-?cut\w*|clearing\w*|logging|fell(?:ing|ed)?|crop\w*|canopy\s+loss|wildfire\w*)\b"),
    ("water_body_change", r"\b(?:water\w*|flood\w*|inundat\w*|river\w*|lake\w*|pond\w*|reservoir\w*|shoreline\w*|coast\w*|drought\w*|dam\w*|stream\w*|wetland\w*)\b"),
    ("infrastructure_development", r"\b(?:road\w*|highway\w*|corridor\w*|airport\w*|runway\w*|bridge\w*|rail\w*|infrastructur\w*|port\w*|harbor\w*|solar\s+farm\w*|wind\s+farm\w*|power\s+plant\w*|pipeline\w*|mining|quarry\w*|industrial\s+(?:zone|site|park))\b"),
    ("feature_disappearance", r"\b(?:demoli\w*|disappear\w*|remov\w*|destruct\w*|rubble|vanish\w*)\b"),
    ("land_use_change", r"\b(?:land[\s-]?use|land[\s-]?cover|conversion|transition\w*|rezon\w*|zoning\s+change)\b"),
]

_WATER_FEATURE = (
    r"(?:river\w*|lake\w*|coast\w*|shoreline\w*|canal\w*|stream\w*|pond\w*|"
    r"reservoir\w*|ocean\w*|sea|water\w*|wetland\w*|waterfront|riverbank\w*|"
    r"riparian|waterside|lakeside|riverside|bay|bays|estuar\w*|delta\w*)"
)
SPATIAL_PATTERNS: list[tuple[str, str]] = [
    (
        "near_water",
        rf"\b(?:near|along|beside|by|adjacent\s+to|next\s+to|close\s+to|bordering|around|"
        rf"on\s+the\s+(?:banks?|shores?|edge)\s+of)\s+(?:a\s+|an\s+|the\s+)?{_WATER_FEATURE}\b"
        r"|\b(?:waterfront|riparian|riverbank\w*|riverside|lakeside|waterside|coastal\s+zone|coastal)\b",
    ),
    (
        "vegetated",
        r"\b(?:forest\w*|woodland\w*|canopy|agricultur\w*|farmland\w*|crop\w*|vegetat\w*|"
        r"green\s?belt|orchard\w*|grassland\w*|prairie\w*|rainforest\w*)\b",
    ),
    (
        "urban",
        r"\b(?:urban\w*|city|cities|metro\w*|suburb\w*|peri-?urban|built-?up|downtown|"
        r"residential|municipal\w*|town\w*)\b",
    ),
]

_MONTH_RE = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)\.?"
)
_DAY_SUFFIX_RE = r"(?:st|nd|rd|th)?"
_QUARTER_TOKEN_RE = (
    r"(?:q\s*[1-4]|(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+"
    r"quarter(?:\s+of)?)\s+\d{4}"
)
_DATE_TOKEN_RE = (
    r"(?:"
    r"\d{4}-\d{2}-\d{2}"
    rf"|{_MONTH_RE}\s+\d{{1,2}}{_DAY_SUFFIX_RE},?\s+\d{{4}}"
    rf"|\d{{1,2}}{_DAY_SUFFIX_RE}\s+{_MONTH_RE},?\s+\d{{4}}"
    rf"|{_MONTH_RE}\s+\d{{4}}"
    r"|\d{1,2}/\d{4}"
    r"|\d{4}"
    r")"
)
_TOKEN_RE = rf"(?:{_QUARTER_TOKEN_RE}|{_DATE_TOKEN_RE})"
_RANGE_SEP = r"(?:\s+(?:and|to|until|till|through)\s+|\s*[-–—]\s*)"

_BETWEEN_RE = re.compile(rf"\bbetween\s+(?P<start>{_TOKEN_RE}){_RANGE_SEP}(?P<end>{_TOKEN_RE})")
_FROM_RE = re.compile(rf"\bfrom\s+(?P<start>{_TOKEN_RE}){_RANGE_SEP}(?P<end>{_TOKEN_RE})")
_SAME_YEAR_MONTH_RANGE_RE = re.compile(
    rf"\b(?:between|from)\s+(?P<m1>{_MONTH_RE})\s+"
    r"(?:and|to|until|till|-|–|—)\s+"
    rf"(?P<m2>{_MONTH_RE})\s+(?:of\s+)?(?P<year>\d{{4}})\b"
)
_BARE_RANGE_RE = re.compile(rf"(?<![\w])(?P<start>{_TOKEN_RE}){_RANGE_SEP}(?P<end>{_TOKEN_RE})(?![\w])")
_RELATIVE_N_RE = re.compile(
    r"\b(?:last|past|previous|trailing)\s+(\d{1,4}|a|one|two|three|four|five|six|seven|eight|nine|ten|couple|few)"
    r"\s*(day|week|month|year|decade)s?\b"
)
_RELATIVE_ONE_RE = re.compile(r"\b(?:last|past|previous)\s+(day|week|month|year|decade)\b")
_PERIOD_RE = re.compile(
    r"\b(?:this\s+(year|month|week)|today|ytd|year[\s-]?to[\s-]?date|current\s+year|recently|recent)\b"
)
_SINCE_RE = re.compile(
    rf"\b(?:since|starting\s+(?:in|from)|beginning\s+(?:in|from)|as\s+of|from)\s+(?P<start>{_TOKEN_RE})"
)
_AFTER_RE = re.compile(rf"\bafter\s+(?P<start>{_TOKEN_RE})")
_UNTIL_RE = re.compile(
    rf"\b(?:until|till|up\s+to|through|thru)\s+(?P<end>{_TOKEN_RE})"
)
_BEFORE_RE = re.compile(rf"\b(?:before|prior\s+to)\s+(?P<end>{_TOKEN_RE})")
_SINGLE_TOKEN_RE = re.compile(rf"(?<![\w])(?:{_TOKEN_RE})(?![\w])")

_NUMBER_WORDS = {
    "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "couple": 2, "few": 3,
}


def _month_from_token(token: str | None) -> int | None:
    if not token:
        return None
    cleaned = token.strip().lower().rstrip(".")
    if cleaned in MONTH_MAP:
        return MONTH_MAP[cleaned]
    if cleaned.isdigit():
        value = int(cleaned)
        if 1 <= value <= 12:
            return value
    return None


def _iso_boundary(year: int, month: int, day: int, *, is_end: bool) -> str:
    if not 1900 <= year <= 2200:
        raise ValueError(f"Year {year} is outside the supported range (1900-2200)")
    day = max(1, min(day, calendar.monthrange(year, month)[1]))
    suffix = "23:59:59Z" if is_end else "00:00:00Z"
    return f"{year:04d}-{month:02d}-{day:02d}T{suffix}"


def _parse_month_year(month_str: str | None, year_str: str, *, is_end: bool = False) -> str:
    year = int(year_str)
    month = _month_from_token(month_str) if month_str else None
    if month is None:
        month = 12 if is_end else 1
    day = calendar.monthrange(year, month)[1] if is_end else 1
    return _iso_boundary(year, month, day, is_end=is_end)


def _parse_date_token(token: str, *, is_end: bool) -> str:
    """Parse a single date/quarter/year token into an inclusive UTC boundary."""
    cleaned = re.sub(r"\s+", " ", token.strip().lower())

    quarter_m = re.fullmatch(
        r"(?:(?:q\s*([1-4]))|(?:(first|second|third|fourth|1st|2nd|3rd|4th)\s+quarter(?:\s+of)?))\s+(\d{4})",
        cleaned,
    )
    if quarter_m:
        if quarter_m.group(1):
            quarter = int(quarter_m.group(1))
        else:
            quarter = {
                "first": 1, "1st": 1, "second": 2, "2nd": 2,
                "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
            }[quarter_m.group(2)]
        year = int(quarter_m.group(3))
        start_month = (quarter - 1) * 3 + 1
        end_month = start_month + 2
        if is_end:
            return _iso_boundary(year, end_month, calendar.monthrange(year, end_month)[1], is_end=True)
        return _iso_boundary(year, start_month, 1, is_end=False)

    iso_m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", cleaned)
    if iso_m:
        year, month, day = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        try:
            datetime(year, month, day)
        except ValueError as error:
            raise ValueError(f"Invalid calendar date {token!r}") from error
        return _iso_boundary(year, month, day, is_end=is_end)

    month_day_year = re.fullmatch(
        rf"({_MONTH_RE})\s+(\d{{1,2}}){_DAY_SUFFIX_RE},?\s+(\d{{4}})", cleaned
    )
    if month_day_year:
        month = _month_from_token(month_day_year.group(1))
        if month is None:
            raise ValueError(f"Unrecognized month in {token!r}")
        day = int(month_day_year.group(2))
        year = int(month_day_year.group(3))
        try:
            datetime(year, month, day)
        except ValueError as error:
            raise ValueError(f"Invalid calendar date {token!r}") from error
        return _iso_boundary(year, month, day, is_end=is_end)

    day_month_year = re.fullmatch(
        rf"(\d{{1,2}}){_DAY_SUFFIX_RE}\s+({_MONTH_RE}),?\s+(\d{{4}})", cleaned
    )
    if day_month_year:
        month = _month_from_token(day_month_year.group(2))
        if month is None:
            raise ValueError(f"Unrecognized month in {token!r}")
        day = int(day_month_year.group(1))
        year = int(day_month_year.group(3))
        try:
            datetime(year, month, day)
        except ValueError as error:
            raise ValueError(f"Invalid calendar date {token!r}") from error
        return _iso_boundary(year, month, day, is_end=is_end)

    month_year = re.fullmatch(rf"({_MONTH_RE})\s+(\d{{4}})", cleaned)
    if month_year:
        month = _month_from_token(month_year.group(1))
        if month is None:
            raise ValueError(f"Unrecognized month in {token!r}")
        year = int(month_year.group(2))
        return _parse_month_year(str(month), str(year), is_end=is_end)

    numeric_month_year = re.fullmatch(r"(\d{1,2})/(\d{4})", cleaned)
    if numeric_month_year:
        month = int(numeric_month_year.group(1))
        year = int(numeric_month_year.group(2))
        if not 1 <= month <= 12:
            raise ValueError(f"Invalid month in {token!r}")
        return _parse_month_year(str(month), str(year), is_end=is_end)

    year_m = re.fullmatch(r"(\d{4})", cleaned)
    if year_m:
        year = int(year_m.group(1))
        if is_end:
            return _iso_boundary(year, 12, 31, is_end=True)
        return _iso_boundary(year, 1, 1, is_end=False)

    raise ValueError(f"Unrecognized date token {token!r}")


def _shift_day(iso: str, days: int, *, is_end: bool) -> str:
    shifted = datetime.strptime(iso[:10], "%Y-%m-%d").date() + timedelta(days=days)
    suffix = "23:59:59Z" if is_end else "00:00:00Z"
    return f"{shifted.isoformat()}T{suffix}"


def _months_back(moment: datetime, months: int) -> datetime:
    total = moment.year * 12 + (moment.month - 1) - months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day, hour=0, minute=0, second=0, microsecond=0)


def _relative_range(unit: str, count: int, now_dt: datetime) -> tuple[str, str]:
    end_iso = now_dt.strftime("%Y-%m-%dT23:59:59Z")
    unit = unit.lower()
    if unit == "decade":
        unit, count = "year", count * 10
    if unit == "year":
        years = max(1, min(10, count))
        start_iso = f"{now_dt.year - years:04d}-{now_dt.month:02d}-01T00:00:00Z"
    elif unit == "month":
        months = max(1, min(120, count))
        start_iso = _months_back(now_dt, months).strftime("%Y-%m-%dT00:00:00Z")
    elif unit == "week":
        weeks = max(1, min(520, count))
        start_dt = now_dt - timedelta(days=7 * weeks)
        start_iso = start_dt.strftime("%Y-%m-%dT00:00:00Z")
    else:
        days = max(1, min(3650, count))
        start_dt = now_dt - timedelta(days=days)
        start_iso = start_dt.strftime("%Y-%m-%dT00:00:00Z")
    return start_iso, end_iso


def parse_geo_query(query: str) -> dict[str, Any]:
    """Parse an English geospatial intelligence query into structured search intents and filters."""
    if not isinstance(query, str):
        raise ValueError("Enter a natural-language geospatial query")
    text = query.strip()
    if not text:
        raise ValueError("Enter a natural-language geospatial query")
    if len(text) > MAX_QUERY_LENGTH:
        raise ValueError(f"Query must be <= {MAX_QUERY_LENGTH} characters")
    lower = re.sub(r"\s+", " ", text.lower())

    intents: list[str] = []
    for intent_key, pattern in INTENT_PATTERNS:
        if intent_key not in intents and re.search(pattern, lower):
            intents.append(intent_key)
    if not intents:
        intents = ["new_construction", "urban_expansion", "land_use_change"]

    spatial_context: list[str] = []
    for context_key, pattern in SPATIAL_PATTERNS:
        if re.search(pattern, lower):
            spatial_context.append(context_key)

    now_dt = datetime.now(timezone.utc)
    start_date: str | None = None
    end_date: str | None = None

    # Explicit two-ended date ranges (between/from/bare).
    for regex in (_BETWEEN_RE, _FROM_RE):
        match = regex.search(lower)
        if match:
            start_date = _parse_date_token(match.group("start"), is_end=False)
            end_date = _parse_date_token(match.group("end"), is_end=True)
            break

    if start_date is None and end_date is None:
        same_year = _SAME_YEAR_MONTH_RANGE_RE.search(lower)
        if same_year:
            month1 = _month_from_token(same_year.group("m1"))
            month2 = _month_from_token(same_year.group("m2"))
            year = int(same_year.group("year"))
            if month1 is None or month2 is None:
                raise ValueError("Unrecognized month in date range")
            if month2 < month1:
                raise ValueError("End month must not precede start month")
            start_date = _iso_boundary(year, month1, 1, is_end=False)
            end_date = _iso_boundary(year, month2, calendar.monthrange(year, month2)[1], is_end=True)

    if start_date is None and end_date is None:
        bare = _BARE_RANGE_RE.search(lower)
        if bare:
            start_date = _parse_date_token(bare.group("start"), is_end=False)
            end_date = _parse_date_token(bare.group("end"), is_end=True)

    # Relative ranges such as "last 6 months", "past decade", "this year".
    if start_date is None and end_date is None:
        relative_n = _RELATIVE_N_RE.search(lower)
        relative_one = _RELATIVE_ONE_RE.search(lower) if not relative_n else None
        period = _PERIOD_RE.search(lower) if not relative_n and not relative_one else None
        if relative_n:
            raw_count = relative_n.group(1)
            count = _NUMBER_WORDS.get(raw_count, int(raw_count) if raw_count.isdigit() else 1)
            start_date, end_date = _relative_range(relative_n.group(2), count, now_dt)
        elif relative_one:
            start_date, end_date = _relative_range(relative_one.group(1), 1, now_dt)
        elif period:
            period_text = period.group(0).lower()
            if period.group(1) == "year" or "current year" in period_text:
                start_date = f"{now_dt.year:04d}-01-01T00:00:00Z"
                end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")
            elif period.group(1) == "month":
                start_date = f"{now_dt.year:04d}-{now_dt.month:02d}-01T00:00:00Z"
                end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")
            elif period.group(1) == "week":
                week_start = now_dt - timedelta(days=now_dt.weekday())
                start_date = week_start.strftime("%Y-%m-%dT00:00:00Z")
                end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")
            elif "today" in period_text:
                start_date = now_dt.strftime("%Y-%m-%dT00:00:00Z")
                end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")
            elif any(token in period_text for token in ("ytd", "year-to-date", "year to date")):
                start_date = f"{now_dt.year:04d}-01-01T00:00:00Z"
                end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")
            else:
                start_date = f"{now_dt.year - 2:04d}-01-01T00:00:00Z"
                end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")

    # One-sided bounds: since/after for the start, until/before for the end.
    if start_date is None:
        after = _AFTER_RE.search(lower)
        if after:
            start_date = _shift_day(_parse_date_token(after.group("start"), is_end=True), 1, is_end=False)
        else:
            since = _SINCE_RE.search(lower)
            if since:
                start_date = _parse_date_token(since.group("start"), is_end=False)

    if end_date is None:
        before = _BEFORE_RE.search(lower)
        if before:
            end_date = _shift_day(_parse_date_token(before.group("end"), is_end=False), -1, is_end=True)
        else:
            until = _UNTIL_RE.search(lower)
            if until:
                end_date = _parse_date_token(until.group("end"), is_end=True)

    # A single explicit date, month/year, quarter or year restricts the window.
    if start_date is None and end_date is None:
        single = _SINGLE_TOKEN_RE.search(lower)
        if single:
            start_date = _parse_date_token(single.group(0), is_end=False)
            end_date = _parse_date_token(single.group(0), is_end=True)

    if start_date is None and end_date is None:
        start_date = f"{now_dt.year - 2:04d}-01-01T00:00:00Z"
        end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")
    elif start_date is None:
        start_date = f"{int(end_date[:4]) - 2:04d}-01-01T00:00:00Z"
    elif end_date is None:
        end_date = now_dt.strftime("%Y-%m-%dT23:59:59Z")

    if end_date <= start_date:
        raise ValueError("Query end date must be after start date")

    sensor = "sentinel-2-l2a"
    if re.search(r"\blandsat\b", lower):
        sensor = "landsat-c2-l2"

    return {
        "raw_query": text,
        "intents": intents,
        "spatial_context": spatial_context,
        "start_date": start_date,
        "end_date": end_date,
        "sensor": sensor,
    }


def _hist8(values: np.ndarray, valid: np.ndarray, lo: float = -0.6, hi: float = 0.8) -> np.ndarray:
    if not valid.any():
        return np.zeros(8, dtype=np.float32)
    h, _ = np.histogram(np.clip(values[valid], lo, hi), bins=8, range=(lo, hi))
    total = float(h.sum())
    return (h.astype(np.float32) / total) if total > 0 else np.zeros(8, dtype=np.float32)


def compute_patch_embedding(arrays: dict[str, np.ndarray], prod: dict[str, np.ndarray]) -> np.ndarray:
    """Compute a 64-dim L2-normalized spectral-spatial embedding for a satellite patch."""
    valid = arrays["valid"]
    h_ndvi = _hist8(prod["ndvi"], valid, -0.5, 0.85)
    h_ndbi = _hist8(prod["ndbi"], valid, -0.5, 0.6)
    h_ndwi = _hist8(prod["ndwi"], valid, -0.6, 0.6)
    h_bsi = _hist8(prod["bsi"], valid, -0.5, 0.5)

    band_stats = []
    for b in ("red", "green", "blue", "nir", "swir"):
        vals = arrays[b][valid] if valid.any() else np.array([0.0], dtype=np.float32)
        band_stats.extend([float(vals.mean()), float(vals.std())])
    band_stats_arr = np.array(band_stats, dtype=np.float32)  # 10 dims

    # Edge magnitude via Sobel on NIR + albedo (8 dims)
    sobel_nir = np.hypot(ndimage.sobel(arrays["nir"], axis=0), ndimage.sobel(arrays["nir"], axis=1))
    sobel_alb = np.hypot(ndimage.sobel(prod["albedo"], axis=0), ndimage.sobel(prod["albedo"], axis=1))
    edge_stats = np.array([
        float(sobel_nir[valid].mean()) if valid.any() else 0.0,
        float(sobel_nir[valid].std()) if valid.any() else 0.0,
        float(np.percentile(sobel_nir[valid], 90)) if valid.any() else 0.0,
        float(sobel_alb[valid].mean()) if valid.any() else 0.0,
        float(sobel_alb[valid].std()) if valid.any() else 0.0,
        float(np.percentile(sobel_alb[valid], 90)) if valid.any() else 0.0,
        float((prod["ndwi"][valid] >= 0.05).mean()) if valid.any() else 0.0,
        float((prod["ndvi"][valid] >= 0.35).mean()) if valid.any() else 0.0,
    ], dtype=np.float32)

    # Land-cover class fractions + albedo stats (14 dims -> total 32 + 10 + 8 + 14 = 64)
    lc = prod["land_cover"][valid] if valid.any() else np.array([], dtype=np.uint8)
    lc_fracs = [float((lc == c).mean()) if len(lc) else 0.0 for c in (1, 2, 3, 4, 5)]
    alb_vals = prod["albedo"][valid] if valid.any() else np.array([0.0], dtype=np.float32)
    extra = np.array([
        *lc_fracs,
        float(alb_vals.mean()),
        float(alb_vals.std()),
        float(prod["ndvi"][valid].mean()) if valid.any() else 0.0,
        float(prod["ndbi"][valid].mean()) if valid.any() else 0.0,
        float(prod["ndwi"][valid].mean()) if valid.any() else 0.0,
        float(prod["bsi"][valid].mean()) if valid.any() else 0.0,
        float((prod["ndbi"][valid] >= 0.0).mean()) if valid.any() else 0.0,
        float((prod["bsi"][valid] >= 0.1).mean()) if valid.any() else 0.0,
        float(valid.mean()),
    ], dtype=np.float32)

    vec = np.concatenate([h_ndvi, h_ndbi, h_ndwi, h_bsi, band_stats_arr, edge_stats, extra])
    norm = float(np.linalg.norm(vec))
    return (vec / norm).astype(np.float32) if norm > 1e-8 else vec


def embed_uploaded_image(image_bytes: bytes) -> np.ndarray:
    """Convert an uploaded PNG/JPEG reference satellite image into a compatible 64-dim embedding."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
    arr = np.asarray(rgb, dtype=np.float32) / 255.0
    red, green, blue = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    # Approximate optical spectral proxies from RGB for cross-modal matching
    veg_proxy = np.clip((green - red) / np.maximum(green + red, 1e-4), -0.5, 0.85)
    built_proxy = np.clip((red - green) / np.maximum(red + green, 1e-4), -0.5, 0.6)
    water_proxy = np.clip((blue - red) / np.maximum(blue + red, 1e-4), -0.6, 0.6)
    bsi_proxy = np.clip(((red + blue) - green) / np.maximum(red + blue + green, 1e-4), -0.5, 0.5)
    valid = np.ones((64, 64), dtype=bool)
    albedo = (red + green + blue) / 3.0

    sobel_alb = np.hypot(ndimage.sobel(albedo, axis=0), ndimage.sobel(albedo, axis=1))
    band_stats = np.array([
        float(red.mean()), float(red.std()),
        float(green.mean()), float(green.std()),
        float(blue.mean()), float(blue.std()),
        float(green.mean()), float(green.std()),
        float(red.mean()), float(red.std()),
    ], dtype=np.float32)
    edge_stats = np.array([
        float(sobel_alb.mean()), float(sobel_alb.std()), float(np.percentile(sobel_alb, 90)),
        float(sobel_alb.mean()), float(sobel_alb.std()), float(np.percentile(sobel_alb, 90)),
        float((water_proxy >= 0.08).mean()),
        float((veg_proxy >= 0.08).mean()),
    ], dtype=np.float32)
    extra = np.array([
        float((water_proxy >= 0.08).mean()),
        float((veg_proxy >= 0.12).mean()),
        float(((veg_proxy >= 0.03) & (veg_proxy < 0.12)).mean()),
        float((built_proxy >= 0.04).mean()),
        float((bsi_proxy >= 0.05).mean()),
        float(albedo.mean()), float(albedo.std()),
        float(veg_proxy.mean()), float(built_proxy.mean()), float(water_proxy.mean()), float(bsi_proxy.mean()),
        float((built_proxy >= 0.04).mean()), float((bsi_proxy >= 0.05).mean()), 1.0,
    ], dtype=np.float32)
    vec = np.concatenate([
        _hist8(veg_proxy, valid, -0.5, 0.85),
        _hist8(built_proxy, valid, -0.5, 0.6),
        _hist8(water_proxy, valid, -0.6, 0.6),
        _hist8(bsi_proxy, valid, -0.5, 0.5),
        band_stats,
        edge_stats,
        extra,
    ])
    norm = float(np.linalg.norm(vec))
    return (vec / norm).astype(np.float32) if norm > 1e-8 else vec
