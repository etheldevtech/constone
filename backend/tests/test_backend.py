"""
Black-box functional tests (no Ollama / Graph needed - a FakeLLM replaces the model).

    python -m unittest discover -s backend/tests -v
"""

import json
import re
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from backend.evaluation.baselines import KeywordBaseline, TfidfBaseline, training_texts
from backend.evaluation.metrics import classification_report, field_accuracy
from backend.seed import seed
from backend.services import fine_tune
from backend.services.analyst import EmailAnalyst, parse_marking
from backend.services.email_cleaner import clean_email
from backend.services.form_parser import parse_date, parse_filled_form, render_form_template
from backend.services.llm import FakeLLM, set_llm
from backend.services.similarity import SimilarityAgent, value_similarity
from backend.storage.db import Database, set_db


def fake_responder(category="Hardware Repair", confidence=90, values=None, alt_category=None):
    """Answer marking prompts with a category, fill-form prompts with given values."""
    values = values or {}
    state = {"marks": 0}

    def respond(system, prompt, temperature):
        if "CATEGORIES:" in prompt:
            state["marks"] += 1
            cat = alt_category if (alt_category and state["marks"] % 2 == 0) else category
            return f"CATEGORY: {cat}\nCONFIDENCE: {confidence}\nREASON: the sender wants {cat.lower()}"
        form_block = prompt[prompt.rindex("=== FORM"):]
        lines = []
        for line in form_block.splitlines():
            m = re.match(r"^([^:]+):\s*$", line)
            if line.startswith("==="):
                lines.append(line)
            elif m:
                lines.append(f"{m.group(1)}: {values.get(m.group(1), 'N/A')}")
            if line.startswith("=== END FORM"):
                break
        return "Here is the form:\n" + "\n".join(lines)

    return respond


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


# Form parser
class FormParserTest(BaseTest):
    def form(self, name):
        return self.db.forms.get(self.cats[name]["form_id"])

    def test_render_and_parse_roundtrip(self):
        form = self.form("Hardware Repair")
        tpl = render_form_template(form)
        self.assertIn("Asset tag: ", tpl)
        text = ("=== FORM: Hardware Repair Form ===\nDevice type: laptop computer\n**Asset tag**: LT-0457\n"
                "Location： Hong Kong office, 5F\nProblem description: Screen flickers\nand turns black\n=== END FORM ===")
        r = parse_filled_form(text, form)
        self.assertEqual(r["values"]["device_type"], "Laptop")
        self.assertEqual(r["values"]["asset_tag"], "LT-0457")
        self.assertEqual(r["values"]["location"], "Hong Kong office, 5F")
        self.assertIn("turns black", r["values"]["problem_description"])
        self.assertEqual(r["missing_required"], [])

    def test_na_and_missing_required(self):
        form = self.form("Hardware Repair")
        r = parse_filled_form("Device type: N/A\nAsset tag: not mentioned", form)
        self.assertIsNone(r["values"]["device_type"])
        self.assertIsNone(r["values"]["asset_tag"])
        self.assertIn("device_type", r["missing_required"])

    def test_multiselect_and_date(self):
        form = self.form("New Staff Onboarding")
        r = parse_filled_form("New staff name: Ms Sato\nStart date: 1 Dec\n"
                              "Items requested: PC, email account and accounting system access",
                              form, reference_date=date(2026, 11, 14))
        self.assertEqual(r["values"]["start_date"], "2026-12-01")
        self.assertEqual(r["values"]["items_requested"], ["PC", "Email account", "Accounting system access"])

    def test_dates(self):
        ref = date(2026, 11, 14)
        self.assertEqual(parse_date("2026年12月8日", ref).isoformat(), "2026-12-08")
        self.assertEqual(parse_date("15 January 2027", ref).isoformat(), "2027-01-15")
        self.assertEqual(parse_date("2 January", ref).isoformat(), "2027-01-02")
        self.assertEqual(parse_date("01/12/2026", ref).isoformat(), "2026-12-01")
        self.assertIsNone(parse_date("next week", ref))


# Cleaner / similarity / marking parser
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


# Analyst (2 markers + 2 fillers + similar agent)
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
        llm = FakeLLM(fake_responder(confidence=30))
        r = EmailAnalyst(llm=llm).analyze("Hi", "something")
        self.assertTrue(r["needs_review"])

    def test_similarity_agent_forms(self):
        form = self.db.forms.get(self.cats["Hardware Repair"]["form_id"])
        agent = SimilarityAgent(0.8)
        a = {"values": {"device_type": "Laptop", "asset_tag": "LT-1", "location": "5F"}, "issues": []}
        b = {"values": {"device_type": "Monitor", "asset_tag": "LT-9", "location": "3F"}, "issues": []}
        self.assertTrue(agent.check_forms(a, a, form)["passed"])
        self.assertFalse(agent.check_forms(a, b, form)["passed"])


