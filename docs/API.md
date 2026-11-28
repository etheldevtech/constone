# Using the API

The API must be running (`python -m backend serve`, see [SETUP.md](SETUP.md)). Run the commands
below in a **second** PowerShell window, after setting:

```powershell
$api = "http://127.0.0.1:5000/api"
```

`$api` exists only in the window where you set it.

> In Windows PowerShell 5.1, put `( … )` around `Invoke-RestMethod` when the API returns a list.
> Without it, `Select-Object` shows an empty table.

Contents:

1. [Ask the AI about an email](#1-ask-the-ai-about-an-email)
2. [Turn an email into a ticket](#2-turn-an-email-into-a-ticket)
3. [Work with tickets](#3-work-with-tickets)
4. [Create a form](#4-create-a-form)
5. [Create a category](#5-create-a-category)
6. [API reference](#6-api-reference)

---

## 1. Ask the AI about an email

`POST /api/analyze` runs the AI and saves nothing. It takes about 5 seconds. The first call after
Ollama starts can take about a minute, while the model loads into memory.

```powershell
$email = @{
  subject      = "Laptop"
  body         = "Since the password change last Friday I cannot log in to my laptop. The screen and keyboard are fine, no repair needed."
  sender_name  = "Chan Tai Man"
  sender_email = "taiman.chan@company.example"
} | ConvertTo-Json

$r = Invoke-RestMethod -Method Post "$api/analyze" -ContentType "application/json" -Body $email
$r | Select-Object category, confidence, reason, needs_review
$r.fields
```

Expected: **Account / Password Issue**, not Hardware Repair, even though the email says "laptop",
"screen" and "keyboard". The AI decides from the meaning of the whole email. Keywords are only a hint.

## 2. Turn an email into a ticket

**Send an email as JSON.** `?process=true` runs the AI straight away:

```powershell
$email = @{
  subject      = "New joiner"
  body         = "Ms Sato starts on 1 Dec in Finance. She will need a PC, an email account and access to the accounting system."
  sender_email = "karen.leung@company.example"
} | ConvertTo-Json

$r = Invoke-RestMethod -Method Post "$api/emails?process=true" -ContentType "application/json" -Body $email
$r.ticket | Select-Object id, status, category_name, priority, assigned_team
$r.ticket.fields
```

**Upload an `.eml` file:**

```powershell
$r = Invoke-RestMethod -Method Post "$api/emails/import?process=true" `
       -InFile ".\samples\course_update.eml" -ContentType "message/rfc822"
$r.ticket | Select-Object id, status, category_name
```

If you upload the same file again, `created` is `false`, and no second email or ticket is made.

**Fetch from a real mailbox:** see [SETUP.md, section 6](SETUP.md#6-connect-a-microsoft-365-mailbox).

## 3. Work with tickets

**List:**

```powershell
(Invoke-RestMethod "$api/tickets").items | Select-Object id, status, category_name, subject
(Invoke-RestMethod "$api/tickets?needs_review=true").items       # tickets the AI was unsure about
Invoke-RestMethod "$api/tickets/summary"
```

**Review** (human in the loop). Approve the AI result:

```powershell
$id = "TCK-2026-00001"      # an id from the list
Invoke-RestMethod -Method Post "$api/tickets/$id/review" -ContentType "application/json" `
  -Body (@{ action = "approve"; by = "ethel" } | ConvertTo-Json)
```

Or correct the category and/or fields:

```powershell
Invoke-RestMethod -Method Post "$api/tickets/$id/review" -ContentType "application/json" `
  -Body (@{ action = "correct"; category_id = "CAT-004"; fields = @{ software_name = "AutoCAD" }; by = "ethel" } | ConvertTo-Json)
```

Every review is saved in `backend/data/corrections.json`. The AI then uses it as an example for
similar emails (see [AI.md, section 4](AI.md#4-fine-tune-learning-from-staff-reviews)). A
"Needs Review" ticket becomes "New" after a review.

**Change the status:**

```powershell
Invoke-RestMethod -Method Patch "$api/tickets/$id/status" -ContentType "application/json" `
  -Body (@{ status = "In Progress"; by = "ethel"; note = "working on it" } | ConvertTo-Json)
```

`GET $api/tickets/statuses` lists every status and the allowed next statuses. A change that is not
allowed (for example `New` → `Resolved`) returns HTTP 400. The diagram is in
[DATABASE.md](DATABASE.md#ticket-status-flow).

**Edit, delete, restore:**

```powershell
Invoke-RestMethod -Method Put "$api/tickets/$id" -ContentType "application/json" -Body (@{ priority = "High" } | ConvertTo-Json)
Invoke-RestMethod -Method Delete "$api/tickets/$id"           # soft delete
Invoke-RestMethod -Method Post "$api/tickets/$id/restore"
```

## 4. Create a form

A form is the list of fields the AI fills after it picks a category. Create the form first, then
put its `id` (for example `FRM-008`) in the category's `form_id`.

Rules for each field:

- `name`: snake_case, starting with a letter (`card_number`). This is the key in `ticket.fields`.
- `label`: the words the AI sees. It must not contain `:`.
- `type`: `text`, `textarea`, `number`, `date`, `datetime`, `email`, `phone`, `select`, `multiselect` or `boolean`.
- `select` and `multiselect` need an `options` list.
- `description` and `example` are optional hints for the AI.
- Names and labels must be unique within one form.

```powershell
$form = @{
  name        = "Access Card Form"
  description = "Details needed to replace or fix a staff access card"
  fields      = @(
    @{ name = "staff_name";  label = "Staff name";  type = "text"; required = $true
       description = "Full name of the person who needs the card" },
    @{ name = "card_number"; label = "Card number"; type = "text"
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

See the plain-text form the AI will fill:

```powershell
(Invoke-RestMethod "$api/forms/$($f.id)/template").template
```

Every update adds 1 to the form's `version`, and each ticket records the version it was filled
with. A form that a category still uses cannot be deleted.

To connect a form to a category that already exists, send `cat_id` when you create or update the
form. The API sets that category's `form_id` to this form. `cat_id` is not stored on the form. An
unknown `cat_id` gives HTTP 400 and nothing is saved.

```powershell
# connect form $f.id to category CAT-002 (the category's form_id becomes $f.id)
Invoke-RestMethod -Method Put "$api/forms/$($f.id)" -ContentType "application/json" `
  -Body (@{ cat_id = "CAT-002" } | ConvertTo-Json)
```

## 5. Create a category

A category is one kind of request. The AI reads its **name**, **description**, **keywords** and
**example emails**, then picks one category for each email. Write the description in plain
language. It matters most.

```powershell
$cat = @{
  name             = "Access Card"
  description      = "Lost, broken, or not-working staff access cards. Use this when the sender wants a card replaced, reissued, or fixed."
  form_id          = $f.id
  content_keywords = @("access card", "door card", "staff card")
  subject_keywords = @("access card")
  examples         = @("I lost my access card and cannot enter 5F. Please reissue it. My name is Chan Tai Man.")
  default_priority = "Normal"           # Low | Normal | High | Urgent
  assigned_team    = "Facilities"
} | ConvertTo-Json
$c = Invoke-RestMethod -Method Post "$api/categories" -ContentType "application/json" -Body $cat
```

The AI uses the new category from the next email. No retraining is needed.

```powershell
# change it (only the keys you send change)
Invoke-RestMethod -Method Put "$api/categories/$($c.id)" -ContentType "application/json" `
  -Body (@{ description = "Lost, broken, or not-working staff and visitor access cards." } | ConvertTo-Json)

# add an example email
Invoke-RestMethod -Method Post "$api/categories/$($c.id)/examples" -ContentType "application/json" `
  -Body (@{ text = "My door card does not beep at the 3F gate this morning." } | ConvertTo-Json)

# hide it from the AI without deleting it
Invoke-RestMethod -Method Put "$api/categories/$($c.id)" -ContentType "application/json" -Body '{"active": false}'
```

The 7 default categories are CAT-001 to CAT-007: Account / Password Issue, Hardware Repair,
New Staff Onboarding, Software Request, Network / Wi-Fi Issue, Printer Issue, General Inquiry.

```powershell
(Invoke-RestMethod "$api/categories") | Select-Object id, name, form_id, active
```

## 6. API reference

Base URL: `http://127.0.0.1:5000`. `GET /` lists every route. Each route module in `backend/api/`
starts with the same list.

| Area | Method and path | What it does |
|---|---|---|
| System | `GET /api/health` | Ollama, Graph and data status |
| | `GET`, `PUT /api/settings` | runtime settings: thresholds, mailboxes, filters, interval… |
| | `GET /api/jobs`, `GET /api/jobs/<id>` | background jobs and their progress |
| Forms | `GET`, `POST /api/forms` | list / create |
| | `GET`, `PUT`, `DELETE /api/forms/<id>` | read / update (version + 1) / soft delete |
| | `GET /api/forms/<id>/template` | the plain-text form given to the AI |
| | `POST /api/forms/<id>/parse` | try the form reader on `{text}` |
| | `GET /api/forms/field-types` | the supported field types |
| Categories | `GET`, `POST /api/categories` | list (`?active_only=true&with_form=true`) / create |
| | `GET`, `PUT`, `DELETE /api/categories/<id>` | read (with its form) / update / soft delete |
| | `POST /api/categories/<id>/examples` | add an example email `{text}` |
| | `DELETE /api/categories/<id>/examples/<n>` | remove example number n (counting from 0) |
| | `GET /api/categories/<id>/suggest-keywords` | keyword ideas from staff reviews |
| Emails | `GET`, `POST /api/emails` | list (`?status=`) / add an email (`?process=true`) |
| | `GET`, `DELETE /api/emails/<id>` | read / soft delete (`?purge=true` also removes the personal content) |
| | `POST /api/emails/import` | upload an `.eml` file (`?process=true`) |
| | `POST /api/emails/fetch` | fetch from Graph `{dry_run, mailboxes, since, process, limit, background}` |
| | `POST /api/emails/<id>/process` | run the AI → ticket (`?force=true` to run again) |
| | `POST /api/emails/process-pending` | run the AI on every pending email `{limit, background}` |
| AI | `POST /api/analyze` | analyse an email, save nothing |
| Tickets | `GET /api/tickets` | `?status=&category_id=&needs_review=&q=&assigned_team=&sort=&page=&page_size=` |
| | `POST /api/tickets` | create by hand |
| | `GET`, `PUT`, `DELETE /api/tickets/<id>` | read / edit / soft delete |
| | `POST /api/tickets/<id>/restore` | undo the delete |
| | `PATCH /api/tickets/<id>/status` | `{status, by, note}` |
| | `POST /api/tickets/<id>/review` | `{action: approve or correct, category_id, fields, note, by}` |
| | `GET /api/tickets/summary`, `GET /api/tickets/statuses` | counts / statuses and allowed changes |
| Evaluation | `POST /api/evaluation/run` | start an evaluation in the background `{methods, limit, ids, tags}` |
| | `GET /api/evaluation/reports[/<id>]` | saved reports (`?format=markdown`) |
| | `GET /api/evaluation/dataset` | the labelled emails |
| Fine tune | `GET /api/finetune/stats`, `GET /api/finetune/examples` | review statistics / verified examples |
| | `POST /api/finetune/threshold` | best confidence threshold from a report `{target_accuracy, apply}` |
| | `POST /api/finetune/export` | reviews as JSONL in `backend/data/finetune/training.jsonl` |

`PUT` and `PATCH` do the same thing everywhere: only the keys you send are changed.

Errors are JSON `{"error": <code>, "message": <text>}`:

| HTTP | `error` | Meaning |
|---|---|---|
| 400 | `validation_error`, `bad_request` | a rule is broken (duplicate name, status change not allowed…) or a value is wrong |
| 404 | `not_found` | unknown id or URL |
| 422 | `invalid_input` | the body does not match the expected shape; `details` lists each field |
| 502 | `graph_error` | Microsoft Graph refused or failed |
| 503 | `llm_unavailable` | Ollama is not running or is too slow |
