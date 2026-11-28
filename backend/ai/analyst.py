"""
The AI analyst: one email in, a category and a filled form out.

  1. Clean the email (email_text.clean_email).
  2. Two marking agents read ALL active categories (description, examples,
     keyword hints) and answer CATEGORY / CONFIDENCE / REASON as plain text.
  3. The similar agent compares the two answers. Same category: pass, keep
     the best reason. Different: retry once, then majority vote + Needs Review.
  4. Two fill-form agents fill the plain-text form of the chosen category.
     Python reads the forms back (form_text.parse_filled_form).
  5. The similar agent compares the two forms. At least 80 % alike: pass,
     otherwise retry once. The two forms are merged field by field.
  6. Confidence below the threshold, or agents still disagreeing: Needs Review.

Every agent is the same local model with its own system prompt and temperature.
"""

from __future__ import annotations

import difflib
import re
import time
from datetime import date, datetime

from backend.ai import feedback
from backend.ai.email_text import clean_email, keyword_hits
from backend.ai.form_text import compare_forms, form_template, is_empty, parse_filled_form
from backend.ai.llm import get_llm
from backend.db import get_db

MARKING_AGENTS = [
    {
        "name": "marker_intent",
        "temperature": 0.1,
        "system": (
            "You are a help-desk triage specialist. You read the WHOLE email and decide the "
            "category from what the sender actually wants (their intent), not from single "
            "words. Words like 'laptop' or 'printer' can appear in emails that are really "
            "about something else. Keyword hints are only hints and may be misleading. "
            "Emails can be written in English or Chinese."
        ),
    },
    {
        "name": "marker_action",
        "temperature": 0.3,
        "system": (
            "You are a senior IT support engineer. For each email you ask: what work must "
            "the support team actually do to solve this request? Choose the category whose "
            "description matches that work. If the email has several topics, choose the "
            "main request. Emails can be written in English or Chinese."
        ),
    },
]

FILL_AGENTS = [
    {
        "name": "filler_exact",
        "temperature": 0.0,
        "system": (
            "You fill in help-desk ticket forms from emails. Copy facts exactly as written "
            "in the email. Never invent information: if the email does not give a value, "
            "write N/A. Keep one line per field and keep the field labels unchanged."
        ),
    },
    {
        "name": "filler_careful",
        "temperature": 0.2,
        "system": (
            "You are a careful data-entry clerk. Read the email twice, then fill in every "
            "field of the form using only information stated in the email (including the "
            "sender details given). Use the requested format for dates and options. Write "
            "N/A when the information is missing. Do not add fields or comments."
        ),
    },
]

URGENT_WORDS = re.compile(
    r"\b(urgent|asap|immediately|critical|emergency|right away|down for everyone)\b|緊急|急|立即|馬上|马上", re.I)


# Prompts
def marking_prompt(email_text: str, received: str, categories: list[dict],
                   examples: dict[str, list[str]], hits: list[dict]) -> str:
    lines = ["CATEGORIES:"]
    for i, c in enumerate(categories, 1):
        lines.append(f"{i}. {c['name']}")
        lines.append(f"   Description: {c['description']}")
        for ex in examples.get(c["id"], []):
            lines.append(f'   Example: "{ex}"')
    if hits:
        hint_lines = [f"- '{', '.join(dict.fromkeys(h['subject_hits'] + h['content_hits']))}' "
                      f"are keywords of {h['category']}" for h in hits[:3]]
    else:
        hint_lines = ["No configured keywords were found in this email."]
    lines += [
        "",
        "KEYWORD HINTS (supporting signal only, may be misleading):",
        *hint_lines,
        "",
        f"EMAIL (received {received}):",
        "<<<",
        email_text,
        ">>>",
        "",
        "Decide the ONE category that best matches the sender's main request.",
        "Answer with exactly these three lines and nothing else:",
        "CATEGORY: <category name copied exactly from the list>",
        "CONFIDENCE: <number 0-100, how sure you are>",
        "REASON: <one short sentence describing the sender's intent>",
    ]
    return "\n".join(lines)


