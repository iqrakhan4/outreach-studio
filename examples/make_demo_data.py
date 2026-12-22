#!/usr/bin/env python3
"""Create a folder of FAKE data so you can explore Outreach Studio without Gmail.

    python examples/make_demo_data.py demo_data
    OUTREACH_DIR=demo_data python outreach_studio.py          (macOS / Linux)
    $env:OUTREACH_DIR="demo_data"; python outreach_studio.py  (Windows PowerShell)

Everything here is fictional (.example addresses). It fills every tab: Today, Inbox
(with replies and check-in reminders), Jobs, LinkedIn, Referrals, Outbox, Follow-ups and
Sent log. Nothing can be sent unless you enter real Gmail credentials, so it is safe to
click around.
"""
import json
import sqlite3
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

# ---------------------------------------------------------------- inbox: a local copy of the conversations
ME = settings["sender_email"]
db = sqlite3.connect(target / "mail_cache.db")
db.executescript("""
CREATE TABLE IF NOT EXISTS msgs(gmid TEXT PRIMARY KEY, thrid TEXT, contact TEXT, mine INTEGER, kind TEXT, from_name TEXT,
  from_addr TEXT, subject TEXT, ts REAL, body TEXT, unread INTEGER DEFAULT 0, headers TEXT);
CREATE INDEX IF NOT EXISTS i_contact ON msgs(contact, ts);
CREATE TABLE IF NOT EXISTS threads(thrid TEXT, contact TEXT, PRIMARY KEY(thrid, contact));
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS handled(contact TEXT PRIMARY KEY, ts REAL);
CREATE TABLE IF NOT EXISTS remind(contact TEXT PRIMARY KEY, due TEXT, why TEXT, set_ts REAL, stop INTEGER);
DELETE FROM msgs; DELETE FROM threads;
""")
n = 0


def msg(contact, mine, kind, body, when, unread=0):
    global n
    n += 1
    e = sent[contact]
    name = "Alex Doe" if mine else e["name"]
    db.execute("INSERT INTO msgs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
               (f"demo{n}", f"thr-{contact}", contact, int(mine), kind, name, ME if mine else contact,
                ("Re: " if n > 1 else "") + e["subject"], when.timestamp(), body, unread, json.dumps({
                    "date": when.strftime("%a, %d %b %Y %H:%M:%S %z"), "subject": e["subject"], "message_id": f"<demo{n}@mail.gmail.com>",
                    "in_reply_to": "", "references": "", "from": [ME if mine else contact], "reply_to": [],
                    "to": [contact if mine else ME], "cc": [], "attachments": []})))
    db.execute("INSERT OR IGNORE INTO threads VALUES(?,?)", (f"thr-{contact}", contact))


for c, e in sent.items():  # every first email you sent
    msg(c, True, "SENT", "Hi,\n\nI am writing about the Data Analyst opening...", datetime.fromisoformat(e["sent_at"]))
msg("priya@northwind.example", False, "REFERRAL",
    "Hi Alex, thanks for reaching out. Happy to refer you internally. Could you send me the job ID you are applying for?", now - timedelta(hours=3), 1)
msg("sana@acme-corp.example", False, "RESUME_REQUEST",
    "Hi Alex, I have shared your resume with the hiring manager and will update you by next week.", workdays_ago(3))
msg("sana@acme-corp.example", True, "SENT", "Thank you so much, Sana! Looking forward to hearing from you.", workdays_ago(3) + timedelta(hours=1))
msg("karan@contoso-labs.example", False, "WAIT",
    "Hi Alex, I am on leave till the 5th, will check with the team once I am back.", workdays_ago(2))
msg("karan@contoso-labs.example", True, "SENT", "Sure, thank you Karan. Enjoy your break!", workdays_ago(2) + timedelta(hours=2))
msg("dev@acme-corp.example", False, "INTERVIEW",
    "Hi Alex, your profile looks interesting. Are you free for a 20 minute call on Thursday?", now - timedelta(hours=20), 1)
msg("isha@globex.example", False, "AUTO_REPLY",
    "I am out of office until Monday with limited access to email.", workdays_ago(5))
msg("omar@initech.example", False, "BOUNCE", "Address not found: the email account does not exist.", workdays_ago(10))
msg("tara@initech.example", False, "NO_OPENING",
    "Hi Alex, thank you for writing. We do not have entry-level openings right now.", workdays_ago(4))
