# How to set up, add a category and form, and let the AI sort new mail

This backend reads a Microsoft 365 inbox, asks a local AI (Ollama) which **category** the email belongs to, fills that category's **form**, and saves a **ticket**.

All commands are PowerShell, run from the project folder:

```powershell
cd C:\Users\ethel\OneDrive\Desktop\fyp_12917024
```

Keep the API server running in one window. Run the other commands in a second window.

```powershell
$api = "http://127.0.0.1:5000/api"
```

---

## 1. How to set up

### 1.1 Software

| Software | What it is for |
|---|---|
| Python 3.11 or newer | the API |
| Ollama, with the model `qwen2.5:7b` | the local AI |
| An Azure AD app with Graph application permissions `Mail.Read` and `Mail.ReadWrite` (admin consent granted) | reading a real mailbox |

A real mailbox is required only for section 4. Category, form, and a pasted test email work without Azure.

### 1.2 Install

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If PowerShell blocks the activate script, run this once, then activate again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Install Ollama from https://ollama.com/download, then:

```powershell
ollama pull qwen2.5:7b
ollama list
```

`ollama list` should show `qwen2.5:7b`. Ollama listens on `http://localhost:11434`.

### 1.3 Settings file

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

Leave the three `GRAPH_` lines empty if you are not connecting a mailbox yet. Do not commit `backend/.env`.

### 1.4 Start

```powershell
python -m backend.app
```

The first start creates 7 categories and 7 forms in `backend/data/`. The API is at http://127.0.0.1:5000.

Check it from the second window:

```powershell
Invoke-RestMethod http://127.0.0.1:5000/api/health | ConvertTo-Json -Depth 5
```

You want:

- `ollama.ok = true` and `model_available = true`
- `graph_configured = true` when the mailbox values in `.env` are filled in
- `counts.categories = 7`

Stop the server with `Ctrl + C`.

### 1.5 Tell it which mailbox to read

Do this before section 4. Replace the address with the real mailbox.

```powershell
$settings = @{
  mailboxes               = @("admin@esh-demo.com")
  sender_filter           = @()
  subject_filter          = @()
  after_fetch_action      = "mark_read"
  only_unread             = $true
  fetch_interval_minutes  = 5
  initial_lookback_minutes = 1440
  auto_process            = $true
} | ConvertTo-Json
Invoke-RestMethod -Method Put "$api/settings" -ContentType "application/json" -Body $settings
```

`auto_process = true` means: after mail is saved, the AI assigns a category and fills the form.

---

## 2. How to create a category

A category is one kind of request, for example "Access Card". The AI reads the **name**, **description**, **keywords**, and **example emails**, then picks one category for each email.

Create the form first (section 3) so you have a `form_id` to attach. A category with no form still gets a ticket, and the form fields stay empty.

```powershell
$cat = @{
  name             = "Access Card"
  description      = "Lost, broken, or not-working staff access cards. Use this when the sender wants a card replaced, reissued, or fixed."
  form_id          = "FRM-008"          # id returned when you created the form
  content_keywords = @("access card", "door card", "staff card")
  subject_keywords = @("access card")
  examples         = @(
    "I lost my access card and cannot enter 5F. Please reissue it. My name is Chan Tai Man."
  )
  default_priority = "Normal"           # Low | Normal | High | Urgent
  assigned_team    = "Facilities"
  active           = $true
} | ConvertTo-Json
Invoke-RestMethod -Method Post "$api/categories" -ContentType "application/json" -Body $cat
```

The new category is used on the next email. No retraining step is required. Set `active` to `$false` to hide it from the AI without deleting it.

See what already exists (the first start creates CAT-001 to CAT-007):

```powershell
(Invoke-RestMethod "$api/categories") | Select-Object id, name, form_id, active
```

Change one later:

```powershell
Invoke-RestMethod -Method Put "$api/categories/CAT-008" -ContentType "application/json" -Body (@{
  description = "Lost, broken, or not-working staff access cards, including visitor cards."
} | ConvertTo-Json)
```

Add another example email (these help the AI):

```powershell
Invoke-RestMethod -Method Post "$api/categories/CAT-008/examples" -ContentType "application/json" -Body (@{
  text = "My door card does not beep at the 3F gate this morning."
} | ConvertTo-Json)
```

The seven built-in categories are: Account / Password Issue, Hardware Repair, New Staff Onboarding, Software Request, Network / Wi-Fi Issue, Printer Issue, General Inquiry.

---

## 3. How to create a form

A form is the list of fields the AI fills after it picks a category. Create the form, copy the returned `id` (for example `FRM-008`), and put that id in the category's `form_id`.

Field `name` must be snake_case and start with a letter (`card_number`). `label` is the words the AI sees, and it must not contain `:`. `select` and `multiselect` need an `options` list. Names and labels must be unique inside one form.

Allowed `type` values: `text`, `textarea`, `number`, `date`, `datetime`, `email`, `phone`, `select`, `multiselect`, `boolean`.

