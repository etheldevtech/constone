# Database design (JSON prototype)

The prototype keeps its data in JSON files in `backend/data/`, one file per table. All file access
is in `backend/db.py` (`all / get / find / insert / update / delete / restore`). Moving to a real
database (PostgreSQL, MySQL, MongoDB…) means rewriting only that file.

Every record has `id`, `created_at`, `updated_at` and `is_deleted`. Deleting is a soft delete: the
record stays, with `is_deleted = true` and `deleted_at`.

| File | Id format | Holds |
|---|---|---|
| `forms.json` | `FRM-001` | form designs |
| `categories.json` | `CAT-001` | request categories; each points to a form |
| `emails.json` | `EML-000001` | emails from Graph, `.eml` files or the API |
| `tickets.json` | `TCK-2026-00001` | tickets |
| `corrections.json` | `COR-000001` | staff reviews of AI results (the feedback loop) |
| `settings.json` | one object | runtime settings |

## ER diagram

```mermaid
erDiagram
    FORM ||--o{ CATEGORY : "used by"
    CATEGORY ||--o{ TICKET : classifies
    FORM ||--o{ TICKET : "fields follow"
    EMAIL ||--o| TICKET : "creates"
    TICKET ||--o{ CORRECTION : "reviewed in"
    CATEGORY ||--o{ CORRECTION : "final category"

    FORM {
        string id PK "FRM-001"
        string name UK
        string description
        list fields "FormField[]"
        int version
    }
    CATEGORY {
        string id PK "CAT-001"
        string name UK
        string description "AI reads this"
        string form_id FK
        list examples "example emails"
        list subject_keywords
        list content_keywords
        string default_priority
        string assigned_team
        bool active
    }
    EMAIL {
        string id PK "EML-000001"
        string source "graph | eml | manual"
        string mailbox
        string graph_id UK
        string internet_message_id UK
        string conversation_id
        string subject
        string sender_name
        string sender_email
        datetime received_at
        text body
        text clean_body
        string language "en | zh | mixed"
        string status "pending | processing | processed | failed"
        int attempts
        string ticket_id FK
    }
    TICKET {
        string id PK "TCK-2026-00001"
        string source "email | manual"
        string email_id FK
        string category_id FK
        string form_id FK
        object fields "values of the form"
        list missing_required
        string priority
        string status
        list status_history
        string assigned_team
        string assigned_to
        object ai "category, confidence, reason, agents..."
        bool reviewed
    }
    CORRECTION {
        string id PK "COR-000001"
        string ticket_id FK
        string email_id FK
        text email_text
        string action "approve | correct"
        string ai_category_id
        string final_category_id FK
        object ai_fields
        object final_fields
        list changed_fields
        bool category_changed
        bool use_as_example
        string by
    }
```

## Tables

### forms.json: form designs

| Field | Type | Notes |
|---|---|---|
| id | string | `FRM-001` |
| name | string | unique (upper/lower case ignored) |
| description | string | |
| fields | FormField[] | see below |
| version | int | +1 on every update; each ticket records the version it used (`ai.form_version`) |

**FormField**

| Field | Type | Notes |
|---|---|---|
| name | string | snake_case key in `ticket.fields` |
| label | string | shown to staff **and** to the AI in the plain-text form; no `:` |
| type | enum | text, textarea, number, date, datetime, email, phone, select, multiselect, boolean |
| required | bool | empty required fields are listed in `ticket.missing_required` |
| options | string[] | for select / multiselect |
| description, example | string | hints for the AI |

### categories.json: request categories

| Field | Type | Notes |
|---|---|---|
| id | string | `CAT-001` |
| name | string | unique |
| description | string | plain language; the main thing the AI reads |
| form_id | FK → forms | |
| examples | string[] | example emails (few-shot) |
| subject_keywords, content_keywords | string[] | hints for the AI, and Baseline A of the evaluation |
| default_priority | Low / Normal / High / Urgent | |
| assigned_team | string | where new tickets go |
| active | bool | inactive categories are not offered to the AI |

### emails.json: emails as received

Duplicates are found by `graph_id` and `internet_message_id`, so no email is stored twice.

