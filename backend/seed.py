"""
seed.py
Creates the starting forms and categories (IT help desk), matching the report.

    python -m backend.seed            # only if empty
    python -m backend.seed --reset    # wipe ALL JSON data (tickets, emails...) and re-seed
"""

from __future__ import annotations

import argparse
import shutil

from backend.services import form_service
from backend.storage.db import Database, get_db, set_db

FORMS = [
    {
        "key": "account",
        "name": "Account Access Form",
        "description": "Login, password, account lock and MFA problems",
        "fields": [
            {"name": "affected_user", "label": "Affected user", "type": "text", "required": True,
             "description": "Full name of the person who cannot access the account"},
            {"name": "username", "label": "Username or email", "type": "text",
             "description": "Login name or email address of the account"},
            {"name": "system", "label": "System", "type": "text", "required": True,
             "description": "System / application / device the user cannot access, in the email's words"},
            {"name": "problem_type", "label": "Problem type", "type": "select", "required": True,
             "options": ["Forgot password", "Account locked", "Cannot log in", "MFA problem",
                         "Password expired", "Other"]},
            {"name": "since_when", "label": "Since when", "type": "text",
             "description": "When the problem started, as written in the email"},
        ],
    },
    {
        "key": "hardware",
        "name": "Hardware Repair Form",
        "description": "Broken or faulty physical devices",
        "fields": [
            {"name": "device_type", "label": "Device type", "type": "select", "required": True,
             "options": ["Laptop", "Desktop", "Monitor", "Keyboard or mouse", "Mobile phone",
                         "Docking station", "Projector", "Other"]},
            {"name": "asset_tag", "label": "Asset tag", "type": "text",
             "description": "Company asset number on the device", "example": "LT-0457"},
            {"name": "location", "label": "Location", "type": "text", "required": True,
             "description": "Office / floor / room where the device is", "example": "Hong Kong office, 5F"},
            {"name": "problem_description", "label": "Problem description", "type": "textarea", "required": True,
             "description": "What is wrong with the device, in one or two sentences"},
        ],
    },
    {
        "key": "onboarding",
        "name": "New Staff Onboarding Form",
        "description": "Equipment and accounts for a new joiner",
        "fields": [
            {"name": "staff_name", "label": "New staff name", "type": "text", "required": True},
            {"name": "department", "label": "Department", "type": "text", "required": True},
            {"name": "job_title", "label": "Job title", "type": "text"},
            {"name": "start_date", "label": "Start date", "type": "date", "required": True},
            {"name": "items_requested", "label": "Items requested", "type": "multiselect",
             "options": ["PC", "Laptop", "Email account", "Mobile phone", "Access card", "VPN",
                         "Accounting system access", "CRM access", "Printer access"]},
        ],
    },
    {
        "key": "software",
        "name": "Software Request Form",
        "description": "Install, upgrade or licence software",
        "fields": [
            {"name": "software_name", "label": "Software name", "type": "text", "required": True,
             "example": "Adobe Acrobat Pro"},
            {"name": "request_type", "label": "Request type", "type": "select", "required": True,
             "options": ["New installation", "Upgrade", "Licence", "Uninstall", "Software error"]},
            {"name": "requested_for", "label": "Requested for", "type": "text",
             "description": "Name of the person who needs the software"},
            {"name": "asset_tag", "label": "Asset tag", "type": "text",
             "description": "Asset number of the computer, if given"},
            {"name": "needed_by", "label": "Needed by", "type": "date"},
        ],
    },
    {
        "key": "network",
        "name": "Network Issue Form",
        "description": "Wi-Fi, LAN, VPN and internet problems",
        "fields": [
            {"name": "connection_type", "label": "Connection type", "type": "select", "required": True,
             "options": ["Wi-Fi", "Wired LAN", "VPN", "Internet"]},
            {"name": "location", "label": "Location", "type": "text", "required": True,
             "description": "Where the problem happens (office, floor, room, home)"},
            {"name": "scope", "label": "Affected users", "type": "select",
             "options": ["Only me", "Several people", "Whole floor or office"]},
            {"name": "problem_description", "label": "Problem description", "type": "textarea", "required": True},
        ],
    },
    {
        "key": "printer",
        "name": "Printer Issue Form",
        "description": "Printing, scanning, toner and paper problems",
        "fields": [
            {"name": "printer_name", "label": "Printer name", "type": "text",
             "description": "Printer name or ID if given", "example": "PRN-5F-01"},
            {"name": "location", "label": "Location", "type": "text", "required": True},
            {"name": "problem_type", "label": "Problem type", "type": "select", "required": True,
             "options": ["Paper jam", "Toner or ink", "Cannot print", "Print quality", "Scanner", "Other"]},
            {"name": "problem_description", "label": "Problem description", "type": "textarea"},
        ],
    },
    {
        "key": "general",
        "name": "General Inquiry Form",
        "description": "Questions that are not a request for work",
        "fields": [
            {"name": "topic", "label": "Topic", "type": "text", "required": True},
            {"name": "question", "label": "Question", "type": "textarea", "required": True},
        ],
    },
]

