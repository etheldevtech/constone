"""
form_parser.py
"AI generated JSON is a disaster" -> the LLM fills a plain-text form instead:

    === FORM: Hardware Repair ===
    Device type: Laptop
    Asset tag: LT-0457
    Location: Hong Kong office, 5F
    === END FORM ===

This module (1) renders the empty form for the prompt and (2) reads the filled
form back with normal Python code, validating / normalising each value by type.
"""

from __future__ import annotations

import difflib
import re
from datetime import date, datetime
from typing import Any

EMPTY_VALUES = {"", "n/a", "na", "none", "null", "nil", "unknown", "not mentioned",
                "not provided", "not specified", "not stated", "-", "--", "?", "無", "沒有", "不適用"}

FORM_START = "=== FORM"
FORM_END = "=== END FORM ==="


# Render
def render_form_template(form: dict, include_hints: bool = True) -> str:
    """Empty form shown to the LLM."""
    lines = [f"=== FORM: {form['name']} ==="]
    for f in form["fields"]:
        lines.append(f"{f['label']}: ")
    lines.append(FORM_END)
    if include_hints:
        lines.append("")
        lines.append("Field guide:")
        for f in form["fields"]:
            hint = f"- {f['label']} ({_type_hint(f)}{', required' if f.get('required') else ''})"
            if f.get("description"):
                hint += f": {f['description']}"
            if f.get("example"):
                hint += f" e.g. {f['example']}"
            lines.append(hint)
    return "\n".join(lines)


def _type_hint(field: dict) -> str:
    t = field.get("type", "text")
    if t in ("select", "multiselect"):
        joiner = "one of" if t == "select" else "any of, comma separated"
        return f"{joiner}: {' | '.join(field.get('options', []))}"
    return {
        "date": "date YYYY-MM-DD",
        "datetime": "date and time YYYY-MM-DD HH:MM",
        "number": "number",
        "email": "email address",
        "phone": "phone number",
        "boolean": "Yes or No",
        "textarea": "free text, can be several sentences",
    }.get(t, "short text")


def render_filled_form(form: dict, values: dict) -> str:
    """A filled form (used for few-shot examples)."""
    lines = [f"=== FORM: {form['name']} ==="]
    for f in form["fields"]:
        v = values.get(f["name"])
        if isinstance(v, list):
            v = ", ".join(map(str, v))
        if isinstance(v, bool):
            v = "Yes" if v else "No"
        lines.append(f"{f['label']}: {v if v not in (None, '') else 'N/A'}")
    lines.append(FORM_END)
    return "\n".join(lines)


# Parse
_LINE_RE = re.compile(r"^\s*(?:[-*•]\s*)?\**\s*([^:：\n]{1,80}?)\s*\**\s*[:：]\s*(.*)$")


def _norm_label(s: str) -> str:
    return re.sub(r"[^a-z0-9一-鿿]+", " ", s.lower()).strip()


def parse_filled_form(text: str, form: dict, reference_date: date | None = None) -> dict:
    """
    Read the LLM output back into {field_name: value}.
    Returns {"values": {...}, "issues": [...], "missing_required": [...], "raw": {...}}
    """
    fields = form["fields"]
    by_label = {_norm_label(f["label"]): f for f in fields}
    by_label.update({_norm_label(f["name"].replace("_", " ")): f for f in fields})

    # only look inside the form block if the model echoed it
    block = text or ""
    if FORM_START in block:
        block = block[block.index(FORM_START):]
        block = block.split("\n", 1)[1] if "\n" in block else ""
    if FORM_END in block:
        block = block[:block.index(FORM_END)]

    raw: dict[str, str] = {}
    current: str | None = None
    for line in block.splitlines():
        m = _LINE_RE.match(line)
        matched_field = None
        if m:
            key = _norm_label(m.group(1))
            matched_field = by_label.get(key)
            if not matched_field:
                close = difflib.get_close_matches(key, list(by_label), n=1, cutoff=0.85)
                matched_field = by_label[close[0]] if close else None
        if matched_field:
            current = matched_field["name"]
            if current not in raw:          # first answer wins
                raw[current] = m.group(2).strip()
            else:
                current = None
        elif current and line.strip() and matched_field is None and not m:
            # continuation of a multi-line value (textarea)
            raw[current] = (raw[current] + "\n" + line.strip()).strip()

    values: dict[str, Any] = {}
    issues: list[str] = []
    for f in fields:
        value, issue = normalise_value(raw.get(f["name"], ""), f, reference_date)
        values[f["name"]] = value
        if issue:
            issues.append(issue)
    missing = [f["name"] for f in fields if f.get("required") and values.get(f["name"]) in (None, "", [])]
    return {"values": values, "issues": issues, "missing_required": missing, "raw": raw}


# Value normalisation by type
def is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return str(value).strip().strip(".").strip().lower() in EMPTY_VALUES


