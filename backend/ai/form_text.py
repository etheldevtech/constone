"""
The plain-text form that the AI fills in.

A small local model writes broken JSON too often, so the AI fills in a
plain-text form instead, and normal Python reads it back:

    === FORM: Hardware Repair Form ===
    Device type: Laptop
    Asset tag: LT-0457
    Location: Hong Kong office, 5F
    === END FORM ===

form_template()      the empty form + field guide, as given to the AI
filled_form()        a filled form (used as a few-shot example)
parse_filled_form()  read the AI's answer back into {field_name: value}
normalise_value()    check / convert one value by its field type
value_similarity()   how alike two values are (similar agent, evaluation)
compare_forms()      how alike two filled forms are
"""

from __future__ import annotations

import difflib
import re
from datetime import date, datetime
from typing import Any

from backend.ai.email_text import text_similarity

FORM_START = "=== FORM"
FORM_END = "=== END FORM ==="

# Answers that mean "the email does not say"
EMPTY_VALUES = {"", "n/a", "na", "none", "null", "nil", "unknown", "not mentioned",
                "not provided", "not specified", "not stated", "-", "--", "?", "無", "沒有", "不適用"}

TYPE_HINTS = {
    "date": "date YYYY-MM-DD",
    "datetime": "date and time YYYY-MM-DD HH:MM",
    "number": "number",
    "email": "email address",
    "phone": "phone number",
    "boolean": "Yes or No",
    "textarea": "free text, can be several sentences",
}

MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}
MONTHS.update({name[:3]: number for name, number in list(MONTHS.items())})
MONTHS["sept"] = 9

# "Label: value", also "- **Label**： value"
LINE_RE = re.compile(r"^\s*(?:[-*•]\s*)?\**\s*([^:：\n]{1,80}?)\s*\**\s*[:：]\s*(.*)$")


# Writing forms
def form_template(form: dict) -> str:
    """The empty form followed by a guide that explains each field."""
    lines = [f"=== FORM: {form['name']} ==="]
    lines += [f"{f['label']}: " for f in form["fields"]]
    lines += [FORM_END, "", "Field guide:"]
    for f in form["fields"]:
        kind = f.get("type", "text")
        if kind in ("select", "multiselect"):
            joiner = "one of" if kind == "select" else "any of, comma separated"
            kind_hint = f"{joiner}: {' | '.join(f.get('options', []))}"
        else:
            kind_hint = TYPE_HINTS.get(kind, "short text")
        hint = f"- {f['label']} ({kind_hint}{', required' if f.get('required') else ''})"
        if f.get("description"):
            hint += f": {f['description']}"
        if f.get("example"):
            hint += f" e.g. {f['example']}"
        lines.append(hint)
    return "\n".join(lines)


def filled_form(form: dict, values: dict) -> str:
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


# Reading forms
def parse_filled_form(text: str, form: dict, reference_date: date | None = None) -> dict:
    """
    Read the AI's filled form. Labels are matched loosely: case, markdown bold,
    full-width colon, the field name instead of the label, small typos.
    Returns {"values": {name: value}, "issues": [...], "missing_required": [...], "raw": {name: text}}.
    """
    def key(label: str) -> str:
        return re.sub(r"[^a-z0-9一-鿿]+", " ", label.lower()).strip()

    fields = form["fields"]
    by_label = {key(f["label"]): f for f in fields}
    by_label.update({key(f["name"].replace("_", " ")): f for f in fields})

    block = text or ""                  # read only inside the form block, if the AI wrote one
    if FORM_START in block:
        block = block[block.index(FORM_START):]
        block = block.split("\n", 1)[1] if "\n" in block else ""
    if FORM_END in block:
        block = block[:block.index(FORM_END)]

    raw: dict[str, str] = {}
    current: str | None = None
    for line in block.splitlines():
        m = LINE_RE.match(line)
        field = None
        if m:
            k = key(m.group(1))
            field = by_label.get(k)
            if not field:
                close = difflib.get_close_matches(k, list(by_label), n=1, cutoff=0.85)
                field = by_label[close[0]] if close else None
        if field:
            current = field["name"]
            if current not in raw:          # the first answer for a field wins
                raw[current] = m.group(2).strip()
            else:
                current = None
        elif current and line.strip() and not m:
            raw[current] = (raw[current] + "\n" + line.strip()).strip()   # next line of a long answer

    values: dict[str, Any] = {}
    issues: list[str] = []
    for f in fields:
        values[f["name"]], issue = normalise_value(raw.get(f["name"], ""), f, reference_date)
        if issue:
            issues.append(issue)
    missing = [f["name"] for f in fields if f.get("required") and values.get(f["name"]) in (None, "", [])]
    return {"values": values, "issues": issues, "missing_required": missing, "raw": raw}


