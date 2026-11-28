# How the AI works

The AI is one local model (`qwen2.5:7b` through Ollama), used as five agents. Each agent has its own
instructions and temperature. The code is in `backend/ai/`.

Contents:

1. [The pipeline](#1-the-pipeline)
2. [Why a plain-text form, not JSON](#2-why-a-plain-text-form-not-json)
3. [The similar agent and the confidence](#3-the-similar-agent-and-the-confidence)
4. [Fine tune: learning from staff reviews](#4-fine-tune-learning-from-staff-reviews)
5. [Evaluation](#5-evaluation)

---

## 1. The pipeline

```
Email
  │ 1. Clean: remove signature, disclaimer and quoted replies; detect English / Chinese
  ▼
Marking agent A (intent)  ┐  both read ALL categories: description + examples + keyword hints
Marking agent B (action)  ┘  and answer as text:  CATEGORY / CONFIDENCE / REASON
  │ 2. Similar agent: same category? → pass, keep the best reason
  │                   different?     → retry once only, then majority vote + "Needs Review"
  ▼
Fill-form agent A (exact)    ┐  fill in the PLAIN-TEXT form of the chosen category
Fill-form agent B (careful)  ┘  → Python reads the form back and checks every value
  │ 3. Similar agent: forms at least 80 % alike? → pass   otherwise → retry once only
  ▼
4. Confidence < threshold (default 0.60), or agents still disagree → ticket status "Needs Review"
   otherwise → ticket status "New"
```

| Agent | Temperature | Instructions in short |
|---|---|---|
| `marker_intent` | 0.1 | Decide from what the sender really wants, not from single words. Keyword hints may mislead. |
| `marker_action` | 0.3 | Ask what work the support team must do, and pick the category that matches that work. |
| `filler_exact` | 0.0 | Copy facts exactly as written. Never invent. Write N/A when something is missing. |
| `filler_careful` | 0.2 | Read twice, use only stated facts, use the requested format for dates and options. |
| similar agent | – | Plain Python, no model call, so its decisions are repeatable. |

A retry raises each agent's temperature a little (+0.2 for marking, +0.1 for filling), so the
second try can come out differently.

**Keywords are only a hint.** The marking prompt lists keyword matches as "supporting signal only,
may be misleading". For example, "I cannot log in to my laptop" mentions a laptop, but it is an
account problem, not a hardware repair.

**Priority.** A ticket gets its category's default priority. That is raised to High when the email
says urgent, ASAP, 緊急 and so on, and the default is Low or Normal.

| Step | Code |
|---|---|
| Clean, language, keyword hints | `ai/email_text.py`: `clean_email`, `keyword_hits` |
| Agents, prompts, similar agent | `ai/analyst.py`: `EmailAnalyst`, `SimilarAgent` |
| Plain-text form | `ai/form_text.py`: `form_template`, `parse_filled_form` |
| Examples in the prompts | `ai/feedback.py`: `examples_for_categories`, `example_filled_form` |
| Model connection | `ai/llm.py` |

## 2. Why a plain-text form, not JSON

A small local model often writes broken JSON. Instead, the AI fills in a form like this:

```
=== FORM: Hardware Repair Form ===
Device type: Laptop
Asset tag: LT-0457
Location: Hong Kong office, 5F
Problem description: The screen flickers and turns black
=== END FORM ===
```

Then normal Python (`parse_filled_form`) reads it back. It accepts small mistakes: different
upper/lower case, `**bold**` labels, a full-width colon `：`, the field name instead of the label,
small typos, and answers that run over several lines. Each value is then checked against its field
type:

| Type | What happens |
|---|---|
| `select` / `multiselect` | matched to the options ("laptop computer" → `Laptop`) |
| `date` / `datetime` | `2026-12-01`, `2026年12月1日`, `01/12/2026` (day first), `1 Dec`. Without a year, the next such date after the email is used. |
| `number`, `email`, `phone`, `boolean` | the value is extracted, or reported as a problem |
| "N/A", "not mentioned", "無"… | stored as empty |

Problems end up in `ticket.field_issues`. Required fields that stay empty end up in
`ticket.missing_required`.

## 3. The similar agent and the confidence

**Category.** If both marking agents pick the same category, the check passes. The confidence is
the average of the two, and the reason with the higher confidence (or more detail) is kept.

If they disagree, both agents run once more. If they still disagree, the four answers vote:

```
confidence = (share of votes for the winner) × (average confidence of the winner's votes) × 0.75
```

and the ticket goes to "Needs Review" with the reason "marking agents disagree on the category".

**Form.** For every field where at least one agent wrote a value, the two values are compared
(1.0 = same meaning, so `LT-0457` and `lt 0457` match). The form similarity is the average over
those fields. Below 80 % the agents retry once. The final form comes from the better of the two
answers (more fields filled, fewer problems), with its empty fields filled from the other one.

**Needs Review.** A ticket gets "Needs Review" when any of these is true:

- the marking agents still disagree after the retry
- the AI could not name a valid category
- the two filled forms are still less than 80 % alike after the retry
- the confidence is below `confidence_threshold` (default 0.60)

`ticket.ai.review_reasons` lists which ones applied. The thresholds can be changed with
`PUT /api/settings`.

## 4. Fine tune: learning from staff reviews

The model's weights are never retrained. The system improves from staff reviews instead. This
works with any Ollama model.

| Mechanism | How it works | How to use it |
|---|---|---|
| Few-shot examples | Every review (`POST /api/tickets/<id>/review`) becomes a verified example. For each new email, the 2 most similar examples per category go into the marking prompt, and the most similar filled form goes into the fill-form prompt. | Automatic. `GET /api/finetune/examples` lists them. |
| Keyword suggestions | Words common in one category's reviewed emails but rare elsewhere (log-odds ratio). | `GET /api/categories/CAT-002/suggest-keywords` |
| Threshold tuning | From an evaluation report: the lowest threshold whose automated tickets still reach the target accuracy, so the most email is automated. | `POST /api/finetune/threshold` with `{"target_accuracy": 0.95, "apply": true}` |
| Export | The reviews as chat JSONL, for a real LoRA fine-tune later (e.g. Unsloth → GGUF → Ollama). | `POST /api/finetune/export` → `backend/data/finetune/training.jsonl` |

`GET /api/finetune/stats` shows how many reviews there are, how many were approved without change,
and which fields are corrected most.

## 5. Evaluation

The labelled dataset is `backend/data/evaluation/dataset.json`. It has 14 **config** emails (to
configure / train the baselines) and 42 **test** emails, 6 per category, held out for testing. The
test emails include hard cases with misleading keywords, Chinese emails, and a reply thread.

| Method | What it is |
|---|---|
| `keyword` | Baseline A: keyword rules only |
| `tfidf` | Baseline B: TF-IDF + nearest-centroid classifier (traditional machine learning) |
| `ai` | The proposed AI (sections 1–3) |
| `ai_finetuned` | The same AI + the config emails as verified examples (simulated staff reviews) |

Run it (about 7 minutes with both AI methods):

```powershell
python -m backend evaluate --methods keyword,tfidf,ai,ai_finetuned
python -m backend evaluate --methods keyword,tfidf      # seconds, no Ollama needed
python -m backend evaluate --methods ai --limit 5       # only the first 5 test emails
python -m backend evaluate --methods ai --tags hard     # only the hard cases
python -m backend evaluate --methods ai --ids T01,T13
```

Or through the API: `POST /api/evaluation/run`, then follow it with `GET /api/jobs/<id>`.

Each run writes `backend/data/evaluation/reports/eval_<date>_<time>.md` (readable) and `.json`
(every detail). They contain accuracy, precision, recall, macro-F1, the confusion matrix, field
accuracy, the coverage-vs-threshold table, and every wrong answer with the AI's reason.

**Latest results** (42 test emails, `qwen2.5:7b`, report `eval_20261115_145633`):

| Method | Accuracy | Macro F1 | Hard cases | Chinese | Field accuracy | Seconds per email |
|---|---|---|---|---|---|---|
| keyword | 0.643 | 0.659 | 0.214 | 0.750 | – | 0.0 |
| tfidf | 0.643 | 0.644 | 0.357 | 0.625 | – | 0.0 |
| ai | 0.929 | 0.927 | 0.857 | 1.000 | 0.948 | 4.7 |
| ai_finetuned | **0.952** | **0.949** | 0.857 | 1.000 | **0.965** | 4.9 |

The targets were accuracy ≥ 0.85, macro F1 ≥ 0.85 and field accuracy ≥ 0.80. Both AI methods
meet all three. The biggest gap is on the hard cases (0.857 against 0.214 for keywords). There,
keywords point to the wrong category and only the meaning of the whole email gives the right answer.