```powershell
$form = @{
  name        = "Access Card Form"
  description = "Details needed to replace or fix a staff access card"
  fields      = @(
    @{ name = "staff_name";  label = "Staff name";  type = "text";  required = $true
       description = "Full name of the person who needs the card" },
    @{ name = "card_number"; label = "Card number"; type = "text";  required = $false
       description = "Number printed on the card, if the email states it" },
    @{ name = "floor";       label = "Floor";       type = "select"; required = $true
       options = @("1F", "2F", "3F", "Other") },
    @{ name = "problem";     label = "Problem";     type = "textarea"; required = $true
       description = "What is wrong with the card, in the sender's words" }
  )
} | ConvertTo-Json -Depth 6
$f = Invoke-RestMethod -Method Post "$api/forms" -ContentType "application/json" -Body $form
$f.id
```

See the plain-text form the AI fills:

```powershell
(Invoke-RestMethod "$api/forms/$($f.id)/template").template
```

List every form:

```powershell
(Invoke-RestMethod "$api/forms") | Select-Object id, name, version
```

A form that a category still uses cannot be deleted. Point the category at another form first, or delete the category.

On Windows PowerShell 5.1, wrap `Invoke-RestMethod` in `( )` before `Select-Object` when the API returns a list.

---

## 4. Last 30 minutes of email, then the AI assigns a category and fills the form

### What works today

The path is already built and is the normal way this backend runs:

1. Read messages from the **Inbox** of each mailbox in settings.
2. Save each new message once (`graph_id` / `Message-ID` duplicates are skipped).
3. Because `auto_process` defaults to `true`, call the AI on each saved message that is still `pending`.
4. The AI picks **one** category and fills **that category's form**.
5. The result is stored as a ticket. Open tickets with `GET /api/tickets`.

Two ways to run it:

**One time**

```powershell
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body "{}"
```

**On a timer** (default every 5 minutes). Stop the server with `Ctrl + C`, then:

```powershell
python -m backend.app --with-scheduler
```

Or one cycle from Windows Task Scheduler:

```powershell
python -m backend.scheduler --once
```

Each new email becomes a ticket. Check them:

```powershell
(Invoke-RestMethod "$api/tickets").items | Select-Object id, status, category_name, subject
```

`status = "New"` means the AI was confident enough. `status = "Needs Review"` means the confidence was under 0.60, or the two AI passes disagreed. A failed AI call leaves the email `pending` and retries up to 3 times.

This needs all of the following at the same time:

- `backend/.env` has the three `GRAPH_` values, and the server was restarted after you saved them
- `GET /api/health` shows `graph_configured = true` and `ollama.model_available = true`
- `settings.mailboxes` contains the real mailbox address
- the Azure app can read that mailbox (application `Mail.Read` and `Mail.ReadWrite`, admin consent)

Try a dry run first. A dry run lists mail and does not save it, mark it read, or call the AI:

```powershell
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body '{"dry_run": true}' | ConvertTo-Json -Depth 5
```

### What the default time window actually is

The default fetch is **unread Inbox mail since the previous successful fetch**.

| Situation | Mail that is read |
|---|---|
| First fetch for that mailbox | unread Inbox mail from the last `initial_lookback_minutes` (default **1440 minutes, which is 24 hours**) |
| Every fetch after that | unread Inbox mail with `receivedDateTime` **after** `last_fetch_at` for that mailbox |
| Scheduler | the same rule, repeated every `fetch_interval_minutes` (default **5**) |

So a normal run does **not** use a fixed "last 30 minutes" window, and it does **not** include mail that is already read. It also reads the Inbox only (up to 500 messages per mailbox per fetch) and sends at most 50 pending emails to the AI per fetch.

`after_fetch_action` defaults to `mark_read`, so a message saved once is marked read and will not be picked up again while `only_unread` is true.

### How to fetch the last 30 minutes, including mail that is already read

Set unread-only off, then pass `since` as UTC time 30 minutes ago. `process: true` runs the AI even if you later turn `auto_process` off.

```powershell
Invoke-RestMethod -Method Patch "$api/settings" -ContentType "application/json" -Body (@{
  only_unread = $false
} | ConvertTo-Json)

$since = (Get-Date).ToUniversalTime().AddMinutes(-30).ToString("yyyy-MM-ddTHH:mm:ssZ")
Invoke-RestMethod -Method Post "$api/emails/fetch" -ContentType "application/json" -Body (@{
  since   = $since
  process = $true
} | ConvertTo-Json)
```

Messages already stored are counted as duplicates and are not turned into a second ticket. To make the **first** fetch use 30 minutes and still skip read mail, leave `only_unread` as `$true` and set `initial_lookback_minutes` to `30` **before any fetch has saved `last_fetch_at`**. After the first successful fetch, the next runs follow `last_fetch_at`, so pass `since` again whenever you want a fresh 30-minute window.

To repeat that 30-minute pull automatically, set `fetch_interval_minutes` to `30` and start with `--with-scheduler`. That still follows `last_fetch_at` (new mail since the last cycle), which lines up with 30 minutes only when the job really runs every 30 minutes and does not skip a cycle.