def is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, (list, dict)):
        return len(value) == 0
    return str(value).strip().strip(".").strip().lower() in EMPTY_VALUES


def normalise_value(value: Any, field: dict, reference_date: date | None = None) -> tuple[Any, str | None]:
    """Convert one value to its field type. Returns (value, problem or None). Empty -> None."""
    if is_empty(value):
        return None, None
    if not isinstance(value, str):
        if field.get("type") == "boolean" and isinstance(value, bool):
            return value, None
        value = ", ".join(map(str, value)) if field.get("type") == "multiselect" and isinstance(value, list) \
            else str(value)
    v = value.strip().strip('"').strip("'").strip()
    kind, name = field.get("type", "text"), field["name"]

    if kind in ("text", "textarea"):
        return v, None
    if kind == "number":
        m = re.search(r"-?\d+(?:[.,]\d+)?", v.replace(",", ""))
        if not m:
            return None, f"{name}: '{v}' is not a number"
        n = float(m.group(0))
        return (int(n) if n.is_integer() else n), None
    if kind == "email":
        m = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", v)
        return (m.group(0).lower(), None) if m else (None, f"{name}: '{v}' is not an email")
    if kind == "phone":
        m = re.search(r"\+?[\d][\d\s\-()]{6,}\d", v)
        return (re.sub(r"\s+", " ", m.group(0)).strip(), None) if m else (None, f"{name}: '{v}' is not a phone number")
    if kind == "boolean":
        if v.lower() in ("yes", "y", "true", "1", "是", "需要", "要"):
            return True, None
        if v.lower() in ("no", "n", "false", "0", "否", "不需要", "不要"):
            return False, None
        return None, f"{name}: '{v}' is not Yes/No"
    if kind == "select":
        option = _match_option(v, field.get("options", []))
        return (option, None) if option else (None, f"{name}: '{v}' is not one of {field.get('options')}")
    if kind == "multiselect":
        chosen, unknown = [], []
        for part in (p.strip() for p in re.split(r"[,;/、，]|\band\b", v)):
            if not part:
                continue
            option = _match_option(part, field.get("options", []))
            if not option:
                unknown.append(part)
            elif option not in chosen:
                chosen.append(option)
        return (chosen or None), (f"{name}: unknown option(s) {unknown}" if unknown else None)
    if kind == "date":
        d = parse_date(v, reference_date)
        return (d.isoformat(), None) if d else (v, f"{name}: could not read date '{v}' (kept as text)")
    if kind == "datetime":
        dt = parse_datetime(v, reference_date)
        return (dt, None) if dt else (v, f"{name}: could not read date/time '{v}' (kept as text)")
    return v, None


def _match_option(value: str, options: list[str]) -> str | None:
    """Exact option, else an option inside the answer ("Laptop computer" -> "Laptop"), else a close spelling."""
    lv = value.strip().lower()
    for o in options:
        if o.lower() == lv:
            return o
    for o in options:
        if o.lower() in lv or (len(lv) > 2 and lv in o.lower()):
            return o
    close = difflib.get_close_matches(lv, [o.lower() for o in options], n=1, cutoff=0.75)
    return next(o for o in options if o.lower() == close[0]) if close else None


