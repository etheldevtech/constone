# Sample emails

| File | What it is |
|---|---|
| `course_update.eml` | a real email, for trying the `.eml` import |
| `helpdesk_1_mailbox_full.eml` | Kelvin typed his password on a fake Microsoft page |
| `helpdesk_2_supplier_invoice.eml` | Finance forwards a fake supplier invoice |
| `helpdesk_3_gift_cards.eml` | a manager reports a fake "CEO" asking for gift cards (Cantonese) |
| `add_security_category.ps1` | creates the **Security Incident** category and form that the 3 helpdesk emails need |

The 3 helpdesk emails test whether the AI understands an email or only matches its words. All 3
belong to the same new category, but they share nothing else: language, tone, layout, who is
writing, and where the important facts are. None of them uses a word from the category's keyword
list. The people, companies and addresses are made up (`.example` domains).

## 1. Create the category and form

With the API running (`python -m backend serve`), from the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File samples\add_security_category.ps1
```

It prints the new ids (`FRM-008` and `CAT-008` after a fresh seed). Run it again after
`python -m backend seed --reset`. A form or category that already exists is updated, not copied.

**Security Incident** category: priority High, team IT Security. Its form has 7 fields:

| Field | Type | What the AI should write |
|---|---|---|
| `affected_user` | text, required | the person who got the message (not always the sender) |
| `incident_type` | select, required | Phishing link or fake login page · Fake invoice or payment request · Pretending to be a manager or colleague · Virus or malware · Account used by someone else · Other |
| `suspicious_sender` | email | the address the bad message came from |
| `link_opened` | boolean | was a link clicked or an attachment opened |
| `password_entered` | boolean | was a password, code or card number typed |
| `happened_at` | datetime | when the bad message arrived |
| `what_happened` | textarea, required | a short summary and what IT is asked to do |

## 2. Run the AI on the emails

In a second PowerShell window:

```powershell
$api = "http://127.0.0.1:5000/api"
Get-ChildItem .\samples\helpdesk_*.eml | ForEach-Object {
    $r = Invoke-RestMethod -Method Post "$api/emails/import?process=true" -InFile $_.FullName -ContentType "message/rfc822"
    Write-Host "`n=== $($_.Name) -> $($r.ticket.category_name) ($($r.ticket.status), $($r.ticket.id), email $($r.email.id))"
    Write-Host ($r.ticket.fields | Format-List | Out-String).Trim()
}
```

Each file is stored once. Importing it again returns the same ticket without running the AI.
To run the AI again on an email, use its id: `Invoke-RestMethod -Method Post "$api/emails/EML-000001/process?force=true"`.

## 3. What the AI should find

| | 1 mailbox full | 2 supplier invoice | 3 gift cards |
|---|---|---|---|
| Category | Security Incident | Security Incident | Security Incident |
| Affected user | Kelvin Ho | Grace Chan (Ricky and Wendy got it too) | Mandy Yip |
| Incident type | Phishing link or fake login page | Fake invoice or payment request | Pretending to be a manager or colleague |
| Suspicious sender | admin@micros0ft-mailcare.example | accounts@harbourlane-suppl1es.example | davidwong.ceo.office@freemail.example |
| Link or attachment opened | Yes | No | No (no link or attachment) |
| Password or code entered | Yes | empty or No | empty or No |
| When it happened | 2026-11-26 09:40 | 2026-11-25 16:12 | 2026-11-27, a little after 10:00 |

What makes each email hard:

1. **Mailbox full.** Written on a phone: all lower case, typos, and a subject that says nothing
   ("pls help asap"). It says *password*, *sign in* and *log in*, so the keyword matcher picks
   Account / Password Issue. But the sender says the account still works. The real problem is
   that he gave his password to a fake page.
2. **Supplier invoice.** A formal HTML email with a signature and a disclaimer. The key facts are
   in the forwarded message, which the cleaner moves to the thread part. There are two look-alike
   supplier addresses: the AI must pick the fake one, not the real supplier and not the person
   reporting it. The date must come from the forwarded message (25 Nov), not from the day Grace
   sent the email (27 Nov). No category keyword matches at all.
3. **Gift cards.** Written in Cantonese mixed with English. The writer (Joyce) is not the affected
   person (Mandy). It ends with two questions, so it looks like a General Inquiry. The time is
   vague ("今朝十點幾", "a little after ten this morning").

If the AI gets one wrong, correct the ticket with the category id that the script printed. When
the category changes, the old fields are dropped, so send the new form's fields too. The
correction becomes an example for similar emails
(see [AI.md, section 4](../docs/AI.md#4-fine-tune-learning-from-staff-reviews)). For email 1:

```powershell
$fix = @{
  action = "correct"; category_id = "CAT-008"; by = "ethel"
  fields = @{
    affected_user     = "Kelvin Ho"
    incident_type     = "Phishing link or fake login page"
    suspicious_sender = "admin@micros0ft-mailcare.example"
    link_opened       = $true
    password_entered  = $true
    happened_at       = "2026-11-26 09:40"
    what_happened     = "Typed his password on a fake Microsoft page from a 'mailbox full' email. Asks if he must change it."
  }
}
Invoke-RestMethod -Method Post "$api/tickets/TCK-2026-00001/review" -ContentType "application/json" `
  -Body ($fix | ConvertTo-Json -Depth 4)
```