def normalise_value(value: Any, field: dict, reference_date: date | None = None) -> tuple[Any, str | None]:
    """Return (normalised_value, issue_or_None). Empty -> None."""
    if is_empty(value):
        return None, None
    if not isinstance(value, str):
        if field.get("type") == "boolean" and isinstance(value, bool):
            return value, None
        if field.get("type") == "multiselect" and isinstance(value, list):
            value = ", ".join(map(str, value))
        else:
            value = str(value)
    v = value.strip().strip('"').strip("'").strip()
    t = field.get("type", "text")
    name = field["name"]

    if t in ("text", "textarea"):
        return v, None
    if t == "number":
        m = re.search(r"-?\d+(?:[.,]\d+)?", v.replace(",", ""))
        if not m:
            return None, f"{name}: '{v}' is not a number"
        n = float(m.group(0))
        return (int(n) if n.is_integer() else n), None
    if t == "email":
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", v)
        return (m.group(0).lower(), None) if m else (None, f"{name}: '{v}' is not an email")
    if t == "phone":
        m = re.search(r"\+?[\d][\d\s\-()]{6,}\d", v)
        return (re.sub(r"\s+", " ", m.group(0)).strip(), None) if m else (None, f"{name}: '{v}' is not a phone number")
    if t == "boolean":
        lv = v.lower()
        if lv in ("yes", "y", "true", "1", "是", "需要", "要"):
            return True, None
        if lv in ("no", "n", "false", "0", "否", "不需要", "不要"):
            return False, None
        return None, f"{name}: '{v}' is not Yes/No"
    if t == "select":
        opt = match_option(v, field.get("options", []))
        return (opt, None) if opt else (None, f"{name}: '{v}' is not one of {field.get('options')}")
    if t == "multiselect":
        parts = [p.strip() for p in re.split(r"[,;/、，]|\band\b", v) if p.strip()]
        chosen, bad = [], []
        for p in parts:
            opt = match_option(p, field.get("options", []))
            if not opt:
                bad.append(p)
            elif opt not in chosen:
                chosen.append(opt)
        issue = f"{name}: unknown option(s) {bad}" if bad else None
        return (chosen or None), issue
    if t == "date":
        d = parse_date(v, reference_date)
        return (d.isoformat(), None) if d else (v, f"{name}: could not read date '{v}' (kept as text)")
    if t == "datetime":
        dt = parse_datetime(v, reference_date)
        return (dt, None) if dt else (v, f"{name}: could not read date/time '{v}' (kept as text)")
    return v, None


def match_option(value: str, options: list[str]) -> str | None:
    lv = value.strip().lower()
    for o in options:
        if o.lower() == lv:
            return o
    for o in options:                       # "Laptop computer" -> "Laptop"
        if o.lower() in lv or (len(lv) > 2 and lv in o.lower()):
            return o
    close = difflib.get_close_matches(lv, [o.lower() for o in options], n=1, cutoff=0.75)
    if close:
        return next(o for o in options if o.lower() == close[0])
    return None


_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})
_MONTHS["sept"] = 9


def parse_date(text: str, reference_date: date | None = None) -> date | None:
    ref = reference_date or date.today()
    s = text.strip().lower().replace(",", " ")
    s = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s)
    s = re.sub(r"\s+", " ", s)

    def make(y, m, d):
        try:
            return date(int(y), int(m), int(d))
        except ValueError:
            return None

    if m := re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s):          # 2026-12-01
        return make(*m.groups())
    if m := re.search(r"(?:(\d{4})\s*年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号號]?", s):  # 2026年12月1日
        y = m.group(1) or ref.year
        return make(y, m.group(2), m.group(3))
    if m := re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", s):        # 01/12/2026 (HK: D/M/Y)
        d, mo, y = m.groups()
        y = int(y) + 2000 if len(y) == 2 else int(y)
        return make(y, mo, d)
    if m := re.search(r"(\d{1,2}) ([a-z]+)(?: (\d{4}))?", s):              # 1 dec 2026
        mo = _MONTHS.get(m.group(2))
        if mo:
            return make(m.group(3) or _year_for(ref, mo, int(m.group(1))), mo, m.group(1))
    if m := re.search(r"([a-z]+) (\d{1,2})(?: (\d{4}))?", s):              # december 1 2026
        mo = _MONTHS.get(m.group(1))
        if mo:
            return make(m.group(3) or _year_for(ref, mo, int(m.group(2))), mo, m.group(2))
    if m := re.search(r"(\d{1,2})[/](\d{1,2})$", s):                       # 1/12
        return make(_year_for(ref, int(m.group(2)), int(m.group(1))), m.group(2), m.group(1))
    return None


def _year_for(ref: date, month: int, day: int) -> int:
    """No year given: choose the next occurrence relative to the email date."""
    try:
        candidate = date(ref.year, month, day)
    except ValueError:
        return ref.year
    return ref.year if (candidate - ref).days >= -60 else ref.year + 1


def parse_datetime(text: str, reference_date: date | None = None) -> str | None:
    d = parse_date(text, reference_date)
    if not d:
        return None
    t = re.search(r"(\d{1,2})[:.](\d{2})\s*(am|pm)?|(\d{1,2})\s*(am|pm)", text.lower())
    if not t:
        return d.isoformat()
    if t.group(1):
        h, mi, ap = int(t.group(1)), int(t.group(2)), t.group(3)
    else:
        h, mi, ap = int(t.group(4)), 0, t.group(5)
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    try:
        return datetime(d.year, d.month, d.day, h, mi).isoformat(timespec="minutes")
    except ValueError:
        return d.isoformat()