db.commit()
db.close()
for c in ("dev@acme-corp.example", "karan@contoso-labs.example", "tara@initech.example"):  # what the inbox watcher records
    sent[c].update(replied=True, replied_at=now.isoformat(timespec="seconds"))
sent["isha@globex.example"]["back_on"] = (now + timedelta(days=(7 - now.weekday()) % 7 or 7)).date().isoformat()
(target / "sent_log.json").write_text(json.dumps({"schema_version": 2, "timezone": "Asia/Kolkata", "sent_emails": sent}, indent=2))

# ---------------------------------------------------------------- LinkedIn list
LI = [  # name, company, position, stage, extra
    ("Ananya Gupta", "Hooli", "Talent Partner", "to_invite", {"connection_note": "Hi Ananya, I'd appreciate connecting regarding Hooli's Associate Data Analyst opening in Pune."}),
    ("Rohit Kulkarni", "Stark Industries", "Senior Recruiter", "invited", {}),
    ("Fatima Sheikh", "Wayne Enterprises", "Talent Acquisition", "accepted", {}),
    ("Nikhil Bose", "Globex", "Analytics Manager", "messaged", {"followups": 1}),
    ("Kavya Reddy", "Northwind", "Data Team Lead", "replied", {"li_quote": "Sure, send me your resume and the role you are looking at."}),
    ("Arjun Pillai", "Contoso Labs", "Recruiter", "on_hold", {"note": "On leave till the 5th, check in after."}),
    ("Simran Gill", "Umbrella", "HR Manager", "closed", {}),
]
day = now.date()
people = []
for i, (name, co, pos, stage, extra) in enumerate(LI):
    p = {"name": name, "company": co, "position": pos, "url": f"https://www.linkedin.com/in/{name.lower().replace(' ', '-')}-demo",
         "email": "", "role": "Data Analyst", "job_location": "Pune" if i % 2 else "Mumbai", "channel": "LinkedIn", "stage": stage,
         "followups": 0, "next_date": (day if stage in ("accepted", "replied") else day + timedelta(days=i)).isoformat(),
         "note": "", "connection_note": "", "referral": "", "li_kind": "", "li_quote": "", "li_last": "", "strength": 0,
         "their_text": "", "their_on": "", "job_ref": "", "history": [{"on": (day - timedelta(days=5 - i % 5)).isoformat(), "what": "added"}]}
    p.update(extra)
    people.append(p)
people[4]["referral"] = "offered"
(target / "people.json").write_text(json.dumps({"schema_version": 1, "meta": {}, "excluded": [], "people": people,
                                                  "network": {}}, indent=2))

# ---------------------------------------------------------------- jobs found on career pages
JOBS = [
    ("Northwind", "Data Analyst", "Mumbai", "match", ["Experience: 0-2 years", "Skills: SQL, Power BI, Excel", "Full time"]),
    ("Hooli", "Associate Data Analyst", "Pune", "match", ["Experience: freshers welcome", "Skills: Python, SQL, Tableau"]),
    ("Globex", "MIS Executive", "Mumbai", "match", ["Experience: up to 1 year", "Skills: Excel, MIS, Reporting"]),
    ("Stark Industries", "Business Analyst", "Pune", "check", ["Experience not stated", "Skills: SQL, Dashboards"]),
    ("Contoso Labs", "Reporting Analyst", "Mumbai", "check", ["Short description, read the posting"]),
]
jobs = {}
for i, (co, title, city, verdict, reasons) in enumerate(JOBS):
    seen = (day - timedelta(days=i)).isoformat()
    jobs[f"demo-job-{i}"] = {"company": co, "title": title, "location": f"{city}, India",
                             "url": f"https://careers.{co.lower().replace(' ', '-')}.example/jobs/{1000 + i}",
                             "text": "", "posted": (day - timedelta(days=2 + i)).isoformat(), "first_seen": seen, "last_seen": day.isoformat(),
                             "reasons": reasons, "verdict": verdict, "status": "new" if verdict == "match" else "check", "gone": False}
jobs["demo-job-9"] = dict(jobs["demo-job-0"], company="Initech", title="Junior Data Analyst", status="applied",
                          url="https://careers.initech.example/jobs/1009")
(target / "jobs_store.json").write_text(json.dumps({"meta": {"last_check": now.isoformat(timespec="seconds")}, "jobs": jobs}, indent=2))
(target / "excluded_people.txt").write_text("# One per line: Name - Company\nSam Example - Initech\n")

print(f"Demo data written to {target.resolve()}\nRun:  OUTREACH_DIR={target} python outreach_studio.py")