def parse_date(text: str, reference_date: date | None = None) -> date | None:
    """
    Reads 2026-12-01, 2026年12月1日, 01/12/2026 (day first, as in Hong Kong),
    1 Dec 2026, December 1, 1/12. Without a year, the next such day after the
    email date is used.
    """
    ref = reference_date or date.today()
    s = text.strip().lower().replace(",", " ")
    s = re.sub(r"(\d+)(st|nd|rd|th)\b", r"\1", s)
    s = re.sub(r"\s+", " ", s)

    def make(y, m, d):
        try:
            return date(int(y), int(m), int(d))
        except ValueError:
            return None

    def year_for(month: int, day: int) -> int:
        try:
            candidate = date(ref.year, month, day)
        except ValueError:
            return ref.year
        return ref.year if (candidate - ref).days >= -60 else ref.year + 1

    if m := re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s):                        # 2026-12-01
        return make(*m.groups())
    if m := re.search(r"(?:(\d{4})\s*年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号號]?", s):  # 2026年12月1日
        return make(m.group(1) or ref.year, m.group(2), m.group(3))
    if m := re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", s):                      # 01/12/2026
        d, mo, y = m.groups()
        return make(int(y) + 2000 if len(y) == 2 else int(y), mo, d)
    if m := re.search(r"(\d{1,2}) ([a-z]+)(?: (\d{4}))?", s):                            # 1 dec 2026
        if mo := MONTHS.get(m.group(2)):
            return make(m.group(3) or year_for(mo, int(m.group(1))), mo, m.group(1))
    if m := re.search(r"([a-z]+) (\d{1,2})(?: (\d{4}))?", s):                            # december 1 2026
        if mo := MONTHS.get(m.group(1)):
            return make(m.group(3) or year_for(mo, int(m.group(2))), mo, m.group(2))
    if m := re.search(r"(\d{1,2})[/](\d{1,2})$", s):                                     # 1/12
        return make(year_for(int(m.group(2)), int(m.group(1))), m.group(2), m.group(1))
    return None


def parse_datetime(text: str, reference_date: date | None = None) -> str | None:
    """A date as above plus an optional time (14:30, 2:30 pm, 3pm). Returns ISO text."""
    d = parse_date(text, reference_date)
    if not d:
        return None
    t = re.search(r"(\d{1,2})[:.](\d{2})\s*(am|pm)?|(\d{1,2})\s*(am|pm)", text.lower())
    if not t:
        return d.isoformat()
    if t.group(1):
        hour, minute, am_pm = int(t.group(1)), int(t.group(2)), t.group(3)
    else:
        hour, minute, am_pm = int(t.group(4)), 0, t.group(5)
    if am_pm == "pm" and hour < 12:
        hour += 12
    if am_pm == "am" and hour == 12:
        hour = 0
    try:
        return datetime(d.year, d.month, d.day, hour, minute).isoformat(timespec="minutes")
    except ValueError:
        return d.isoformat()


# Comparing forms
def value_similarity(a: Any, b: Any) -> float:
    """1.0 = same meaning, 0.0 = completely different."""
    def norm(v: Any) -> str:
        if isinstance(v, list):
            return ", ".join(sorted(norm(x) for x in v))
        if isinstance(v, bool):
            return "yes" if v else "no"
        return re.sub(r"[\s\-_.,;:!?'\"()\[\]，。：；！？（）]+", " ", str(v).lower().strip()).strip()

    empty_a, empty_b = is_empty(a), is_empty(b)
    if empty_a and empty_b:
        return 1.0
    if empty_a or empty_b:
        return 0.0
    if isinstance(a, list) or isinstance(b, list):
        set_a = {norm(x) for x in (a if isinstance(a, list) else [a])}
        set_b = {norm(x) for x in (b if isinstance(b, list) else [b])}
        return len(set_a & set_b) / len(set_a | set_b)
    na, nb = norm(a), norm(b)
    if na == nb:
        return 1.0
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return 1.0 if float(a) == float(b) else 0.0
    if na in nb or nb in na:                      # "5F" vs "Hong Kong office, 5F"
        return max(0.8, min(len(na), len(nb)) / max(len(na), len(nb)))
    return max(difflib.SequenceMatcher(None, na, nb).ratio(), text_similarity(na, nb))


def compare_forms(values_a: dict, values_b: dict, form: dict) -> dict:
    """Average similarity over the fields where at least one form has a value."""
    per_field = {}
    for f in form["fields"]:
        a, b = values_a.get(f["name"]), values_b.get(f["name"])
        if not (is_empty(a) and is_empty(b)):
            per_field[f["name"]] = round(value_similarity(a, b), 3)
    overall = sum(per_field.values()) / len(per_field) if per_field else 1.0
    return {"overall": round(overall, 3), "per_field": per_field}
