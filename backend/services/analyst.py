"""
analyst.py  (Week 2: AI analyst email)

Pipeline for one email (local Ollama LLM):

  1. Clean the email (signature, disclaimer, quoted replies removed).
  2. Marking agents x2  -> each reads ALL categories (description + examples + keyword
                           hints) and answers CATEGORY / CONFIDENCE / REASON as plain text.
  3. Similar agent      -> both agree? pass (keep the best reason). Else retry once only.
  4. Fill-form agents x2 -> fill the plain-text form of the chosen category.
                           Python reads the form back (no JSON from the LLM).
  5. Similar agent      -> forms >= 80% similar? pass. Else retry once only.
  6. Final confidence; below threshold or still disagreeing -> "Needs Review".
"""

from __future__ import annotations

import difflib
import re
import time
from datetime import date, datetime

from backend.services import fine_tune
from backend.services.email_cleaner import clean_email
from backend.services.form_parser import parse_filled_form, render_form_template
from backend.services.keyword_matcher import format_hints, keyword_hits
from backend.services.llm import LLM, get_llm
from backend.services.similarity import SimilarityAgent
from backend.storage.db import get_db

# Agent definitions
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


# Prompt builders
def build_marking_prompt(email_text: str, received: str, categories: list[dict],
                         examples: dict[str, list[str]], hints: str) -> str:
    lines = ["CATEGORIES:"]
    for i, c in enumerate(categories, 1):
        lines.append(f"{i}. {c['name']}")
        lines.append(f"   Description: {c['description']}")
        for ex in examples.get(c["id"], []):
            lines.append(f'   Example: "{ex}"')
    lines += [
        "",
        "KEYWORD HINTS (supporting signal only, may be misleading):",
        hints,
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


def build_fill_prompt(email_text: str, received: str, sender: str, category: dict,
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
        render_form_template(form, include_hints=True),
    ]
    return "\n".join(parts)


# Parsing the marking answer
def parse_marking(text: str, categories: list[dict]) -> dict:
    out = {"category": None, "category_id": None, "confidence": 0.0, "reason": "", "raw": text}
    m_cat = re.search(r"CATEGORY\s*[:：]\s*(.+)", text or "", re.I)
    m_conf = re.search(r"CONFIDENCE\s*[:：]\s*(\d+(?:\.\d+)?)\s*(%)?", text or "", re.I)
    m_reason = re.search(r"REASON\s*[:：]\s*(.+)", text or "", re.I | re.S)
    if m_cat:
        cat = match_category(m_cat.group(1), categories)
        if cat:
            out["category"], out["category_id"] = cat["name"], cat["id"]
    if m_conf:
        v = float(m_conf.group(1))
        out["confidence"] = max(0.0, min(100.0, v * 100 if v <= 1 and not m_conf.group(2) and "." in m_conf.group(1) else v))
    if m_reason:
        out["reason"] = " ".join(m_reason.group(1).split())[:400]
    return out


def match_category(answer: str, categories: list[dict]) -> dict | None:
    a = answer.strip().strip("*\"'`.<>[] ").lower()
    a = re.sub(r"^\d+[.)]\s*", "", a)      # "3. Printer Issue"
    names = {c["name"].lower(): c for c in categories}
    if a in names:
        return names[a]
    for name, c in names.items():          # "Printer Issue (hardware)"
        if name in a or (len(a) > 3 and a in name):
            return c
    close = difflib.get_close_matches(a, list(names), n=1, cutoff=0.7)
    if close:
        return names[close[0]]
    m = re.match(r"^(\d+)$", answer.strip())
    if m and 1 <= int(m.group(1)) <= len(categories):
        return categories[int(m.group(1)) - 1]
    return None


URGENT_WORDS = re.compile(r"\b(urgent|asap|immediately|critical|emergency|right away|down for everyone)\b|緊急|急|立即|馬上|马上", re.I)


# The analyst
class EmailAnalyst:
    def __init__(self, llm: LLM | None = None, settings: dict | None = None, db=None,
                 use_feedback: bool = True):
        self.db = db or get_db()
        self.use_feedback = use_feedback      # use staff-verified examples (fine tune)
        self.settings = settings or self.db.settings.get()
        self.llm = llm or get_llm(self.settings.get("llm_model"))
        self.similar = SimilarityAgent(self.settings.get("similarity_threshold", 0.8))
        self.max_retries = int(self.settings.get("max_retries", 1))

    # public
    def analyze(self, subject: str, body: str, sender_name: str = "", sender_email: str = "",
                received_at: str | None = None, categories: list[dict] | None = None,
                fill_form: bool = True) -> dict:
        t0 = time.time()
        db = self.db
        calls_before = getattr(self.llm, "calls", 0)
        categories = categories or [c for c in db.categories.all() if c.get("active", True)]
        if not categories:
            raise ValueError("no active categories configured")

        cleaned = clean_email(subject, body)
        received = (received_at or datetime.now().isoformat())[:10]
        ref_date = _to_date(received)
        sender = f"{sender_name} <{sender_email}>".strip() if sender_email else (sender_name or "unknown")

        # Step 2-3: marking agents + similar agent
        hits = keyword_hits(cleaned["subject"], cleaned["body"], categories)
        examples = fine_tune.select_category_examples(
            cleaned["text"], categories, k=int(self.settings.get("few_shot_examples_per_category", 2)),
            db=db, use_feedback=self.use_feedback)
        prompt = build_marking_prompt(cleaned["text"], received, categories, examples, format_hints(hits))
        marking_rounds, cat_check = [], None
        for attempt in range(self.max_retries + 1):
            results = [self._run_marker(agent, prompt, categories, attempt) for agent in MARKING_AGENTS]
            marking_rounds.append(results)
            cat_check = self.similar.check_category(results[0], results[1])
            if cat_check["passed"]:
                break
        chosen = cat_check["chosen"]
        all_marks = [r for rnd in marking_rounds for r in rnd]
        review_reasons: list[str] = []

        if cat_check["passed"]:
            agreeing = marking_rounds[-1]
            confidence = sum(r["confidence"] for r in agreeing) / len(agreeing) / 100
        else:
            # still disagree after retry: majority vote over all answers, confidence halved
            votes: dict[str, list[dict]] = {}
            for r in all_marks:
                if r["category_id"]:
                    votes.setdefault(r["category_id"], []).append(r)
            if votes:
                best_id = max(votes, key=lambda k: (len(votes[k]), max(x["confidence"] for x in votes[k])))
                group = votes[best_id]
                chosen = max(group, key=lambda r: r["confidence"])
                share = len(group) / len(all_marks)
                confidence = share * (sum(r["confidence"] for r in group) / len(group) / 100) * 0.75
            else:
                confidence = 0.0
            review_reasons.append("marking agents disagree on the category")

        category = next((c for c in categories if c["id"] == chosen.get("category_id")), None)
        if not category:
            review_reasons.append("AI could not choose a category")
            confidence = 0.0

        result = {
            "category_id": category["id"] if category else None,
            "category": category["name"] if category else None,
            "confidence": round(confidence, 3),
            "reason": chosen.get("reason", ""),
            "language": cleaned["language"],
            "keyword_hints": hits[:3],
            "fields": {}, "field_issues": [], "missing_required": [], "field_disagreements": [],
            "form_id": None, "form_version": None,
            "agents": {"marking": marking_rounds, "category_check": {
                "passed": cat_check["passed"], "rounds": len(marking_rounds)}},
            "suggested_priority": None,
        }

        # Step 4-5: fill-form agents + similar agent
        if fill_form and category and category.get("form_id"):
            form = db.forms.get(category["form_id"])
            result["form_id"], result["form_version"] = form["id"], form.get("version", 1)
            example = (fine_tune.select_form_example(cleaned["text"], category["id"], form, db=db)
                       if self.use_feedback else None)
            fprompt = build_fill_prompt(cleaned["text"], received, sender, category, form, example)
            fill_rounds, form_check = [], None
            for attempt in range(self.max_retries + 1):
                fills = [self._run_filler(agent, fprompt, form, ref_date, attempt) for agent in FILL_AGENTS]
                fill_rounds.append([{k: v for k, v in f.items() if k != "raw"} for f in fills])
                form_check = self.similar.check_forms(fills[0], fills[1], form)
                if form_check["passed"]:
                    break
            final_fill = fills[0] if _quality(fills[0]) >= _quality(fills[1]) else fills[1]
            result.update({
                "fields": form_check["values"],
                "field_issues": final_fill["issues"],
                "missing_required": [f["name"] for f in form["fields"]
                                     if f.get("required") and form_check["values"].get(f["name"]) in (None, "", [])],
                "field_disagreements": [] if form_check["passed"] else form_check["disagreements"],
            })
            result["agents"]["filling"] = fill_rounds
            result["agents"]["form_check"] = {"passed": form_check["passed"], "rounds": len(fill_rounds),
                                              "similarity": form_check["similarity"],
                                              "per_field": form_check["per_field"]}
            if not form_check["passed"]:
                review_reasons.append(
                    f"fill-form agents only {form_check['similarity']:.0%} similar "
                    f"(fields: {', '.join(form_check['disagreements']) or '-'})")

        # Step 6: routing decision
        threshold = float(self.settings.get("confidence_threshold", 0.6))
        if result["confidence"] < threshold:
            review_reasons.append(f"confidence {result['confidence']:.2f} below threshold {threshold:.2f}")
        result["needs_review"] = bool(review_reasons)
        result["review_reasons"] = review_reasons
        if category:
            urgent = bool(URGENT_WORDS.search(cleaned["text"]))
            result["suggested_priority"] = "High" if urgent and category.get("default_priority") in ("Low", "Normal") \
                else category.get("default_priority", "Normal")
        result["cleaned_email"] = cleaned
        result["model"] = getattr(self.llm, "name", "unknown")
        result["llm_calls"] = getattr(self.llm, "calls", 0) - calls_before
        result["processing_seconds"] = round(time.time() - t0, 2)
        return result

    # agents
    def _run_marker(self, agent: dict, prompt: str, categories: list[dict], attempt: int) -> dict:
        temp = agent["temperature"] + 0.2 * attempt   # retry with a bit more variety
        text = self.llm.generate(agent["system"], prompt, temperature=temp)
        r = parse_marking(text, categories)
        r["agent"] = agent["name"]
        r["attempt"] = attempt
        return r

    def _run_filler(self, agent: dict, prompt: str, form: dict, ref_date: date, attempt: int) -> dict:
        temp = agent["temperature"] + 0.1 * attempt
        text = self.llm.generate(agent["system"], prompt, temperature=temp)
        r = parse_filled_form(text, form, reference_date=ref_date)
        r["agent"] = agent["name"]
        r["attempt"] = attempt
        r["raw_text"] = text
        return r


def _quality(fill: dict) -> int:
    filled = sum(v not in (None, "", []) for v in fill["values"].values())
    return filled - 2 * len(fill["issues"])


def _to_date(s: str) -> date:
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return date.today()


def analyze_email_record(email: dict, analyst: EmailAnalyst | None = None) -> dict:
    analyst = analyst or EmailAnalyst()
    return analyst.analyze(subject=email.get("subject", ""), body=email.get("body", ""),
                           sender_name=email.get("sender_name", ""), sender_email=email.get("sender_email", ""),
                           received_at=email.get("received_at"))
