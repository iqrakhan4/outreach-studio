#!/usr/bin/env python3
"""Create a folder of FAKE data so you can explore Outreach Studio without Gmail.

    python examples/make_demo_data.py demo_data
    OUTREACH_DIR=demo_data python outreach_studio.py          (macOS / Linux)
    $env:OUTREACH_DIR="demo_data"; python outreach_studio.py  (Windows PowerShell)

Everything here is fictional (example.com addresses). Sending is impossible in demo
mode unless you enter real Gmail credentials, so it is safe to click around.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
target = Path(sys.argv[1] if len(sys.argv) > 1 else "demo_data")
target.mkdir(parents=True, exist_ok=True)
now = datetime.now(IST).replace(microsecond=0)

settings = {
    "sender_name": "Alex Doe",
    "sender_email": "alex.doe@example.com",
    "mobile": "+91 90000 00000",
    "linkedin": "https://www.linkedin.com/in/alex-doe-demo/",
    "resume_path": "resume.pdf",
}
(target / "settings.json").write_text(json.dumps(settings, indent=2))
(target / "resume.pdf").write_bytes(b"%PDF-1.4\n% demo resume placeholder\n")

PEOPLE = [  # name, company domain, role of the contact
    ("Priya Nair", "northwind.example", "Talent Acquisition Lead"),
    ("Rahul Verma", "northwind.example", "Senior Recruiter"),
    ("Meera Iyer", "contoso-labs.example", "HR Business Partner"),
    ("Karan Shah", "contoso-labs.example", "Analytics Manager"),
    ("Sana Qureshi", "acme-corp.example", "Talent Acquisition Specialist"),
    ("Dev Patel", "acme-corp.example", "Data Team Lead"),
    ("Isha Rao", "globex.example", "Recruiter"),
    ("Neil D'Souza", "globex.example", "Senior Data Analyst"),
    ("Tara Menon", "initech.example", "Head of Talent"),
    ("Omar Ali", "initech.example", "BI Developer"),
    ("Lena Fernandes", "umbrella.example", "Campus Hiring Partner"),
    ("Vikram Joshi", "umbrella.example", "Analytics Lead"),
]


def workdays_ago(n):
    d, c = now, 0
    while c < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            c += 1
    return d


sent = {}
for i, (name, dom, role) in enumerate(PEOPLE):
    when = workdays_ago(2 + i)
    email = f"{name.split()[0].lower()}@{dom}"
    sent[email] = {
        "email": email, "name": name, "subject": f"Data Analyst application | Alex Doe ({dom.split('.')[0].title()})",
        "sent_at": when.isoformat(timespec="seconds"), "sent_date": when.date().isoformat(),
        "timestamp_precision": "second", "follow_up_status": "not_followed_up", "follow_up_at": None,
        "thread_message_id": f"<demo-{i}@mail.gmail.com>", "thread_status": "exact",
        "thread_subject": f"Data Analyst application | Alex Doe ({dom.split('.')[0].title()})",
    }
# two people have replied, one address bounced, one already got a follow-up
sent["priya@northwind.example"].update(replied=True, replied_at=now.isoformat(timespec="seconds"), reply_details={
    "message_id": "<demo-reply-1@mail.gmail.com>", "subject": "Re: Data Analyst application | Alex Doe (Northwind)",
    "from": ["priya@northwind.example"], "reply_to": [], "to": ["alex.doe@example.com"], "cc": [],
    "references": "<demo-0@mail.gmail.com>", "in_reply_to": "<demo-0@mail.gmail.com>", "date": ""})
sent["sana@acme-corp.example"].update(replied=True)
sent["omar@initech.example"].update(bounced=True)
fu_time = workdays_ago(1).isoformat(timespec="seconds")
sent["meera@contoso-labs.example"].update(follow_ups=[{"sent_at": fu_time, "subject": "Re: demo", "preview": "Hi Meera, ..."}],
                                         follow_up_status="followed_up", follow_up_at=fu_time)
(target / "sent_log.json").write_text(json.dumps({"schema_version": 2, "timezone": "Asia/Kolkata", "sent_emails": sent}, indent=2))

contacts = [
    ("Jordan Lee", "jordan.lee@stark-industries.example", "Senior Recruiter", "Junior Data Analyst", "Stark Industries"),
    ("Maya Singh", "maya.singh@stark-industries.example", "Analytics Manager", "Junior Data Analyst", "Stark Industries"),
    ("Chris Tan", "chris.tan@wayne-enterprises.example", "Talent Acquisition Partner", "BI Analyst", "Wayne Enterprises"),
    ("Zoya Ali", "zoya.ali@wayne-enterprises.example", "Reporting Lead", "BI Analyst", "Wayne Enterprises"),
    ("Arjun Mehta", "arjun.mehta@hooli.example", "HR Manager", "Associate Data Analyst", "Hooli"),
]
store = []
for name, email, role, job, co in contacts:
    first = name.split()[0]
    store.append({
        "name": name, "email": email, "enabled": True, "approved": email.startswith("chris"),
        "subject": f"{job} application | Alex Doe",
        "greeting": f"Hi {first},",
        "paragraphs": [
            f"I recently applied for the {job} role at {co} and wanted to reach out directly.",
            "I am a computer science graduate with a six-month analytics internship, and I work mostly in Python, SQL and Power BI.",
            "I have attached my resume and would be grateful if you could point me to the right person on the team.",
        ],
        "address_note": "Email verified (demo data).", "attach_resume": None, "added_at": now.isoformat(timespec="seconds"),
    })
(target / "contacts_store.json").write_text(json.dumps({"schema_version": 1, "contacts": store}, indent=2))
print(f"Demo data written to {target.resolve()}\nRun:  OUTREACH_DIR={target} python outreach_studio.py")