def fill_prompt(email_text: str, received: str, sender: str, category: dict,
                form: dict, example: str | None) -> str:
    parts = [f"The email below was classified as: {category['name']}.", ""]
    if example:
        parts += ["Here is a correctly filled example from a previous email:", "", example, ""]
    parts += [
        f"EMAIL (received {received}, sender: {sender}):",
        "<<<",
        email_text,
        ">>>",
        "",
        "Fill in this form. Write the value after each colon. Write N/A if the email does not say.",
        "Return ONLY the form, from the '=== FORM' line to the '=== END FORM ===' line.",
        "",
        form_template(form),
    ]
    return "\n".join(parts)


# Reading a marking agent's answer
def parse_marking(text: str, categories: list[dict]) -> dict:
    """CATEGORY / CONFIDENCE (0-100) / REASON. The category name is matched loosely."""
    out = {"category": None, "category_id": None, "confidence": 0.0, "reason": "", "raw": text}
    m_cat = re.search(r"CATEGORY\s*[:：]\s*(.+)", text or "", re.I)
    m_conf = re.search(r"CONFIDENCE\s*[:：]\s*(\d+(?:\.\d+)?)\s*(%)?", text or "", re.I)
    m_reason = re.search(r"REASON\s*[:：]\s*(.+)", text or "", re.I | re.S)
    if m_cat:
        cat = _match_category(m_cat.group(1), categories)
        if cat:
            out["category"], out["category_id"] = cat["name"], cat["id"]
    if m_conf:
        v = float(m_conf.group(1))
        as_fraction = v <= 1 and not m_conf.group(2) and "." in m_conf.group(1)     # "0.7" means 70
        out["confidence"] = max(0.0, min(100.0, v * 100 if as_fraction else v))
    if m_reason:
        out["reason"] = " ".join(m_reason.group(1).split())[:400]
    return out


def _match_category(answer: str, categories: list[dict]) -> dict | None:
    """Exact name, a name inside the answer, a close spelling, or the list number."""
    a = answer.strip().strip("*\"'`.<>[] ").lower()
    a = re.sub(r"^\d+[.)]\s*", "", a)                    # "3. Printer Issue"
    names = {c["name"].lower(): c for c in categories}
    if a in names:
        return names[a]
    for name, c in names.items():                        # "Printer Issue (hardware)"
        if name in a or (len(a) > 3 and a in name):
            return c
    close = difflib.get_close_matches(a, list(names), n=1, cutoff=0.7)
    if close:
        return names[close[0]]
    m = re.match(r"^(\d+)$", answer.strip())
    if m and 1 <= int(m.group(1)) <= len(categories):
        return categories[int(m.group(1)) - 1]
    return None


class SimilarAgent:
    """Compares the two answers of each agent pair. It makes no LLM call, so results repeat."""

    def __init__(self, threshold: float = 0.8):
        self.threshold = threshold

    def check_category(self, a: dict, b: dict) -> dict:
        """a, b = parse_marking() results. Passes when both chose the same category."""
        same = bool(a.get("category")) and a.get("category") == b.get("category")
        best = a if (a.get("confidence") or 0) >= (b.get("confidence") or 0) else b
        if same and (a.get("confidence") or 0) == (b.get("confidence") or 0):
            best = a if len(a.get("reason", "")) >= len(b.get("reason", "")) else b   # more detail
        return {"similarity": 1.0 if same else 0.0, "passed": same, "chosen": best}

    def check_forms(self, a: dict, b: dict, form: dict) -> dict:
        """
        a, b = parse_filled_form() results. Passes when the forms are at least
        `threshold` alike. The better form is kept and its empty fields are
        filled from the other form.
        """
        similarity = compare_forms(a["values"], b["values"], form)

        def quality(fill):          # more fields filled, fewer problems = better
            filled = sum(not is_empty(v) for v in fill["values"].values())
            return filled - 2 * len(fill.get("issues", [])) - len(fill.get("missing_required", []))

        primary, secondary = (a, b) if quality(a) >= quality(b) else (b, a)
        merged = {}
        for f in form["fields"]:
            mine, other = primary["values"].get(f["name"]), secondary["values"].get(f["name"])
            merged[f["name"]] = other if is_empty(mine) and not is_empty(other) else mine
        return {
            "similarity": similarity["overall"],
            "passed": similarity["overall"] >= self.threshold,
            "per_field": similarity["per_field"],
            "values": merged,
            "issues": primary.get("issues", []),
            "disagreements": [name for name, s in similarity["per_field"].items() if s < self.threshold],
        }


