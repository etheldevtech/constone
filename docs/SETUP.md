# Setup: install, run, connect a mailbox

All commands are for **PowerShell**, run from the project folder:

```powershell
cd C:\Users\ethel\OneDrive\Desktop\fyp_12917024
```

Contents:

1. [What you need](#1-what-you-need)
2. [Install](#2-install)
3. [The settings file](#3-the-settings-file-env)
4. [Check the install](#4-check-the-install)
5. [Start the API](#5-start-the-api)
6. [Connect a Microsoft 365 mailbox](#6-connect-a-microsoft-365-mailbox)
7. [Start again with clean data](#7-start-again-with-clean-data)
8. [Troubleshooting](#8-troubleshooting)

---

## 1. What you need

| Software | Needed for |
|---|---|
| Python 3.11 or newer (tested on 3.13) | the backend |
| Ollama, with the model `qwen2.5:7b` (about 5 GB of disk, 8 GB+ of RAM) | the AI |
| An Azure AD app with the Graph **application** permissions `Mail.Read` and `Mail.ReadWrite`, admin consent granted | reading a real mailbox only |

Everything except section 6 works without Azure. You can type in or upload test emails instead.

## 2. Install

Check Python:

```powershell
python --version
```

It should print `Python 3.11` or newer. If not, install it from https://www.python.org/downloads/
and tick **"Add python.exe to PATH"**.

Install the packages (Flask, Flask-CORS, MSAL, requests, ollama, pydantic):

```powershell
python -m pip install -r requirements.txt
```

Install Ollama from https://ollama.com/download, then download the model (one time, about 4.7 GB):

```powershell
ollama pull qwen2.5:7b
ollama list
```

`ollama list` should show `qwen2.5:7b`. Ollama runs in the background on `http://localhost:11434`.

## 3. The settings file `.env`

```powershell
Copy-Item backend\.env.example backend\.env
notepad backend\.env
```

```ini
GRAPH_TENANT_ID=<your tenant id>
GRAPH_CLIENT_ID=<your client id>
GRAPH_CLIENT_SECRET=<your client secret>

OLLAMA_HOST=http://localhost:11434
OLLAMA_MODEL=qwen2.5:7b

API_HOST=127.0.0.1
API_PORT=5000
```

Leave the three `GRAPH_` lines empty until you connect a mailbox.

> `backend/.env` holds secrets. It is in `.gitignore`. Never commit or share it.

## 4. Check the install

```powershell
python -m unittest
```

Expected: `Ran 27 tests ... OK`. The tests use a fake AI and a fake mailbox, so they need neither
Ollama nor the internet.

## 5. Start the API

```powershell
python -m backend serve
```

On the first start the 7 default categories and their 7 forms are created in `backend/data/`.
Leave this window open. The API runs at **http://127.0.0.1:5000**, and opening that address in a
browser lists every route. Stop the server with `Ctrl + C`.

Open a **second** PowerShell window in the same folder and check the connections:

```powershell
Invoke-RestMethod http://127.0.0.1:5000/api/health | ConvertTo-Json -Depth 5
```

Check for:

- `ollama.ok = true` and `ollama.model_available = true`
- `graph_configured = true`, once the `GRAPH_` values are in `.env`. Restart the server after editing `.env`.
- `counts.categories = 7`

Another port: `python -m backend serve --port 5050`.

To try the AI now, see [API.md](API.md).

## 6. Connect a Microsoft 365 mailbox

You need the `GRAPH_` values in `backend/.env`, `graph_configured = true` in `/api/health`, and
an Azure app that may read the mailbox (see section 1).

### 6.1 Tell the backend which mailbox to read

Run this in the second window, while the server is running. Replace the mailbox address with the
real one.

```powershell
$api = "http://127.0.0.1:5000/api"
$settings = @{
  mailboxes                = @("admin@esh-demo.com")
  sender_filter            = @()            # e.g. @("someone@example.com", "@company.com"); empty = everyone
  subject_filter           = @()            # e.g. @("IT", "help"); empty = every subject
  after_fetch_action       = "mark_read"    # mark_read | none | delete
  only_unread              = $true
  fetch_interval_minutes   = 5
  initial_lookback_minutes = 1440
  auto_process             = $true          # run the AI right after fetching
} | ConvertTo-Json
Invoke-RestMethod -Method Put "$api/settings" -ContentType "application/json" -Body $settings
```

### 6.2 Test with a dry run

A dry run lists the mail it would read. It does not save anything, mark mail as read, or call the AI.

```powershell
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body '{"dry_run": true}' | ConvertTo-Json -Depth 5
```

### 6.3 Fetch for real (emails → AI → tickets)

```powershell
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body '{}' | ConvertTo-Json -Depth 5
(Invoke-RestMethod "$api/tickets").items | Select-Object id, status, category_name, subject
```

What happens:

1. The backend reads the **Inbox** of each mailbox (up to 500 messages per fetch).
2. It stores each new email once. A known Graph id or `Message-ID` counts as a duplicate.
3. Only **after** an email is stored is it marked as read (or deleted, if `after_fetch_action = "delete"`).
4. When `auto_process` is on, the AI processes up to 50 pending emails. Each one becomes a ticket.
   - `status = "New"`: the AI was confident.
   - `status = "Needs Review"`: the confidence was below 0.60, or the agents disagreed.
5. If the AI fails, the email stays `pending` and is tried again on the next fetch, at most 3 times.

### 6.4 Fetch automatically

Start the server with the scheduler. It fetches and processes every `fetch_interval_minutes`:

```powershell
python -m backend serve --with-scheduler
```

Or run one cycle at a time, for example from Windows Task Scheduler:

```powershell
python -m backend fetch
```

### 6.5 Which mail is read

By default, each fetch reads **unread Inbox mail received since the previous fetch**:

| Situation | Mail that is read |
|---|---|
| First fetch of a mailbox | unread mail from the last `initial_lookback_minutes` (default 1440 = 24 hours) |
| Every fetch after that | unread mail received after `last_fetch_at` for that mailbox |
| Scheduler | the same rule, every `fetch_interval_minutes` (default 5) |

So a normal fetch does **not** use a fixed time window, and it skips mail that is already read.

**Example: fetch the last 30 minutes, including mail that is already read.**

```powershell
Invoke-RestMethod -Method Patch "$api/settings" -ContentType "application/json" -Body '{"only_unread": false}'

$since = (Get-Date).ToUniversalTime().AddMinutes(-30).ToString("yyyy-MM-ddTHH:mm:ssZ")
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body (@{
  since   = $since
  process = $true
} | ConvertTo-Json)
```

Emails that are already stored count as duplicates and do not get a second ticket. To make only
the **first** fetch look back 30 minutes, set `initial_lookback_minutes` to `30` before that fetch.

## 7. Start again with clean data

```powershell
python -m backend seed --reset
```

This deletes all forms, categories, emails, tickets, reviews and settings, keeping a `.bak` copy of
each file in `backend/data/`. Then it creates the 7 default categories and forms again. Stop the
server first.

## 8. Troubleshooting

| Problem | Solution |
|---|---|
| `python` not found | Reinstall Python with "Add to PATH", or use `py` instead of `python`. |
| `ModuleNotFoundError: flask` (or similar) | Run `python -m pip install -r requirements.txt` again (section 2). |
| `No module named backend` | Run commands from the project folder `fyp_12917024`, not from inside `backend\`. |
| `/api/health` shows `ollama.ok = false` | Start the Ollama app, then check `ollama list`. |
| `model_available = false` | Run `ollama pull qwen2.5:7b`, or set `OLLAMA_MODEL` in `.env` and `llm_model` in the settings to a model you have. |
| HTTP 503 `llm_unavailable` | Ollama is not running or is too slow. Start it and try again. |
| `Graph credentials missing` | Fill in the `GRAPH_` values in `backend\.env` and restart the server. |
| Graph `401` / `403` | Check that the client secret has not expired, and that the app has `Mail.Read` / `Mail.ReadWrite` with admin consent. |
| A fetch finds 0 emails | Only unread mail since the last fetch is read (section 6.5). Send `{"since": "2026-11-01T00:00:00Z"}` or set `only_unread` to `false`. |
| Chinese looks wrong in the console | Run `$env:PYTHONUTF8 = 1` first. The JSON files are always UTF-8. |
| Port 5000 is already in use | `python -m backend serve --port 5050` |
| An empty table from `Select-Object` | Windows PowerShell 5.1: put `( … )` around `Invoke-RestMethod` when the API returns a list. |
