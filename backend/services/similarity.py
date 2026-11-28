"""
similarity.py  -  the "Similar Agent"

Compares the answers of the two marking agents (category) and the two fill-form
agents (fields):
  * similarity >= threshold (default 80%)  -> PASS, keep the answer with the best reason
  * otherwise                              -> RETRY (once only, decided by the analyst)

It is deterministic (string/number/date comparison) so the evaluation is repeatable
and it costs no extra LLM call.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from backend.services.form_parser import is_empty
from backend.services.text_utils import text_cosine


def _norm(v: Any) -> str:
    if isinstance(v, list):
        return ", ".join(sorted(_norm(x) for x in v))
    if isinstance(v, bool):
        return "yes" if v else "no"
    s = str(v).lower().strip()
    s = re.sub(r"[\s\-_.,;:!?'\"()\[\]，。：；！？（）]+", " ", s)
    return s.strip()


def value_similarity(a: Any, b: Any) -> float:
    """1.0 = same meaning, 0.0 = completely different."""
    ea, eb = is_empty(a), is_empty(b)
    if ea and eb:
        return 1.0
    if ea or eb:
        return 0.0
    if isinstance(a, list) or isinstance(b, list):
        sa = set(a) if isinstance(a, list) else {a}
        sb = set(b) if isinstance(b, list) else {b}
        sa, sb = {_norm(x) for x in sa}, {_norm(x) for x in sb}
        return len(sa & sb) / len(sa | sb)
    na, nb = _norm(a), _norm(b)
    if na == nb:
        return 1.0
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return 1.0 if float(a) == float(b) else 0.0
    if na in nb or nb in na:   # "5F" vs "Hong Kong office, 5F"
        return max(0.8, min(len(na), len(nb)) / max(len(na), len(nb)))
    seq = difflib.SequenceMatcher(None, na, nb).ratio()
    return max(seq, text_cosine(na, nb))


def form_similarity(values_a: dict, values_b: dict, form: dict) -> dict:
    """Average similarity over the fields where at least one agent found a value."""
    per_field = {}
    for f in form["fields"]:
        a, b = values_a.get(f["name"]), values_b.get(f["name"])
        if is_empty(a) and is_empty(b):
            continue
        per_field[f["name"]] = round(value_similarity(a, b), 3)
    overall = sum(per_field.values()) / len(per_field) if per_field else 1.0
    return {"overall": round(overall, 3), "per_field": per_field}


class SimilarityAgent:
    def __init__(self, threshold: float = 0.8):
        self.threshold = threshold

    # category: 2 marking agents
    def check_category(self, a: dict, b: dict) -> dict:
        """a/b = {"category", "confidence", "reason"}."""
        same = bool(a.get("category")) and a.get("category") == b.get("category")
        best = a if (a.get("confidence") or 0) >= (b.get("confidence") or 0) else b
        if same:
            # same category -> keep the reason with the higher confidence / more detail
            if (a.get("confidence") or 0) == (b.get("confidence") or 0):
                best = a if len(a.get("reason", "")) >= len(b.get("reason", "")) else b
        return {"similarity": 1.0 if same else 0.0, "passed": same, "chosen": best}

    # forms: 2 fill-form agents
    def check_forms(self, a: dict, b: dict, form: dict) -> dict:
        """
        a/b = parse_filled_form() results {"values", "issues", "missing_required"}.
        Returns {"similarity", "passed", "per_field", "values", "disagreements"}.
        """
        sim = form_similarity(a["values"], b["values"], form)
        merged, disagreements = self.merge(a, b, form, sim["per_field"])
        return {"similarity": sim["overall"], "passed": sim["overall"] >= self.threshold,
                "per_field": sim["per_field"], "values": merged, "disagreements": disagreements}

    def merge(self, a: dict, b: dict, form: dict, per_field: dict) -> tuple[dict, list[str]]:
        """Field by field: keep agreed values; on conflict prefer the cleaner answer."""
        def quality(r):  # fewer issues, more fields filled = better
            filled = sum(not is_empty(v) for v in r["values"].values())
            return filled - 2 * len(r.get("issues", [])) - len(r.get("missing_required", []))

        primary, secondary = (a, b) if quality(a) >= quality(b) else (b, a)
        merged, disagreements = {}, []
        for f in form["fields"]:
            name = f["name"]
            va, vb = primary["values"].get(name), secondary["values"].get(name)
            if is_empty(va) and not is_empty(vb):
                merged[name] = vb
            else:
                merged[name] = va
            if name in per_field and per_field[name] < self.threshold:
                disagreements.append(name)
        return merged, disagreements
