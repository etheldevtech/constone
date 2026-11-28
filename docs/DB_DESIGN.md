# Database Design (JSON prototype)

The prototype stores data in JSON files under `backend/data/` (one file per table).
`backend/storage/json_store.py` provides `insert / get / find / update / delete (soft) / restore`,
so later only this layer has to change to move to a real database (e.g. PostgreSQL / MySQL / MongoDB).

Every record has: `id`, `created_at`, `updated_at`, `is_deleted`, `deleted_at` (soft delete).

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

### forms.json – Form design
| Field | Type | Notes |
|---|---|---|
| id | string | `FRM-001` |
| name | string | unique (case-insensitive) |
| description | string | |
| fields | FormField[] | see below |
| version | int | +1 on every update; tickets store the version they used (`ai.form_version`) |

**FormField**
| Field | Type | Notes |
|---|---|---|
| name | string | snake_case key stored in `ticket.fields` |
| label | string | text shown to staff **and** to the AI in the plain-text form (no `:`) |
| type | enum | text, textarea, number, date, datetime, email, phone, select, multiselect, boolean |
| required | bool | missing required values are listed in `ticket.missing_required` |
| options | string[] | for select / multiselect |
| description, example | string | hints for the AI |

### categories.json – Category
| Field | Type | Notes |
|---|---|---|
| id | string | `CAT-001` |
| name | string | unique |
| description | string | plain-language description; the main input for AI marking |
| form_id | FK → forms | |
| examples | string[] | verified example emails (few-shot) |
| subject_keywords, content_keywords | string[] | supporting hints + Baseline A |
| default_priority | Low / Normal / High / Urgent | |
| assigned_team | string | default routing |
| active | bool | inactive categories are not offered to the AI |

### emails.json – Raw email
De-duplicated by `graph_id` and `internet_message_id` (no email is stored twice).
`status`: `pending → processing → processed`; on error it goes back to `pending` and is retried
until `attempts = 3`, then `failed`. `DELETE /api/emails/<id>?purge=true` blanks the personal
content but keeps the audit record (privacy requirement).

### tickets.json – Ticket
| Field | Type | Notes |
|---|---|---|
| id | string | `TCK-<year>-00001` |
| source | email / manual | |
| email_id | FK → emails | one ticket per email (checked) |
| subject, description | string | description = cleaned email body |
| requester | {name, email} | |
| category_id, category_name | FK → categories | name copied for history |
| form_id | FK → forms | |
| fields | object | `{field_name: value}` validated against the form |
| field_issues, missing_required | list | validation output |
| priority | enum | category default; raised to High if the email is urgent |
| status | enum | see state machine |
| status_history | list | `{from, to, by, note, at}` (audit trail) |
| assigned_team, assigned_to | string | |
| ai | object | `category, confidence, reason, needs_review, review_reasons, language, keyword_hints, fields, agents{marking, filling, category_check, form_check}, model, llm_calls, processing_seconds` |
| reviewed, review | bool / object | set by the human-in-the-loop review |

### corrections.json – Staff review (feedback loop)
Created by `POST /api/tickets/<id>/review`. Rows with `use_as_example = true` are used as
few-shot examples for future emails (Week 7 fine tune) and can be exported as JSONL.

### settings.json – Runtime settings (single document)
`confidence_threshold`, `similarity_threshold`, `max_retries`, `few_shot_examples_per_category`,
`llm_model`, `mailboxes`, `sender_filter`, `subject_filter`, `after_fetch_action`
(none / mark_read / delete), `only_unread`, `fetch_interval_minutes`, `initial_lookback_minutes`,
`last_fetch_at`, `auto_process`.

## Ticket status state machine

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

Invalid transitions are rejected with HTTP 400 and the list of allowed next states.

## Migration to a real database
| JSON | SQL |
|---|---|
| one file | one table |
| `fields` (form) | `form_field` table (form_id, name, label, type, required, options JSON) |
| `examples`, keywords | `category_example`, `category_keyword` tables |
| `ticket.fields` | JSON column (forms are dynamic) or `ticket_field_value` table |
| `status_history` | `ticket_status_history` table |
| `ai` | `ai_result` table (1:1 with ticket) |