`status` moves `pending → processing → processed`. On an AI error it goes back to `pending` and is
tried again later. After `attempts = 3` it becomes `failed`, and `error` says why.

`DELETE /api/emails/<id>?purge=true` blanks the personal content (body, sender, recipients,
attachment names) but keeps the record for the audit trail (privacy requirement).

### tickets.json: tickets

| Field | Type | Notes |
|---|---|---|
| id | string | `TCK-<year>-00001` |
| source | email / manual | |
| email_id | FK → emails | at most one ticket per email |
| subject, description | string | description = the cleaned email body |
| requester | {name, email} | |
| category_id, category_name | FK → categories | the name is copied, for history |
| form_id | FK → forms | |
| fields | object | `{field_name: value}`, checked against the form |
| field_issues, missing_required | list | the result of that check |
| priority | enum | the category default; raised to High when the email is urgent |
| status | enum | see [the status flow](#ticket-status-flow) |
| status_history | list | `{from, to, by, note, at}` for every change (audit trail) |
| assigned_team, assigned_to | string | |
| ai | object | `category, confidence, reason, needs_review, review_reasons, language, keyword_hints, fields, agents{marking, filling, category_check, form_check}, model, llm_calls, processing_seconds` |
| reviewed, review | bool / object | set by the staff review |

### corrections.json: staff reviews (the feedback loop)

Made by `POST /api/tickets/<id>/review`. Rows with `use_as_example = true` become few-shot examples
for later emails, and can be exported as JSONL (see [AI.md](AI.md#4-fine-tune-learning-from-staff-reviews)).

### settings.json: runtime settings

One object. Missing keys fall back to the defaults in `backend/config.py` (`DEFAULT_SETTINGS`):

| Setting | Default | Meaning |
|---|---|---|
| `confidence_threshold` | 0.60 | below this a ticket gets "Needs Review" |
| `similarity_threshold` | 0.80 | how alike the two filled forms must be |
| `max_retries` | 1 | retries when the agents disagree |
| `few_shot_examples_per_category` | 2 | examples per category in the marking prompt |
| `llm_model` | `qwen2.5:7b` | the Ollama model |
| `mailboxes` | `[]` | mailboxes to fetch |
| `sender_filter` | `[]` | accept only these addresses / `@domains` (empty = everyone) |
| `subject_filter` | `[]` | accept only subjects containing one of these (empty = all) |
| `after_fetch_action` | `mark_read` | `none`, `mark_read` or `delete` |
| `only_unread` | true | fetch unread mail only |
| `fetch_interval_minutes` | 5 | the scheduler interval |
| `initial_lookback_minutes` | 1440 | how far back the first fetch of a mailbox looks |
| `last_fetch_at` | `{}` | per mailbox: the received time of the newest mail fetched |
| `auto_process` | true | run the AI right after fetching |

## Ticket status flow

```mermaid
stateDiagram-v2
    [*] --> NeedsReview: AI unsure
    [*] --> New: AI confident / manual
    NeedsReview --> New: review
    NeedsReview --> Assigned
    NeedsReview --> Rejected
    New --> Assigned
    New --> InProgress
    New --> NeedsReview
    New --> Rejected
    New --> Closed
    Assigned --> InProgress
    Assigned --> New
    Assigned --> OnHold
    Assigned --> Closed
    InProgress --> OnHold
    InProgress --> Resolved
    InProgress --> Assigned
    OnHold --> InProgress
    OnHold --> Closed
    Resolved --> Closed
    Resolved --> InProgress: reopen
    Closed --> InProgress: reopen
    Rejected --> NeedsReview
```

The rules are `STATUS_TRANSITIONS` in `backend/schemas.py`. A change that is not allowed is refused
with HTTP 400 and the list of allowed next statuses. A Closed or Rejected ticket must be reopened
before it can be edited.

## Moving to a real database

| JSON | SQL |
|---|---|
| one file | one table |
| `fields` (in a form) | a `form_field` table (form_id, name, label, type, required, options JSON) |
| `examples`, keywords | `category_example`, `category_keyword` tables |
| `ticket.fields` | a JSON column (forms change at run time) or a `ticket_field_value` table |
| `status_history` | a `ticket_status_history` table |
| `ai` | an `ai_result` table (1 to 1 with ticket) |
