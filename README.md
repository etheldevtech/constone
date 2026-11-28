# AI-Driven Email to Ticket Automation – Backend

COMP8960SEF Capstone Project · WONG WAN NGA ETHEL (s12917024)

This backend reads support emails from a Microsoft 365 mailbox. A local AI works out what each
sender wants, picks the right **category**, and fills in that category's **form**. The result is
saved as a **ticket** that support staff review.

- **AI:** a local model through Ollama (`qwen2.5:7b`). No email is sent to an outside AI service.
- **Storage:** JSON files in `backend/data/`. No database server is needed.
- **API:** a Flask REST API. The React frontend comes later.

## How it works
 
```
Microsoft 365 mailbox
   │  Graph API: new mail only, each email stored once
   ▼
Clean the email ─► 2 marking agents ─► similar agent ─► category
                                                          │
                   2 fill-form agents ◄── that category's plain-text form
                          │
                   similar agent ─► ticket: "New", or "Needs Review" when the AI is unsure
                                         │
                         staff review ─► verified example ─► better prompts next time (fine tune)
```

[docs/AI.md](docs/AI.md) explains every step and the evaluation results
(AI accuracy 0.93, against 0.64 for the keyword and TF-IDF baselines).

## Quick start

Install Python 3.11+ and [Ollama](https://ollama.com/download) first. Then, in PowerShell, from
the project folder:

```powershell
python -m pip install -r requirements.txt
ollama pull qwen2.5:7b
Copy-Item backend\.env.example backend\.env     # add the Graph values later to read a real mailbox
python -m unittest                             # checks the install; needs no Ollama or mailbox
python -m backend serve                        # the API runs on http://127.0.0.1:5000
```

The full steps are in [docs/SETUP.md](docs/SETUP.md).

## Commands

| Command | What it does |
|---|---|
| `python -m backend serve` | Start the API |
| `python -m backend serve --with-scheduler` | Start the API, and fetch and process new mail every 5 minutes |
| `python -m backend fetch` | Fetch and process new mail once (e.g. from Windows Task Scheduler) |
| `python -m backend seed --reset` | Wipe all data and create the 7 default categories and forms again |
| `python -m backend evaluate --methods keyword,tfidf,ai,ai_finetuned` | Run the evaluation |
| `python -m unittest -v` | Run the tests |

## Documentation

| File | Read it to |
|---|---|
| [docs/SETUP.md](docs/SETUP.md) | install, configure, start, connect a mailbox, fix problems |
| [docs/API.md](docs/API.md) | try the API step by step, create categories and forms, look up any endpoint |
| [docs/AI.md](docs/AI.md) | understand the AI pipeline, the fine-tuning and the evaluation |
| [docs/DATABASE.md](docs/DATABASE.md) | see the data design: tables, fields, ticket status flow |

## Project structure

```
fyp_12917024/
├─ README.md
├─ requirements.txt
├─ docs/                    setup, API, AI and database guides
├─ samples/                 .eml emails to import + the Security Incident category (samples/README.md)
├─ tests/test_backend.py    all tests (a fake AI and a fake mailbox, so no setup needed)
└─ backend/
   ├─ __main__.py           the command line: python -m backend ...
   ├─ app.py                the Flask app: registers the routes, turns errors into JSON
   ├─ config.py             values from .env + the default runtime settings
   ├─ db.py                 the JSON-file database
   ├─ schemas.py            input validation + ticket status rules
   ├─ seed.py               the 7 default categories and forms
   ├─ evaluation.py         baselines, metrics, the experiment, reports
   ├─ api/                  HTTP only: read the request, call a service, return JSON
   │   ├─ forms.py          /api/forms, /api/categories
   │   ├─ emails.py         /api/emails, /api/analyze
   │   ├─ tickets.py        /api/tickets
   │   ├─ system.py         /api/settings, /api/health, /api/jobs, /api/evaluation, /api/finetune
   │   └─ helpers.py        reading requests, background jobs
   ├─ services/             business rules
   │   ├─ forms.py          create and change forms and categories
   │   ├─ emails.py         fetch, import, skip duplicates, process, scheduler
   │   ├─ graph.py          Microsoft Graph mail client
   │   └─ tickets.py        tickets, status changes, staff review
   ├─ ai/                   the AI pipeline
   │   ├─ analyst.py        marking agents, fill-form agents, similar agent
   │   ├─ email_text.py     cleaning, language, keywords, text similarity
   │   ├─ form_text.py      the plain-text form: write it, read it back, compare two
   │   ├─ feedback.py       fine tune: examples, keyword ideas, threshold, export
   │   └─ llm.py            the Ollama connection (+ a fake model for tests)
   └─ data/                 the JSON data (created on first start) + evaluation/dataset.json
```

A request goes `api/` → `services/` → `ai/` → `db.py`. Simple reads (list, get one) go straight
from `api/` to `db.py`. Files with the same name in `api/` and `services/` cover the same area.

## Project plan

| Week | Deliverable | Where in the code |
|---|---|---|
| 1 (7/11) | Graph API | `services/graph.py`, `services/emails.py` |
| 2 (14/11) | AI analyst email (AI marking), evaluation | `ai/`, `evaluation.py` |
| 3–4 (28/11) | Form resource (category, form design), DB design | `api/forms.py`, `services/forms.py`, `docs/DATABASE.md` |
| 5–6 (12/12) | Ticket resource (CRUD), update status | `api/tickets.py`, `services/tickets.py` |
| 7 (19/12) | AI fine tune | `ai/feedback.py` |
| 8 (26/12) | Frontend design | not started |

Other planned items and where they are now:

- "Keyword finding and pairing": the keyword hints in `ai/email_text.py` (`keyword_hits`)
- "Select user / email": `sender_filter` in the settings
- "Filter title": `subject_filter` in the settings