# API (Category / Form / Email / Ticket)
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
        self.assertEqual(self.client.delete(f"/api/forms/{fid}").status_code, 400)       # in use
        self.assertEqual(self.client.post(f"/api/categories/{cid}/examples", json={"text": "I lost my card"}).status_code, 201)
        self.assertEqual(self.client.get(f"/api/categories/{cid}").json["form"]["id"], fid)
        self.assertEqual(self.client.delete(f"/api/categories/{cid}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/categories/{cid}").status_code, 404)
        r = self.client.put(f"/api/forms/{fid}", json={"description": "v2"})
        self.assertEqual(r.json["version"], 2)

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
        tid = t["id"]
        # processing again does not create a second ticket
        eid = r.json["email"]["id"]
        self.assertEqual(self.client.post(f"/api/emails/{eid}/process").json["ticket"]["id"], tid)
        # invalid transition
        self.assertEqual(self.client.patch(f"/api/tickets/{tid}/status", json={"status": "Closed", "by": "x"}).status_code, 200)
        self.assertEqual(self.client.patch(f"/api/tickets/{tid}/status", json={"status": "Resolved"}).status_code, 400)
        self.assertEqual(self.client.patch(f"/api/tickets/{tid}/status", json={"status": "In Progress"}).status_code, 200)
        # review: correct the category -> correction stored as example
        r = self.client.post(f"/api/tickets/{tid}/review", json={
            "action": "correct", "category_id": self.cats["Software Request"]["id"],
            "fields": {"software_name": "Display driver", "request_type": "Software error"}, "by": "staff1"})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(r.json["category_name"], "Software Request")
        cor = self.db.corrections.all()
        self.assertEqual(len(cor), 1)
        self.assertTrue(cor[0]["category_changed"])
        self.assertEqual(len(fine_tune.verified_examples(self.cats["Software Request"]["id"])), 1)
        # update + soft delete + restore
        self.assertEqual(self.client.put(f"/api/tickets/{tid}", json={"priority": "High"}).json["priority"], "High")
        self.assertEqual(self.client.put(f"/api/tickets/{tid}", json={"fields": {"nope": 1}}).status_code, 400)
        self.client.delete(f"/api/tickets/{tid}")
        self.assertEqual(self.client.get(f"/api/tickets/{tid}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/tickets/{tid}/restore").status_code, 200)
        self.assertEqual(self.client.get("/api/tickets?status=In Progress").json["total"], 1)

    def test_needs_review_flow(self):
        set_llm(FakeLLM(fake_responder(confidence=20)))
        r = self.client.post("/api/emails?process=true", json={"subject": "hmm", "body": "something odd"})
        t = r.json["ticket"]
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
        r1 = self.client.post("/api/emails/import", data=eml)
        r2 = self.client.post("/api/emails/import", data=eml)
        self.assertEqual(r1.status_code, 201)
        self.assertFalse(r2.json["created"])                     # duplicate detected

    def test_settings_validation(self):
        self.assertEqual(self.client.put("/api/settings", json={"confidence_threshold": 2}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"bogus": 1}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"confidence_threshold": 0.7}).json["confidence_threshold"], 0.7)


# Evaluation metrics / baselines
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
        data = json.loads((Path(__file__).parents[1] / "data/evaluation/dataset.json").read_text(encoding="utf-8"))["emails"]
        cats = self.db.categories.all()
        kb = KeywordBaseline(cats)
        tb = TfidfBaseline().fit(*training_texts(cats, [e for e in data if e["split"] == "config"]))
        test = [e for e in data if e["split"] == "test"]
        for e in test:
            self.assertIn(kb.predict(e["subject"], e["body"])["category"], [c["name"] for c in cats])
            tb.predict(e["subject"], e["body"])
        names = {c["name"] for c in cats}
        self.assertTrue(all(e["label_category"] in names for e in data))

    def test_threshold_curve(self):
        preds = [{"true": "A", "pred": "A", "confidence": 0.9}, {"true": "A", "pred": "B", "confidence": 0.4}]
        curve = fine_tune.coverage_accuracy_curve(preds, [0.0, 0.5])
        self.assertEqual(curve[0]["accuracy"], 0.5)
        self.assertEqual(curve[1]["accuracy"], 1.0)
        self.assertEqual(fine_tune.best_threshold(curve, 0.95)["threshold"], 0.5)


if __name__ == "__main__":
    unittest.main()
