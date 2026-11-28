"""
Tests for the whole backend. No Ollama or Microsoft account is needed:
FakeLLM stands in for the model and FakeGraph for the mailbox.

    python -m unittest -v
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from backend.ai import feedback
from backend.ai.analyst import EmailAnalyst, SimilarAgent, parse_marking
from backend.ai.email_text import clean_email
from backend.ai.form_text import form_template, parse_date, parse_filled_form, value_similarity
from backend.ai.llm import FakeLLM, LLMError, set_llm
from backend.db import Database, set_db
from backend.evaluation import (KeywordBaseline, TfidfBaseline, classification_report, field_accuracy,
                                load_dataset)
from backend.seed import seed
from backend.services import emails

PROJECT_DIR = Path(__file__).resolve().parents[1]


def fake_responder(category="Hardware Repair", confidence=90, values=None, alt_category=None):
    """Answer marking prompts with a category and fill-form prompts with the given values.
    With alt_category, every second marking answer is alt_category (the agents disagree)."""
    values = values or {}
    state = {"marks": 0}

    def respond(system, prompt, temperature):
        if "CATEGORIES:" in prompt:
            state["marks"] += 1
            cat = alt_category if (alt_category and state["marks"] % 2 == 0) else category
            return f"CATEGORY: {cat}\nCONFIDENCE: {confidence}\nREASON: the sender wants {cat.lower()}"
        lines = []
        for line in prompt[prompt.rindex("=== FORM"):].splitlines():
            m = re.match(r"^([^:]+):\s*$", line)
            if line.startswith("==="):
                lines.append(line)
            elif m:
                lines.append(f"{m.group(1)}: {values.get(m.group(1), 'N/A')}")
            if line.startswith("=== END FORM"):
                break
        return "Here is the form:\n" + "\n".join(lines)

    return respond


class FakeGraph:
    """Stands in for services.graph.GraphClient."""

    def __init__(self, records):
        self.records = records
        self.marked_read = []

    def list_messages(self, mailbox, since_iso=None, only_unread=False):
        return iter([dict(r) for r in self.records])

    def mark_read(self, mailbox, message_id):
        self.marked_read.append(message_id)


def graph_record(n, sender="staff@company.example", subject="Printer jam"):
    return {"source": "graph", "mailbox": "it@company.example", "graph_id": f"G{n}",
            "internet_message_id": f"<{n}@company.example>", "conversation_id": None,
            "subject": subject, "sender_name": "Staff", "sender_email": sender, "to": [], "cc": [],
            "received_at": f"2026-11-20T0{n}:00:00Z", "body": "The 2F printer has a paper jam.",
            "unique_body": "", "has_attachments": False, "attachments": []}


class BaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = Database(self.tmp)
        set_db(self.db)
        seed()
        self.cats = {c["name"]: c for c in self.db.categories.all()}

    def tearDown(self):
        set_llm(None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def form(self, category_name):
        return self.db.forms.get(self.cats[category_name]["form_id"])


# Plain-text form
class FormTextTest(BaseTest):
    def test_render_and_parse_roundtrip(self):
        form = self.form("Hardware Repair")
        self.assertIn("Asset tag: ", form_template(form))
        text = ("=== FORM: Hardware Repair Form ===\nDevice type: laptop computer\n**Asset tag**: LT-0457\n"
                "Location： Hong Kong office, 5F\nProblem description: Screen flickers\nand turns black\n=== END FORM ===")
        r = parse_filled_form(text, form)
        self.assertEqual(r["values"]["device_type"], "Laptop")
        self.assertEqual(r["values"]["asset_tag"], "LT-0457")
        self.assertEqual(r["values"]["location"], "Hong Kong office, 5F")
        self.assertIn("turns black", r["values"]["problem_description"])
        self.assertEqual(r["missing_required"], [])

    def test_na_and_missing_required(self):
        r = parse_filled_form("Device type: N/A\nAsset tag: not mentioned", self.form("Hardware Repair"))
        self.assertIsNone(r["values"]["device_type"])
        self.assertIsNone(r["values"]["asset_tag"])
        self.assertIn("device_type", r["missing_required"])

    def test_multiselect_and_date(self):
        r = parse_filled_form("New staff name: Ms Sato\nStart date: 1 Dec\n"
                              "Items requested: PC, email account and accounting system access",
                              self.form("New Staff Onboarding"), reference_date=date(2026, 11, 14))
        self.assertEqual(r["values"]["start_date"], "2026-12-01")
        self.assertEqual(r["values"]["items_requested"], ["PC", "Email account", "Accounting system access"])

    def test_dates(self):
        ref = date(2026, 11, 14)
        self.assertEqual(parse_date("2026年12月8日", ref).isoformat(), "2026-12-08")
        self.assertEqual(parse_date("15 January 2027", ref).isoformat(), "2027-01-15")
        self.assertEqual(parse_date("2 January", ref).isoformat(), "2027-01-02")
        self.assertEqual(parse_date("01/12/2026", ref).isoformat(), "2026-12-01")
        self.assertIsNone(parse_date("next week", ref))


# Email cleaning, similarity, reading the marking answer
class TextTest(BaseTest):
    def test_clean_removes_quote_and_signature(self):
        body = ("Thanks Ken, one more question about recycling.\n\nRegards,\nNora\n\n"
                "On Mon, 9 Nov 2026 at 10:00, Ken <k@x.com> wrote:\n> old text")
        c = clean_email("RE: Laptop refresh", body)
        self.assertEqual(c["subject"], "Laptop refresh")
        self.assertNotIn("old text", c["body"])
        self.assertNotIn("Regards", c["body"])
        self.assertIn("recycling", c["body"])

    def test_language(self):
        self.assertEqual(clean_email("帳戶被鎖", "我的電郵帳戶被鎖住了")["language"], "zh")
        self.assertEqual(clean_email("Hi", "My laptop is broken")["language"], "en")

    def test_similarity(self):
        self.assertEqual(value_similarity("LT-0457", "lt 0457"), 1.0)
        self.assertGreaterEqual(value_similarity("5F", "Hong Kong office, 5F"), 0.8)
        self.assertEqual(value_similarity(None, "x"), 0.0)
        self.assertEqual(value_similarity(["PC", "VPN"], ["VPN", "PC"]), 1.0)

    def test_parse_marking(self):
        cats = self.db.categories.all()
        r = parse_marking("**CATEGORY:** 2. Hardware Repair\nCONFIDENCE: 85%\nREASON: broken screen", cats)
        self.assertEqual(r["category"], "Hardware Repair")
        self.assertEqual(r["confidence"], 85)
        r = parse_marking("CATEGORY: printer issue\nCONFIDENCE: 0.7\nREASON: jam", cats)
        self.assertEqual(r["category"], "Printer Issue")
        self.assertEqual(r["confidence"], 70)
        self.assertIsNone(parse_marking("I am not sure", cats)["category"])


# Analyst: 2 marking agents + 2 fill-form agents + similar agent
class AnalystTest(BaseTest):
    def test_agree_pass(self):
        llm = FakeLLM(fake_responder(values={"Device type": "Laptop", "Asset tag": "LT-0457",
                                             "Location": "5F", "Problem description": "flicker"}))
        r = EmailAnalyst(llm=llm).analyze("Screen", "My laptop LT-0457 screen flickers, 5F")
        self.assertEqual(r["category"], "Hardware Repair")
        self.assertFalse(r["needs_review"])
        self.assertEqual(r["fields"]["asset_tag"], "LT-0457")
        self.assertEqual(llm.calls, 4)                       # 2 markers + 2 fillers, no retry

    def test_disagree_retry_once_then_review(self):
        llm = FakeLLM(fake_responder(alt_category="Software Request"))
        r = EmailAnalyst(llm=llm).analyze("Laptop", "need AutoCAD")
        self.assertEqual(r["agents"]["category_check"]["rounds"], 2)   # retried once only
        self.assertTrue(r["needs_review"])
        self.assertIn("marking agents disagree on the category", r["review_reasons"])

    def test_low_confidence_needs_review(self):
        r = EmailAnalyst(llm=FakeLLM(fake_responder(confidence=30))).analyze("Hi", "something")
        self.assertTrue(r["needs_review"])

    def test_similar_agent_forms(self):
        form = self.form("Hardware Repair")
        agent = SimilarAgent(0.8)
        a = {"values": {"device_type": "Laptop", "asset_tag": "LT-1", "location": "5F"}, "issues": []}
        b = {"values": {"device_type": "Monitor", "asset_tag": "LT-9", "location": "3F"}, "issues": []}
        self.assertTrue(agent.check_forms(a, a, form)["passed"])
        self.assertFalse(agent.check_forms(a, b, form)["passed"])


# REST API
class ApiTest(BaseTest):
    def setUp(self):
        super().setUp()
        from backend.app import create_app
        self.client = create_app().test_client()

    def test_category_and_form_crud(self):
        form = {"name": "Access Card Form", "fields": [
            {"name": "card_no", "label": "Card number", "required": True},
            {"name": "floor", "label": "Floor", "type": "select", "options": ["1F", "2F"]}]}
        r = self.client.post("/api/forms", json=form)
        self.assertEqual(r.status_code, 201, r.json)
        fid = r.json["id"]
        bad = self.client.post("/api/forms", json={"name": "X", "fields": [{"name": "Bad Name", "label": "a"}]})
        self.assertEqual(bad.status_code, 422)
        r = self.client.post("/api/categories", json={"name": "Access Card", "description": "Lost or broken access card",
                                                      "form_id": fid, "content_keywords": ["access card"]})
        self.assertEqual(r.status_code, 201, r.json)
        cid = r.json["id"]
        self.assertEqual(self.client.post("/api/categories", json={"name": "access card", "description": "dup"}).status_code, 400)
        self.assertEqual(self.client.put(f"/api/categories/{cid}", json={"assigned_team": "Facilities"}).json["assigned_team"], "Facilities")
        self.assertEqual(self.client.delete(f"/api/forms/{fid}").status_code, 400)       # still in use
        self.assertEqual(self.client.post(f"/api/categories/{cid}/examples", json={"text": "I lost my card"}).status_code, 201)
        self.assertEqual(self.client.get(f"/api/categories/{cid}").json["form"]["id"], fid)
        self.assertEqual(self.client.delete(f"/api/categories/{cid}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/categories/{cid}").status_code, 404)
        self.assertEqual(self.client.put(f"/api/forms/{fid}", json={"description": "v2"}).json["version"], 2)

    def test_form_cat_id_connects_category(self):
        cid = self.client.post("/api/categories", json={"name": "Parking", "description": "Car park passes"}).json["id"]
        form = {"name": "Parking Form", "fields": [{"name": "plate", "label": "Car plate"}], "cat_id": cid}
        r = self.client.post("/api/forms", json=form)
        self.assertEqual(r.status_code, 201, r.json)
        fid = r.json["id"]
        self.assertNotIn("cat_id", r.json)                                              # not stored on the form
        self.assertNotIn("cat_id", self.client.get(f"/api/forms/{fid}").json)
        self.assertEqual(self.client.get(f"/api/categories/{cid}").json["form_id"], fid)
        # update: move the category to another form
        fid2 = self.client.post("/api/forms", json={"name": "Parking Form v2"}).json["id"]
        r = self.client.put(f"/api/forms/{fid2}", json={"cat_id": cid})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(self.client.get(f"/api/categories/{cid}").json["form_id"], fid2)
        # unknown cat_id: 400 and nothing is saved
        bad = self.client.post("/api/forms", json={"name": "Orphan Form", "cat_id": "CAT-999"})
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(any(f["name"] == "Orphan Form" for f in self.client.get("/api/forms").json))

    def test_email_to_ticket_review_and_status(self):
        set_llm(FakeLLM(fake_responder(values={"Device type": "Laptop", "Asset tag": "LT-0457",
                                               "Location": "HK office 5F", "Problem description": "flicker"})))
        r = self.client.post("/api/emails?process=true", json={
            "subject": "Screen problem", "body": "My laptop LT-0457 flickers. HK office 5F.",
            "sender_email": "a@x.com", "sender_name": "A"})
        self.assertEqual(r.status_code, 201, r.json)
        t = r.json["ticket"]
        self.assertEqual(t["status"], "New")
        self.assertEqual(t["category_name"], "Hardware Repair")
        tid, eid = t["id"], r.json["email"]["id"]
        # processing again does not create a second ticket
        self.assertEqual(self.client.post(f"/api/emails/{eid}/process").json["ticket"]["id"], tid)
        # allowed and not-allowed status changes
        self.assertEqual(self.client.patch(f"/api/tickets/{tid}/status", json={"status": "Closed", "by": "x"}).status_code, 200)
        self.assertEqual(self.client.patch(f"/api/tickets/{tid}/status", json={"status": "Resolved"}).status_code, 400)
        self.assertEqual(self.client.patch(f"/api/tickets/{tid}/status", json={"status": "In Progress"}).status_code, 200)
        # review: correct the category -> the correction becomes an example
        r = self.client.post(f"/api/tickets/{tid}/review", json={
            "action": "correct", "category_id": self.cats["Software Request"]["id"],
            "fields": {"software_name": "Display driver", "request_type": "Software error"}, "by": "staff1"})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(r.json["category_name"], "Software Request")
        corrections = self.db.corrections.all()
        self.assertEqual(len(corrections), 1)
        self.assertTrue(corrections[0]["category_changed"])
        self.assertEqual(len(feedback.verified_examples(self.cats["Software Request"]["id"])), 1)
        # edit, soft delete, restore
        self.assertEqual(self.client.put(f"/api/tickets/{tid}", json={"priority": "High"}).json["priority"], "High")
        self.assertEqual(self.client.put(f"/api/tickets/{tid}", json={"fields": {"nope": 1}}).status_code, 400)
        self.client.delete(f"/api/tickets/{tid}")
        self.assertEqual(self.client.get(f"/api/tickets/{tid}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/tickets/{tid}/restore").status_code, 200)
        self.assertEqual(self.client.get("/api/tickets?status=In Progress").json["total"], 1)

    def test_needs_review_flow(self):
        set_llm(FakeLLM(fake_responder(confidence=20)))
        t = self.client.post("/api/emails?process=true", json={"subject": "hmm", "body": "something odd"}).json["ticket"]
        self.assertEqual(t["status"], "Needs Review")
        self.assertEqual(self.client.get("/api/tickets?needs_review=true").json["total"], 1)
        r = self.client.post(f"/api/tickets/{t['id']}/review", json={"action": "approve", "by": "s"})
        self.assertEqual(r.json["status"], "New")
        self.assertEqual(self.db.corrections.all()[0]["action"], "approve")

    def test_manual_ticket_and_eml_import(self):
        r = self.client.post("/api/tickets", json={"category_id": self.cats["Printer Issue"]["id"],
                                                   "subject": "jam", "fields": {"location": "2F", "problem_type": "paper jam"}})
        self.assertEqual(r.status_code, 201, r.json)
        self.assertEqual(r.json["fields"]["problem_type"], "Paper jam")
        eml = (b"From: Ken <ken@x.com>\r\nTo: it@x.com\r\nSubject: Test\r\nMessage-ID: <1@x>\r\n"
               b"Date: Mon, 9 Nov 2026 10:00:00 +0800\r\n\r\nHello world")
        self.assertEqual(self.client.post("/api/emails/import", data=eml).status_code, 201)
        self.assertFalse(self.client.post("/api/emails/import", data=eml).json["created"])   # duplicate

    def test_sample_eml_file_imports(self):
        r = self.client.post("/api/emails/import", data=(PROJECT_DIR / "samples" / "course_update.eml").read_bytes())
        self.assertEqual(r.status_code, 201, r.json)
        self.assertTrue(r.json["email"]["subject"])

    def test_settings_validation(self):
        self.assertEqual(self.client.put("/api/settings", json={"confidence_threshold": 2}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"bogus": 1}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"confidence_threshold": 0.7}).json["confidence_threshold"], 0.7)

    def test_errors_are_json(self):
        r = self.client.get("/api/nope")
        self.assertEqual((r.status_code, r.json["error"]), (404, "not_found"))
        r = self.client.get("/api/tickets/TCK-0000-99999")
        self.assertEqual((r.status_code, r.json["error"]), (404, "not_found"))
        r = self.client.post("/api/tickets/x/review", json={"action": "maybe"})
        self.assertEqual((r.status_code, r.json["error"]), (422, "invalid_input"))
        set_llm(FakeLLM(lambda *a: (_ for _ in ()).throw(LLMError("Ollama is down"))))
        r = self.client.post("/api/analyze", json={"body": "hello"})
        self.assertEqual((r.status_code, r.json["error"]), (503, "llm_unavailable"))


# Fetching mail and the scheduler
class EmailIntakeTest(BaseTest):
    def test_fetch_filters_duplicates_and_marks_read(self):
        self.db.settings.update({"mailboxes": ["it@company.example"], "sender_filter": ["@company.example"]})
        graph = FakeGraph([graph_record(1), graph_record(2, sender="spam@other.example"), graph_record(3)])
        r = emails.fetch_from_graph(since_iso="2026-11-20T00:00:00Z", client=graph)
        self.assertEqual((len(r["stored"]), r["filtered"], r["duplicates"]), (2, 1, 0))
        self.assertEqual(graph.marked_read, ["G1", "G3"])          # filtered mail is left alone
        # the next fetch starts from the newest mail seen
        self.assertEqual(self.db.settings.get()["last_fetch_at"]["it@company.example"], "2026-11-20T03:00:00Z")
        r = emails.fetch_from_graph(client=graph)                   # same mail again
        self.assertEqual((len(r["stored"]), r["duplicates"]), (0, 2))
        self.assertEqual(len(self.db.emails.all()), 2)

    def test_dry_run_changes_nothing(self):
        self.db.settings.update({"mailboxes": ["it@company.example"]})
        graph = FakeGraph([graph_record(1)])
        r = emails.fetch_from_graph(dry_run=True, client=graph)
        self.assertEqual(len(r["stored"]), 1)
        self.assertEqual((self.db.emails.all(), graph.marked_read), ([], []))
        self.assertEqual(self.db.settings.get()["last_fetch_at"], {})

    def test_failed_ai_is_retried_then_failed(self):
        set_llm(FakeLLM(lambda *a: (_ for _ in ()).throw(LLMError("Ollama is down"))))
        email, _ = emails.create_email({"subject": "x", "body": "printer jam"})
        for attempt in (1, 2, 3):
            with self.assertRaises(LLMError), self.assertLogs("emails", level="ERROR"):
                emails.process_email(email["id"])
            stored = self.db.emails.get(email["id"])
            self.assertEqual(stored["attempts"], attempt)
            self.assertEqual(stored["status"], "failed" if attempt == 3 else "pending")

    def test_run_cycle_processes_pending_mail(self):
        set_llm(FakeLLM(fake_responder(category="Printer Issue")))
        emails.create_email({"subject": "Printer", "body": "The 2F printer has a paper jam."})
        r = emails.run_cycle()                                      # no mailbox configured: process only
        self.assertEqual((r["fetch"], r["process"]), (None, {"processed": 1, "failed": 0}))
        self.assertEqual(self.db.tickets.all()[0]["category_name"], "Printer Issue")


# Evaluation and fine tune
class EvaluationTest(BaseTest):
    def test_metrics(self):
        rep = classification_report(["A", "A", "B", "B"], ["A", "B", "B", None], ["A", "B"])
        self.assertEqual(rep["accuracy"], 0.5)
        self.assertEqual(rep["per_class"]["A"]["precision"], 1.0)
        self.assertEqual(rep["per_class"]["B"]["recall"], 0.5)
        self.assertIn("(none)", rep["confusion_matrix"]["labels"])
        fa = field_accuracy([{"id": "1", "true": "A", "pred": "A", "label_fields": {"x": "LT-1", "y": "5F"},
                              "pred_fields": {"x": "lt-1", "y": "3F"}}])
        self.assertEqual(fa["accuracy"], 0.5)

    def test_baselines_run_on_dataset(self):
        data = load_dataset()
        cats = self.db.categories.all()
        keyword = KeywordBaseline(cats)
        tfidf = TfidfBaseline(cats, [e for e in data if e["split"] == "config"])
        for e in (e for e in data if e["split"] == "test"):
            self.assertIn(keyword.predict(e["subject"], e["body"])["category"], [c["name"] for c in cats])
            tfidf.predict(e["subject"], e["body"])
        self.assertTrue(all(e["label_category"] in {c["name"] for c in cats} for e in data))

    def test_threshold_curve(self):
        preds = [{"true": "A", "pred": "A", "confidence": 0.9}, {"true": "A", "pred": "B", "confidence": 0.4}]
        curve = feedback.coverage_curve(preds, [0.0, 0.5])
        self.assertEqual(curve[0]["accuracy"], 0.5)
        self.assertEqual(curve[1]["accuracy"], 1.0)
        self.assertEqual(feedback.best_threshold(curve, 0.95)["threshold"], 0.5)


# Command line
class CommandLineTest(unittest.TestCase):
    def test_seed_command_uses_data_dir(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            env = {**os.environ, "DATA_DIR": str(tmp)}
            out = subprocess.run([sys.executable, "-m", "backend", "seed"], cwd=PROJECT_DIR, env=env,
                                 capture_output=True, text=True, timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("'seeded': True", out.stdout)
            self.assertEqual(len(Database(tmp).categories.all()), 7)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