class EmailAnalyst:
    def __init__(self, llm=None, db=None, use_feedback: bool = True):
        self.db = db or get_db()
        self.settings = self.db.settings.get()
        self.llm = llm or get_llm(self.settings.get("llm_model"))
        self.use_feedback = use_feedback                 # use staff-verified examples (fine tune)
        self.similar = SimilarAgent(self.settings.get("similarity_threshold", 0.8))
        self.max_retries = int(self.settings.get("max_retries", 1))

    def analyze(self, subject: str, body: str, sender_name: str = "", sender_email: str = "",
                received_at: str | None = None) -> dict:
        """Run steps 1-6 on one email. Nothing is saved."""
        started, calls_before = time.time(), getattr(self.llm, "calls", 0)
        categories = [c for c in self.db.categories.all() if c.get("active", True)]
        if not categories:
            raise ValueError("no active categories configured")

        cleaned = clean_email(subject, body)                                      # step 1
        received = (received_at or datetime.now().isoformat())[:10]

        mark = self._mark_category(cleaned, received, categories)                # steps 2-3
        category, review_reasons = mark["category"], mark["review_reasons"]
        result = {
            "category_id": category["id"] if category else None,
            "category": category["name"] if category else None,
            "confidence": round(mark["confidence"], 3),
            "reason": mark["reason"],
            "language": cleaned["language"],
            "keyword_hints": mark["keyword_hints"],
            "fields": {}, "field_issues": [], "missing_required": [], "field_disagreements": [],
            "form_id": None, "form_version": None,
            "agents": {"marking": mark["rounds"],
                       "category_check": {"passed": mark["passed"], "rounds": len(mark["rounds"])}},
            "suggested_priority": None,
        }

        if category and category.get("form_id"):                                  # steps 4-5
            sender = f"{sender_name} <{sender_email}>".strip() if sender_email else (sender_name or "unknown")
            fill = self._fill_form(cleaned, received, sender, category)
            result["agents"]["filling"] = fill.pop("rounds")
            result["agents"]["form_check"] = check = fill.pop("check")
            result.update(fill)
            if not check["passed"]:
                review_reasons.append(f"fill-form agents only {check['similarity']:.0%} similar "
                                      f"(fields: {', '.join(result['field_disagreements']) or '-'})")

        threshold = float(self.settings.get("confidence_threshold", 0.6))        # step 6
        if result["confidence"] < threshold:
            review_reasons.append(f"confidence {result['confidence']:.2f} below threshold {threshold:.2f}")
        result["needs_review"] = bool(review_reasons)
        result["review_reasons"] = review_reasons
        if category:
            default = category.get("default_priority", "Normal")
            urgent = URGENT_WORDS.search(cleaned["text"]) and default in ("Low", "Normal")
            result["suggested_priority"] = "High" if urgent else default
        result["cleaned_email"] = cleaned
        result["model"] = getattr(self.llm, "name", "unknown")
        result["llm_calls"] = getattr(self.llm, "calls", 0) - calls_before
        result["processing_seconds"] = round(time.time() - started, 2)
        return result

    def _mark_category(self, cleaned: dict, received: str, categories: list[dict]) -> dict:
        """Steps 2-3: two marking agents, the similar agent, one retry, then a vote."""
        hits = keyword_hits(cleaned["subject"], cleaned["body"], categories)
        examples = feedback.examples_for_categories(
            cleaned["text"], categories, k=int(self.settings.get("few_shot_examples_per_category", 2)),
            db=self.db, use_feedback=self.use_feedback)
        prompt = marking_prompt(cleaned["text"], received, categories, examples, hits)

        rounds = []
        for attempt in range(self.max_retries + 1):
            answers = []
            for agent in MARKING_AGENTS:                  # a retry runs a little hotter for variety
                reply = self.llm.generate(agent["system"], prompt, temperature=agent["temperature"] + 0.2 * attempt)
                answers.append({**parse_marking(reply, categories), "agent": agent["name"], "attempt": attempt})
            rounds.append(answers)
            check = self.similar.check_category(answers[0], answers[1])
            if check["passed"]:
                break

        chosen, review_reasons = check["chosen"], []
        if check["passed"]:
            confidence = sum(a["confidence"] for a in rounds[-1]) / len(rounds[-1]) / 100
        else:
            # Still different after the retry: majority vote over every answer, with lower confidence
            all_answers = [a for r in rounds for a in r]
            votes: dict[str, list[dict]] = {}
            for a in all_answers:
                if a["category_id"]:
                    votes.setdefault(a["category_id"], []).append(a)
            if votes:
                winner = max(votes, key=lambda k: (len(votes[k]), max(x["confidence"] for x in votes[k])))
                group = votes[winner]
                chosen = max(group, key=lambda a: a["confidence"])
                share = len(group) / len(all_answers)
                confidence = share * (sum(a["confidence"] for a in group) / len(group) / 100) * 0.75
            else:
                confidence = 0.0
            review_reasons.append("marking agents disagree on the category")

        category = next((c for c in categories if c["id"] == chosen.get("category_id")), None)
        if not category:
            review_reasons.append("AI could not choose a category")
            confidence = 0.0
        return {"category": category, "confidence": confidence, "reason": chosen.get("reason", ""),
                "keyword_hints": hits[:3], "rounds": rounds, "passed": check["passed"],
                "review_reasons": review_reasons}

    def _fill_form(self, cleaned: dict, received: str, sender: str, category: dict) -> dict:
        """Steps 4-5: two fill-form agents, the similar agent, one retry, then merge."""
        form = self.db.forms.get(category["form_id"])
        try:
            email_date = date.fromisoformat(received[:10])      # gives the year for dates like "1 Dec"
        except ValueError:
            email_date = date.today()
        example = (feedback.example_filled_form(cleaned["text"], category["id"], form, db=self.db)
                   if self.use_feedback else None)
        prompt = fill_prompt(cleaned["text"], received, sender, category, form, example)

        rounds = []
        for attempt in range(self.max_retries + 1):
            fills = []
            for agent in FILL_AGENTS:
                reply = self.llm.generate(agent["system"], prompt, temperature=agent["temperature"] + 0.1 * attempt)
                fills.append({**parse_filled_form(reply, form, reference_date=email_date),
                              "agent": agent["name"], "attempt": attempt, "raw_text": reply})
            rounds.append([{k: v for k, v in f.items() if k != "raw"} for f in fills])
            check = self.similar.check_forms(fills[0], fills[1], form)
            if check["passed"]:
                break

        values = check["values"]
        return {
            "fields": values,
            "field_issues": check["issues"],
            "missing_required": [f["name"] for f in form["fields"]
                                 if f.get("required") and values.get(f["name"]) in (None, "", [])],
            "field_disagreements": [] if check["passed"] else check["disagreements"],
            "form_id": form["id"],
            "form_version": form.get("version", 1),
            "rounds": rounds,
            "check": {"passed": check["passed"], "rounds": len(rounds),
                      "similarity": check["similarity"], "per_field": check["per_field"]},
        }