CATEGORIES = [
    {
        "form": "account", "name": "Account / Password Issue",
        "description": "The sender cannot sign in or access an existing account: forgotten or expired "
                       "password, locked account, MFA / two-factor problems, login errors after a "
                       "password change. The device itself works.",
        "examples": [
            "Subject: Locked out. I typed my password wrong too many times and now Outlook says my account is locked. Can you unlock it?",
            "Subject: 忘記密碼. 我忘記了電腦登入密碼，請幫我重設。",
        ],
        "subject_keywords": ["password", "locked", "login", "密碼"],
        "content_keywords": ["password", "log in", "login", "sign in", "locked", "mfa", "authenticator", "reset", "密碼", "登入"],
        "default_priority": "High", "assigned_team": "IT Service Desk",
    },
    {
        "form": "hardware", "name": "Hardware Repair",
        "description": "A physical device is broken, damaged or faulty and needs repair or replacement: "
                       "laptop, desktop, monitor, keyboard, mouse, docking station, projector.",
        "examples": [
            "Subject: Monitor broken. The monitor on my desk (asset MN-2231) at 3F shows vertical lines and flickers.",
            "Subject: Laptop battery. My laptop LT-0912 battery swells and the case does not close. I'm in the Kowloon office.",
        ],
        "subject_keywords": ["repair", "broken", "laptop", "screen"],
        "content_keywords": ["broken", "repair", "screen", "keyboard", "monitor", "laptop", "battery", "damaged", "壞", "維修"],
        "default_priority": "Normal", "assigned_team": "IT Hardware Support",
    },
    {
        "form": "onboarding", "name": "New Staff Onboarding",
        "description": "A manager or HR announces a new joiner and asks IT to prepare equipment, "
                       "email account and system access before the start date.",
        "examples": [
            "Subject: New joiner. Peter Lam joins Marketing as Designer on 3 March. Please prepare a laptop, email and VPN.",
            "Subject: 新同事入職. 陳小明將於12月1日加入財務部，請準備電腦和電郵帳戶。",
        ],
        "subject_keywords": ["new joiner", "onboarding", "new staff", "入職"],
        "content_keywords": ["new joiner", "joins", "start date", "onboarding", "new staff", "first day", "新同事", "入職"],
        "default_priority": "Normal", "assigned_team": "IT Service Desk",
    },
    {
        "form": "software", "name": "Software Request",
        "description": "Request to install, upgrade, license or remove a software application, or a "
                       "software program that crashes / shows errors.",
        "examples": [
            "Subject: Need Visio. Please install Microsoft Visio on my PC (DT-1102), I need it for process diagrams by Friday.",
            "Subject: Excel keeps crashing. Since the update Excel closes itself whenever I open a large file.",
        ],
        "subject_keywords": ["install", "software", "licence", "license"],
        "content_keywords": ["install", "software", "licence", "license", "upgrade", "application", "crash", "安裝", "軟件"],
        "default_priority": "Normal", "assigned_team": "IT Applications",
    },
    {
        "form": "network", "name": "Network / Wi-Fi Issue",
        "description": "Problems connecting to the network: Wi-Fi, wired LAN, VPN or internet is slow, "
                       "dropping or not available.",
        "examples": [
            "Subject: No Wi-Fi in meeting room. The Wi-Fi in Room 7A keeps dropping, everyone in the meeting lost connection.",
            "Subject: VPN. I can't connect to the VPN from home, it times out.",
        ],
        "subject_keywords": ["wifi", "wi-fi", "network", "vpn", "internet"],
        "content_keywords": ["wifi", "wi-fi", "network", "vpn", "internet", "connection", "lan", "網絡", "上網"],
        "default_priority": "High", "assigned_team": "IT Network",
    },
    {
        "form": "printer", "name": "Printer Issue",
        "description": "A printer, copier or scanner does not work: paper jam, toner, cannot print, "
                       "bad print quality, scanning problems.",
        "examples": [
            "Subject: Printer jam. The printer PRN-2F-03 near reception has a paper jam that we cannot clear.",
            "Subject: 打印機. 5樓打印機印出來全是條紋。",
        ],
        "subject_keywords": ["printer", "print", "打印"],
        "content_keywords": ["printer", "print", "toner", "paper jam", "scanner", "copier", "打印", "影印"],
        "default_priority": "Low", "assigned_team": "IT Hardware Support",
    },
    {
        "form": "general", "name": "General Inquiry",
        "description": "A question or information request that does not ask IT to fix, install or set up "
                       "anything (e.g. policies, how-to questions, schedules, announcements).",
        "examples": [
            "Subject: Question. What is the IT policy for using personal phones for work email?",
            "Subject: Office hours. What are the service desk opening hours during Chinese New Year?",
        ],
        "subject_keywords": ["question", "inquiry", "enquiry"],
        "content_keywords": ["question", "policy", "how do i", "what is", "查詢"],
        "default_priority": "Low", "assigned_team": "IT Service Desk",
    },
]


def seed(db: Database | None = None) -> dict:
    if db is not None:
        set_db(db)
    db = get_db()
    if db.categories.count() or db.forms.count():
        return {"seeded": False, "message": "data already exists (use --reset to re-seed)"}
    form_ids = {}
    for f in FORMS:
        data = {k: v for k, v in f.items() if k != "key"}
        form_ids[f["key"]] = form_service.create_form(data)["id"]
    for c in CATEGORIES:
        data = {k: v for k, v in c.items() if k != "form"}
        data["form_id"] = form_ids[c["form"]]
        form_service.create_category(data)
    return {"seeded": True, "forms": len(FORMS), "categories": len(CATEGORIES)}


def reset(db: Database | None = None) -> None:
    db = db or get_db()
    for name in ("forms", "categories", "emails", "tickets", "corrections", "settings"):
        p = db.data_dir / f"{name}.json"
        if p.exists():
            shutil.copy(p, p.with_suffix(".json.bak"))
            p.unlink()
    set_db(Database(db.data_dir))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="wipe all JSON data first (a .bak copy is kept)")
    args = ap.parse_args()
    if args.reset:
        reset()
    print(seed())
