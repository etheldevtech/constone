<#
Creates the "Security Incident" form and category that the helpdesk_*.eml samples need.

The API must be running (python -m backend serve). From the project folder:

    powershell -ExecutionPolicy Bypass -File samples\add_security_category.ps1

Run it again at any time, for example after "python -m backend seed --reset".
A form or category that already exists is updated, never duplicated.
#>

$ErrorActionPreference = "Stop"
$api = "http://127.0.0.1:5000/api"

# Windows PowerShell 5.1 sends a string body as ISO-8859-1, which turns Chinese into "?".
# Sending the JSON as UTF-8 bytes avoids that.
function Send-Json([string]$Method, [string]$Url, $Data) {
    $bytes = [Text.Encoding]::UTF8.GetBytes(($Data | ConvertTo-Json -Depth 6))
    Invoke-RestMethod -Method $Method -Uri $Url -ContentType "application/json; charset=utf-8" -Body $bytes
}

$form = @{
    name        = "Security Incident Form"
    description = "Suspicious emails, scams and other possible attacks"
    fields      = @(
        @{ name = "affected_user"; label = "Affected user"; type = "text"; required = $true
           description = "Full name of the person who received the message or whose account is at risk. This can be someone other than the sender of the email" },
        @{ name = "incident_type"; label = "Incident type"; type = "select"; required = $true
           options = @("Phishing link or fake login page", "Fake invoice or payment request",
                       "Pretending to be a manager or colleague", "Virus or malware",
                       "Account used by someone else", "Other") },
        @{ name = "suspicious_sender"; label = "Suspicious sender"; type = "email"
           description = "Address the suspicious message came from, not the address of the person reporting it" },
        @{ name = "link_opened"; label = "Link or attachment opened"; type = "boolean"
           description = "Did the person click a link or open an attachment in the suspicious message" },
        @{ name = "password_entered"; label = "Password or code entered"; type = "boolean"
           description = "Did the person type a password, MFA code or card number after clicking" },
        @{ name = "happened_at"; label = "When it happened"; type = "datetime"
           description = "When the suspicious message arrived or the incident happened" },
        @{ name = "what_happened"; label = "What happened"; type = "textarea"; required = $true
           description = "One or two sentences: what happened and what the sender asks IT to do" }
    )
}

$category = @{
    name             = "Security Incident"
    description      = "The sender reports a suspicious or fake message, a scam or a possible attack: phishing links or fake login pages, fake invoices or changed bank details, someone pretending to be a manager or colleague, viruses or malware, or an account that someone else may be using. Choose this over Account / Password Issue when an attacker may be involved, even if the account still works."
    examples         = @(
        "Subject: Is this real? I got an email from 'DHL' asking me to pay a HK`$18 customs fee through a link before they deliver my parcel. I did not click it.",
        "Subject: 電腦彈出勒索訊息. 我開咗一個 Excel 附件之後，電腦彈出好多視窗，話我啲檔案被鎖咗，要俾錢先解鎖。"
    )
    subject_keywords = @("phishing", "suspicious", "scam", "spam", "可疑")
    content_keywords = @("phishing", "suspicious", "scam", "fake", "virus", "malware", "hacked",
                         "ransomware", "釣魚", "詐騙", "可疑", "病毒")
    default_priority = "High"
    assigned_team    = "IT Security"
}

# The form first: the category needs its id
$existing = (Invoke-RestMethod "$api/forms") | Where-Object { $_.name -eq $form.name } | Select-Object -First 1
if ($existing) {
    $f = Send-Json Put "$api/forms/$($existing.id)" $form
    Write-Host "Updated form $($f.id) '$($f.name)' (now version $($f.version))"
} else {
    $f = Send-Json Post "$api/forms" $form
    Write-Host "Created form $($f.id) '$($f.name)'"
}

$category.form_id = $f.id
$existing = (Invoke-RestMethod "$api/categories") | Where-Object { $_.name -eq $category.name } | Select-Object -First 1
if ($existing) {
    $c = Send-Json Put "$api/categories/$($existing.id)" $category
    Write-Host "Updated category $($c.id) '$($c.name)' -> form $($c.form_id)"
} else {
    $c = Send-Json Post "$api/categories" $category
    Write-Host "Created category $($c.id) '$($c.name)' -> form $($c.form_id)"
}
