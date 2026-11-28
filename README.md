# AI-Driven Email to Ticket Automation – Backend

COMP8960SEF Capstone Project · WONG WAN NGA ETHEL (s12917024)

This backend reads emails from Microsoft 365 through the Graph API. A local AI (Ollama) works out
what the sender wants, picks the right **category**, and fills in that category's **form**.
The result is saved as a **ticket** that support staff review.

- Storage: JSON files in `backend/data/` (no database server needed)
- AI: local LLM through Ollama (`qwen2.5:7b`)
- API: Flask REST API (the ReactJS frontend will be added later)

---

## Contents

1. [Requirements](#1-requirements)
2. [Install](#2-install-step-by-step)
3. [Run](#3-run-step-by-step)
4. [Try it](#4-try-it-step-by-step)
5. [Connect a Microsoft 365 mailbox](#5-connect-a-microsoft-365-mailbox)
6. [Evaluate the AI](#6-evaluate-the-ai)
7. [Fine tune the AI](#7-fine-tune-the-ai)
8. [How the AI works](#8-how-the-ai-works)
9. [API reference](#9-api-reference)
10. [Project structure](#10-project-structure)
11. [Troubleshooting](#11-troubleshooting)

---

## 1. Requirements

| Software | Version | Needed for |
|---|---|---|
| Windows 10/11 (macOS/Linux also work) | – | – |
| Python | 3.11 or newer (tested on 3.13) | backend |
| Ollama | latest | local AI model |
| About 5 GB free disk, 8 GB+ RAM | – | the `qwen2.5:7b` model |
| Azure AD app with Graph `Mail.Read` + `Mail.ReadWrite` | – | *only* for reading a real mailbox |

All commands below are typed in **PowerShell**, starting in the project folder:

```powershell
cd C:\Users\ethel\OneDrive\Desktop\fyp_12917024
```

---

## 2. Install (step by step)

### Step 2.1 – Check Python

```powershell
python --version
```

It should print `Python 3.11` or newer. If it doesn't, install Python from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"** during setup.

### Step 2.2 – (Optional) Create a virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks the script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once and try again.

### Step 2.3 – Install the Python packages

```powershell
python -m pip install -r requirements.txt
```

This installs Flask, Flask-CORS, MSAL, requests, ollama and pydantic.

### Step 2.4 – Install Ollama and download the model

1. Download and install Ollama from https://ollama.com/download
2. Download the model (about 4.7 GB, one time only):

   ```powershell
   ollama pull qwen2.5:7b
   ```

3. Check that it is there:

   ```powershell
   ollama list
   ```

   You should see `qwen2.5:7b`. Ollama runs in the background (tray icon) on `http://localhost:11434`.

### Step 2.5 – Create the settings file `.env`

```powershell
Copy-Item backend\.env.example backend\.env
notepad backend\.env
```

Fill in the Azure AD app values. You can skip them if you do not need a real mailbox yet:

```ini
GRAPH_TENANT_ID=<your tenant id>
GRAPH_CLIENT_ID=<your client id>
GRAPH_CLIENT_SECRET=<your client secret>

OLLAMA_HOST=http://localhost:11434
OLLAMA_MODEL=qwen2.5:7b

API_HOST=127.0.0.1
API_PORT=5000
```

> `.env` holds secrets. Never commit it or share it. It is listed in `.gitignore`.

### Step 2.6 – Run the tests (checks the installation)

```powershell
python -m unittest discover -s backend/tests -t .
```

Expected result: `Ran 20 tests ... OK`. The tests use a fake AI, so they don't need Ollama or the internet.

---

## 3. Run (step by step)

### Step 3.1 – Start the API server

```powershell
python -m backend.app
```

On the first start, the default **7 categories and 7 forms** are created automatically in `backend/data/`.
Leave this window open; the server runs at **http://127.0.0.1:5000**.

### Step 3.2 – Check that everything is connected

Open a **second** PowerShell window (same folder) and run:

```powershell
Invoke-RestMethod http://127.0.0.1:5000/api/health | ConvertTo-Json -Depth 5
```

Check that you get:
- `ollama.ok = true` and `model_available = true`
- `graph_configured = true` (only if you filled in Step 2.5)
- `counts.categories = 7`

You can also open http://127.0.0.1:5000/ in a browser to see every route.

### Step 3.3 – Stop the server

Press `Ctrl + C` in the server window.

---

## 4. Try it (step by step)

Keep the server running (Step 3.1). Run these commands in the second PowerShell window.

```powershell
$api = "http://127.0.0.1:5000/api"
```

### Step 4.1 – See the categories and forms

```powershell
(Invoke-RestMethod "$api/categories") | Select-Object id, name, form_id
(Invoke-RestMethod "$api/forms/FRM-002/template").template
```

The second command shows the plain-text form that the AI fills in.

> Tip: in Windows PowerShell 5.1, put `( … )` around `Invoke-RestMethod` when the API returns a list; otherwise `Select-Object` shows an empty table.

### Step 4.2 – Ask the AI about an email (nothing is saved)

```powershell
$email = @{
  subject = "Laptop"
  body    = "Since the password change last Friday I cannot log in to my laptop. The screen and keyboard are fine, no repair needed."
  sender_name  = "Chan Tai Man"
  sender_email = "taiman.chan@company.example"
} | ConvertTo-Json

$r = Invoke-RestMethod -Method Post "$api/analyze" -ContentType "application/json" -Body $email
$r | Select-Object category, confidence, reason, needs_review
$r.fields
```

Expected: **Account / Password Issue**, not Hardware Repair, even though the email says "laptop", "screen" and "keyboard". It takes about 5 seconds.

### Step 4.3 – Turn an email into a ticket

```powershell
$email = @{
  subject = "New joiner"
  body    = "Ms Sato starts on 1 Dec in Finance. She will need a PC, an email account and access to the accounting system."
  sender_email = "karen.leung@company.example"
} | ConvertTo-Json

$r = Invoke-RestMethod -Method Post "$api/emails?process=true" -ContentType "application/json" -Body $email
$r.ticket | Select-Object id, status, category_name, priority, assigned_team
$r.ticket.fields
```

### Step 4.4 – Import a real `.eml` file

```powershell
$r = Invoke-RestMethod -Method Post "$api/emails/import?process=true" `
       -InFile ".\Software Engineering_ Important Course Update and Test Arrangement.eml" `
       -ContentType "message/rfc822"
$r.ticket | Select-Object id, status, category_name
```

If you import the same file again, no second email or ticket is created (duplicate check).

### Step 4.5 – List tickets

```powershell
(Invoke-RestMethod "$api/tickets").items | Select-Object id, status, category_name, subject
Invoke-RestMethod "$api/tickets?needs_review=true"          # tickets the AI was unsure about
Invoke-RestMethod "$api/tickets/summary"
```

### Step 4.6 – Review a ticket (human in the loop)

Approve the AI result:

```powershell
$id = "TCK-2026-00001"      # use an id from Step 4.5
Invoke-RestMethod -Method Post "$api/tickets/$id/review" -ContentType "application/json" `
  -Body (@{ action = "approve"; by = "ethel" } | ConvertTo-Json)
```

Or correct it (change the category and/or fields):

```powershell
Invoke-RestMethod -Method Post "$api/tickets/$id/review" -ContentType "application/json" `
  -Body (@{ action = "correct"; category_id = "CAT-004"; fields = @{ software_name = "AutoCAD" }; by = "ethel" } | ConvertTo-Json)
```

Every review is saved in `backend/data/corrections.json`, and the AI uses it as an example next time (see section 7).

### Step 4.7 – Update the status

```powershell
Invoke-RestMethod -Method Patch "$api/tickets/$id/status" -ContentType "application/json" `
  -Body (@{ status = "In Progress"; by = "ethel"; note = "working on it" } | ConvertTo-Json)
```

Allowed statuses and moves: `Invoke-RestMethod "$api/tickets/statuses"`.
An invalid move (e.g. `New` → `Resolved`) returns HTTP 400.

### Step 4.8 – Edit / delete / restore

```powershell
Invoke-RestMethod -Method Put "$api/tickets/$id" -ContentType "application/json" -Body (@{ priority = "High" } | ConvertTo-Json)
Invoke-RestMethod -Method Delete "$api/tickets/$id"            # soft delete
Invoke-RestMethod -Method Post "$api/tickets/$id/restore"
```

### Step 4.9 – Add your own category and form

```powershell
$form = @{
  name = "Access Card Form"
  fields = @(
    @{ name = "card_number"; label = "Card number"; type = "text"; required = $true },
    @{ name = "floor"; label = "Floor"; type = "select"; options = @("1F","2F","3F") }
  )
} | ConvertTo-Json -Depth 5
$f = Invoke-RestMethod -Method Post "$api/forms" -ContentType "application/json" -Body $form

$cat = @{
  name = "Access Card"
  description = "Lost, broken or not working staff access cards"
  form_id = $f.id
  content_keywords = @("access card", "door")
  assigned_team = "Facilities"
} | ConvertTo-Json
Invoke-RestMethod -Method Post "$api/categories" -ContentType "application/json" -Body $cat
```

The AI uses the new category straight away. No retraining is needed.

---

## 5. Connect a Microsoft 365 mailbox

You need the Graph values in `backend/.env` (Step 2.5), and the Azure AD app needs the **application** permissions `Mail.Read` and `Mail.ReadWrite` with admin consent.

### Step 5.1 – Tell the system which mailbox to read

```powershell
$settings = @{
  mailboxes          = @("admin@esh-demo.com")
  sender_filter      = @()           # e.g. @("someone@gmail.com", "@company.com"); empty = everyone
  subject_filter     = @()           # e.g. @("IT", "help"); empty = every subject
  after_fetch_action = "mark_read"   # mark_read | none | delete
  fetch_interval_minutes = 5
} | ConvertTo-Json
Invoke-RestMethod -Method Put "$api/settings" -ContentType "application/json" -Body $settings
```

### Step 5.2 – Test first (dry run: nothing is saved or changed)

```powershell
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body '{"dry_run": true}' | ConvertTo-Json -Depth 5
```

### Step 5.3 – Fetch for real (emails → AI → tickets)

```powershell
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body '{}' | ConvertTo-Json -Depth 5
```

- Only unread mail received since the last fetch is read; each email is stored once only.
- An email is marked as read only **after** it has been saved.
- If the AI fails, the email stays `pending` and is retried (up to 3 times).

### Step 5.4 – Fetch automatically every few minutes

Stop the server (`Ctrl + C`) and start it with the scheduler:

```powershell
python -m backend.app --with-scheduler
```

Or run a single cycle, e.g. from Windows Task Scheduler:

```powershell
python -m backend.scheduler --once
```

---

## 6. Evaluate the AI

The labelled dataset is `backend/data/evaluation/dataset.json`: 14 configuration emails and 42 test emails, including hard cases, misleading keywords, Chinese emails and a reply thread.

### Step 6.1 – Run the evaluation

```powershell
python -m backend.evaluation.run_evaluation --methods keyword,tfidf,ai,ai_finetuned
```

It takes about 7 minutes with the AI methods. Faster variants:

```powershell
python -m backend.evaluation.run_evaluation --methods keyword,tfidf          # seconds
python -m backend.evaluation.run_evaluation --methods ai --limit 5          # first 5 emails
python -m backend.evaluation.run_evaluation --methods ai --tags hard        # only hard cases
python -m backend.evaluation.run_evaluation --methods ai --ids T01,T13
```

| Method | What it is |
|---|---|
| `keyword` | Baseline A – keyword rules only |
| `tfidf` | Baseline B – TF-IDF + nearest-centroid classifier |
| `ai` | Proposed AI (2 marking agents + 2 fill-form agents + similar agent) |
| `ai_finetuned` | Same AI + staff-verified examples (Week 7 fine tune) |

### Step 6.2 – Read the report

Reports are saved in `backend/data/evaluation/reports/` as `eval_<date>_<time>.md` (readable) and `.json` (all details). Each report has accuracy, precision, recall, macro-F1, the confusion matrix, field accuracy, a coverage-vs-threshold table and every wrong answer.

Latest results (42 test emails, `qwen2.5:7b`):

| Method | Accuracy | Macro F1 | Hard cases | Chinese | Field accuracy | s/email |
|---|---|---|---|---|---|---|
| keyword | 0.643 | 0.659 | 0.214 | 0.750 | – | 0.0 |
| tfidf | 0.643 | 0.644 | 0.357 | 0.625 | – | 0.0 |
| ai | 0.929 | 0.927 | 0.857 | 1.000 | 0.948 | 4.7 |
| ai_finetuned | 0.952 | 0.949 | 0.857 | 1.000 | 0.965 | 4.9 |

Targets from the report: accuracy ≥ 0.85, macro F1 ≥ 0.85, field accuracy ≥ 0.80.

The evaluation can also be started through the API: `POST /api/evaluation/run`, then follow it with `GET /api/jobs/<id>`.

---

## 7. Fine tune the AI

The model's weights are not retrained. The system improves from staff reviews instead:

| Step | How |
|---|---|
| 1. Review tickets | `POST /api/tickets/<id>/review` (Step 4.6). Each review becomes a verified example used in future prompts. |
| 2. See review statistics | `Invoke-RestMethod "$api/finetune/stats"` |
| 3. Get keyword suggestions | `Invoke-RestMethod "$api/categories/CAT-002/suggest-keywords"` |
| 4. Tune the confidence threshold from the last evaluation | `Invoke-RestMethod -Method Post "$api/finetune/threshold" -ContentType "application/json" -Body '{"target_accuracy": 0.95, "apply": true}'` |
| 5. (Optional) Export training data for a real LoRA fine-tune | `Invoke-RestMethod -Method Post "$api/finetune/export"` → `backend/data/finetune/training.jsonl` |

---

## 8. How the AI works

```
Email
  │ 1. Clean: remove signature, disclaimer, quoted replies; detect English / Chinese
  ▼
Marking agent A (intent)  ┐  both read ALL categories: description + examples + keyword hints
Marking agent B (action)  ┘  answer as text:  CATEGORY / CONFIDENCE / REASON
  │ 2. Similar agent: same category? → pass (keep the best reason)
  │                   different?     → retry once only, then majority vote + "Needs Review"
  ▼
Fill-form agent A (exact)    ┐  fill the PLAIN-TEXT form of the chosen category
Fill-form agent B (careful)  ┘  (not JSON) → Python reads the form back and checks each value
  │ 3. Similar agent: forms ≥ 80% similar? → pass   else → retry once only
  ▼
4. Confidence < threshold (default 0.60) or agents still disagree → status "Needs Review"
   otherwise → status "New"
```

Keywords are only a **hint**. The decision comes from the meaning of the whole email.

---

## 9. API reference

Base URL: `http://127.0.0.1:5000`

| Area | Method & path | Description |
|---|---|---|
| System | `GET /api/health` | Ollama / Graph / data status |
| | `GET, PUT /api/settings` | threshold, mailboxes, filters, interval… |
| | `GET /api/jobs/<id>` | background job progress |
| Forms | `GET, POST /api/forms` | list / create |
| | `GET, PUT, DELETE /api/forms/<id>` | read / update (version + 1) / soft delete |
| | `GET /api/forms/<id>/template` | plain-text form given to the AI |
| | `POST /api/forms/<id>/parse` | test the form reader `{text}` |
| | `GET /api/forms/field-types` | text, textarea, number, date, datetime, email, phone, select, multiselect, boolean |
| Categories | `GET, POST /api/categories` | list / create |
| | `GET, PUT, DELETE /api/categories/<id>` | read / update / soft delete |
| | `POST /api/categories/<id>/examples` | add an example email `{text}` |
| | `DELETE /api/categories/<id>/examples/<index>` | remove an example |
| | `GET /api/categories/<id>/suggest-keywords` | keyword suggestions |
| Emails | `GET, POST /api/emails` | list / add an email manually (`?process=true`) |
| | `GET, DELETE /api/emails/<id>` | read / soft delete (`?purge=true` removes personal data) |
| | `POST /api/emails/import` | upload `.eml` (`?process=true`) |
| | `POST /api/emails/fetch` | fetch from Graph `{dry_run, mailboxes, since, background}` |
| | `POST /api/emails/<id>/process` | run the AI → ticket |
| | `POST /api/emails/process-pending` | process all pending emails |
| AI | `POST /api/analyze` | analyse an email without saving |
| Tickets | `GET /api/tickets` | `?status=&category_id=&needs_review=&q=&sort=&page=` |
| | `POST /api/tickets` | create manually |
| | `GET, PUT, DELETE /api/tickets/<id>` | read / update / soft delete |
| | `POST /api/tickets/<id>/restore` | undo delete |
| | `PATCH /api/tickets/<id>/status` | `{status, by, note}` |
| | `POST /api/tickets/<id>/review` | `{action: approve/correct, category_id, fields, by}` |
| | `GET /api/tickets/summary`, `GET /api/tickets/statuses` | counts / allowed statuses |
| Evaluation | `POST /api/evaluation/run` | start an evaluation (background) |
| | `GET /api/evaluation/reports[/<id>]` | reports (`?format=markdown`) |
| | `GET /api/evaluation/dataset` | labelled dataset |
| Fine tune | `GET /api/finetune/stats`, `GET /api/finetune/examples` | review data |
| | `POST /api/finetune/threshold`, `POST /api/finetune/export` | tune threshold / export JSONL |

Errors are returned as JSON: `400` invalid request, `404` not found, `422` invalid fields (with details), `502` Graph error, `503` Ollama not available.

---

## 10. Project structure

```
fyp_12917024/
├─ README.md                  this file
├─ requirements.txt           Python packages
├─ Schedule.md                project schedule + design notes
├─ docs/DB_DESIGN.md          database design (ER diagram, tables, status flow)
├─ *.eml                      sample email for testing
└─ backend/
   ├─ app.py                  start the API          (python -m backend.app)
   ├─ scheduler.py            periodic fetch + AI    (python -m backend.scheduler)
   ├─ seed.py                 default categories/forms (python -m backend.seed [--reset])
   ├─ config.py, .env         settings / secrets
   ├─ models.py               input validation, ticket statuses
   ├─ storage/                JSON "database" (json_store.py, db.py)
   ├─ services/
   │   ├─ graph_client.py     Week 1   Microsoft Graph API
   │   ├─ email_service.py    Week 1   fetch, filters, duplicates, .eml import, processing
   │   ├─ email_cleaner.py    Week 2   cleaning
   │   ├─ analyst.py          Week 2   marking + fill-form agents
   │   ├─ similarity.py       Week 2   similar agent
   │   ├─ form_parser.py      Week 2   plain-text form → values
   │   ├─ keyword_matcher.py  Week 2   keyword hints / Baseline A
   │   ├─ form_service.py     Week 3-4 categories + forms
   │   ├─ ticket_service.py   Week 5-6 tickets + status + review
   │   ├─ fine_tune.py        Week 7   examples, keywords, threshold, export
   │   ├─ llm.py, text_utils.py
   ├─ resources/              REST endpoints (form, ticket, email, evaluation)
   ├─ evaluation/             metrics, baselines, run_evaluation
   ├─ tests/                  unit + API tests
   └─ data/                   JSON data (created on first run)
       └─ evaluation/         dataset.json + reports/
```

---

## 11. Troubleshooting

| Problem | Solution |
|---|---|
| `python` not found | Reinstall Python with "Add to PATH", or use `py` instead of `python`. |
| `ModuleNotFoundError: flask` (or similar) | Run Step 2.3 again (inside the venv if you made one). |
| `No module named backend` | Run commands from the project folder `fyp_12917024`, not from inside `backend/`. |
| `/api/health` shows `ollama.ok = false` | Start the Ollama app; check `ollama list`. |
| `model_available = false` | `ollama pull qwen2.5:7b`, or change `OLLAMA_MODEL` in `.env` and `llm_model` in settings. |
| HTTP 503 `llm_unavailable` | Ollama is not running or is too slow. Start it, then try again. |
| `Graph credentials missing` | Fill in `GRAPH_*` in `backend/.env` and restart the server. |
| Graph `401` / `403` | Check the client secret has not expired and the app has `Mail.Read` / `Mail.ReadWrite` with admin consent. |
| Fetch finds 0 emails | Only **unread** mail since the last fetch is read. Use `{"since": "2026-11-01T00:00:00Z"}` or set `only_unread` to `false`. |
| Chinese looks wrong in the console | Run `$env:PYTHONUTF8 = 1` first. The JSON files themselves are always UTF-8. |
| Start again with clean data | `python -m backend.seed --reset` (keeps `.bak` copies). |
| Port 5000 already used | `python -m backend.app --port 5050` |
