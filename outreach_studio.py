#!/usr/bin/env python3
"""
Outreach Studio - review-first Gmail outreach with in-thread follow-ups.
Pure Python (standard library + tkinter). Run:  python3 outreach_studio.py

* Outbox      - review / edit / approve / send first emails (HTML preview, resume attached)
* Follow-ups  - replies INSIDE the original Gmail thread (In-Reply-To / References),
                due dates, max follow-ups, reply + bounce detection through IMAP
* Add contacts- paste Contact(...) code, JSON, or CSV straight into the app
* Sent log    - merges sent_log.json (+ legacy sent_log.csv), sync threads, export
* Today, Inbox, Jobs, LinkedIn, Referrals - see studio_tabs.py

Gmail setup: 2-Step Verification ON, create an App Password.
  Windows PowerShell:  $env:GMAIL_APP_PASSWORD = "xxxx xxxx xxxx xxxx"
  macOS/Linux:         export GMAIL_APP_PASSWORD="xxxx xxxx xxxx xxxx"
(or type it when the app asks; you can let the app remember it in the PC's credential store).
"""

from __future__ import annotations

import ast, collections, csv, difflib, html, imaplib, json, os, queue, random, re, smtplib, ssl
import threading, time, webbrowser
from dataclasses import dataclass, field, fields
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, getaddresses, make_msgid, parsedate_to_datetime
from pathlib import Path
from typing import Any

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk

import vault
from mail_engine import message_text, strip_quoted
from people import DM_FU1, DM_FU2, DM_RECRUITER, company_from_email
from studio_tabs import SmartTabs

APP_NAME = "Outreach Studio"
APP_DIR = Path(os.environ.get("OUTREACH_DIR") or Path(__file__).resolve().parent)
CONTACTS_FILE = APP_DIR / "contacts_store.json"
SETTINGS_FILE = APP_DIR / "settings.json"
LOG_FILE = APP_DIR / "sent_log.json"
DRAFTS_FILE = APP_DIR / "followup_drafts.json"
PREVIEW_DIR = APP_DIR / "email_previews"

try:
    from zoneinfo import ZoneInfo

    IST = ZoneInfo("Asia/Kolkata")
except Exception:  # Windows without tzdata
    IST = timezone(timedelta(hours=5, minutes=30))

# ----------------------------------------------------------------------------- settings
FU1 = (
    "Hi {first},\n\nI am following up on my earlier email{subject_clause} in case it got buried. "
    "{update_line}I remain very interested and would be glad to share anything that helps your review. "
    "If the timing isn't right, or I have reached the wrong person, no problem at all. Thank you for reading."
)
FU2 = (
    "Hi {first},\n\nA brief final note on my earlier email{subject_clause}. {update_line}"
    "If there is anything more I can share, I am happy to do so. If not, thank you for your time, "
    "and I wish you and the team all the best."
)
PLACEHOLDER_EMAIL = "you@gmail.com"
DEFAULT_SETTINGS: dict[str, Any] = {
    "sender_name": "Your Name",
    "sender_email": PLACEHOLDER_EMAIL,
    "mobile": "+00 00000 00000",
    "linkedin": "https://www.linkedin.com/in/your-profile/",
    "resume_path": "resume.pdf",
    "resume_filename": "Resume.pdf",
    "attach_resume_default": True,
    "followup_attach_resume": False,
    "daily_limit": 15,
    "delay_min": 45,
    "delay_max": 90,
    "followup_wait_workdays": 3,
    "followup_gap_workdays": 3,
    "max_followups": 2,
    "allow_unthreaded_fallback": False,
    "followup_template_1": FU1,
    "followup_template_2": FU2,
    "poll_seconds": 30,
    "job_check_hours": 24,
    "weekly_invites": 100,
    "li_template_first": DM_RECRUITER,
    "li_template_fu1": DM_FU1,
    "li_template_fu2": DM_FU2,
}


# ----------------------------------------------------------------------------- helpers
def now() -> datetime:
    return datetime.now(IST)


def today() -> date:
    return now().date()


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace(" ", "T"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=IST)


def parse_day(value: str | None) -> date | None:
    d = parse_dt(value)
    return d.astimezone(IST).date() if d else None


def workdays_between(a: date, b: date) -> int:
    """Weekdays elapsed after day a, up to and including day b."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    tmp.replace(path)


EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
_NORM = str.maketrans(
    {
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2019": "'",
        "\u2018": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u0113": "e",
        "\u00a0": " ",
    }
)


def norm_subject(s: str | None) -> str:
    s = (s or "").translate(_NORM)
    s = re.sub(r"^\s*((re|fwd?)\s*:\s*)+", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip().lower()


def first_name(name: str) -> str:
    name = (name or "").strip()
    if not name or "team" in name.lower():
        return "Team"
    return name.split()[0]


def domain_of(email: str) -> str:
    return email.split("@")[-1].lower() if "@" in email else ""


_MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]


def imap_date(d: date) -> str:
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def split_message(text: str) -> tuple[str, list[str]]:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    if not blocks:
        return "", []
    return blocks[0], blocks[1:]


def parse_recipients(value: str) -> tuple[list[str], list[str]]:
    recipients, invalid = [], []
    seen = set()
    for name, address in getaddresses([value]):
        address = address.strip()
        if not address:
            if name.strip():
                invalid.append(name.strip())
            continue
        if not EMAIL_RE.fullmatch(address):
            invalid.append(address)
            continue
        key = address.casefold()
        if key not in seen:
            recipients.append(address)
            seen.add(key)
    return recipients, invalid


def join_message(greeting: str, paragraphs: list[str]) -> str:
    return "\n\n".join([greeting] + list(paragraphs)).strip()


# ----------------------------------------------------------------------------- contacts
@dataclass
class Contact:
    name: str
    email: str
    subject: str
    greeting: str = ""
    paragraphs: list = field(default_factory=list)
    enabled: bool = True
    address_note: str = ""
    approved: bool = False
    attach_resume: bool | None = None
    added_at: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Contact":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def normalize_contact(raw: dict) -> tuple[dict | None, str]:
    name = str(raw.get("name") or "").strip()
    email = str(raw.get("email") or "").strip().lower()
    subject = str(raw.get("subject") or "").strip()
    paragraphs = raw.get("paragraphs")
    if paragraphs is None and raw.get("body"):
        paragraphs = [
            p.strip()
            for p in re.split(r"\n\s*\n|\s*\|\|\s*", str(raw["body"]))
            if p.strip()
        ]
    if isinstance(paragraphs, str):
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", paragraphs) if p.strip()]
    paragraphs = [str(p).strip() for p in (paragraphs or []) if str(p).strip()]
    if not name:
        return None, "missing name"
    if not EMAIL_RE.match(email):
        return None, f"invalid email '{email}'"
    if not subject:
        return None, "missing subject"
    if not paragraphs:
        return None, "missing paragraphs/body"
    greeting = str(raw.get("greeting") or "").strip() or f"Hi {first_name(name)},"
    c = {
        "name": name,
        "email": email,
        "subject": subject,
        "greeting": greeting,
        "paragraphs": paragraphs,
        "enabled": bool(raw.get("enabled", True)),
        "address_note": str(raw.get("address_note") or ""),
    }
    return c, ""


def _safe_eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_safe_eval(e) for e in node.elts]
    if isinstance(node, ast.Dict):
        return {_safe_eval(k): _safe_eval(v) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _safe_eval(node.left), _safe_eval(node.right)
        if isinstance(a, str) and isinstance(b, str):
            return a + b
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -_safe_eval(node.operand)
    raise ValueError(
        "only plain strings, lists and booleans are supported (no variables or f-strings)"
    )


CONTACT_FIELDS = [
    "name",
    "email",
    "subject",
    "greeting",
    "paragraphs",
    "enabled",
    "address_note",
]


def parse_python_contacts(text: str) -> tuple[list[dict], list[str]]:
    """Find every Contact(...) call in pasted code and read it WITHOUT executing anything."""
    out, errors = [], []
    pos = 0
    while True:
        m = re.search(r"\bContact\s*\(", text[pos:])
        if not m:
            break
        start = pos + m.start()
        line_no = text.count("\n", 0, start) + 1
        end_positions = [i for i in range(start + 1, len(text)) if text[i] == ")"]
        node = None
        for end in end_positions:
            try:
                tree = ast.parse(text[start : end + 1].strip(), mode="eval")
            except SyntaxError:
                continue
            if isinstance(tree.body, ast.Call):
                node, pos = tree.body, end + 1
                break
        if node is None:
            errors.append(
                f"line {line_no}: could not parse Contact(...) - check brackets and quotes"
            )
            pos = start + 8
            continue
        try:
            raw = {}
            for i, arg in enumerate(node.args):
                if i < len(CONTACT_FIELDS):
                    raw[CONTACT_FIELDS[i]] = _safe_eval(arg)
            for kw in node.keywords:
                if kw.arg:
                    raw[kw.arg] = _safe_eval(kw.value)
            c, err = normalize_contact(raw)
            if c:
                out.append(c)
            else:
                errors.append(f"line {line_no}: {raw.get('name', '?')} - {err}")
        except Exception as exc:
            errors.append(f"line {line_no}: {exc}")
    return out, errors


def parse_contacts_text(text: str) -> tuple[list[dict], list[str]]:
    t = (text or "").strip()
    if not t:
        return [], []
    if "Contact(" in t:
        return parse_python_contacts(t)
    if t[0] in "[{":
        try:
            data = json.loads(t)
        except json.JSONDecodeError as exc:
            return [], [f"JSON error: {exc}"]
        if isinstance(data, dict):
            data = data.get("contacts") or [data]
        out, errors = [], []
        for i, raw in enumerate(data, 1):
            c, err = normalize_contact(raw if isinstance(raw, dict) else {})
            if c:
                out.append(c)
            else:
                errors.append(f"item {i}: {err}")
        return out, errors
    # CSV / TSV with header: name,email,subject,greeting,body (body paragraphs split by blank line or ||)
    dialect = csv.excel_tab if t.splitlines()[0].count("\t") >= 2 else csv.excel
    rows = list(csv.DictReader(t.splitlines(), dialect=dialect))
    if not rows or "email" not in {k.lower().strip() for k in rows[0] if k}:
        return [], [
            "Could not recognise the format. Paste Contact(...) code, a JSON list, or CSV with a header row "
            "(name,email,subject,greeting,body)."
        ]
    out, errors = [], []
    for i, row in enumerate(rows, 2):
        raw = {(k or "").lower().strip(): v for k, v in row.items()}
        c, err = normalize_contact(raw)
        if c:
            out.append(c)
        else:
            errors.append(f"row {i}: {err}")
    return out, errors


# ----------------------------------------------------------------------------- stores
class Store:
    """Contacts waiting in / processed by the Outbox (contacts_store.json)."""

    def __init__(self) -> None:
        self.contacts: list[Contact] = []
        self.load()

    def load(self) -> None:
        data = read_json(CONTACTS_FILE, {"contacts": []})
        self.contacts = [Contact.from_dict(d) for d in data.get("contacts", [])]

    def save(self) -> None:
        write_json_atomic(
            CONTACTS_FILE,
            {"schema_version": 1, "contacts": [c.to_dict() for c in self.contacts]},
        )

    def get(self, email: str) -> Contact | None:
        email = email.lower()
        return next((c for c in self.contacts if c.email.lower() == email), None)


class SentLog:
    """sent_log.json (schema 2, kept compatible with the old script) + legacy sent_log.csv."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.entries: dict[str, dict] = {}
        self.imported_from: list[str] = []
        self.load()

    @staticmethod
    def _defaults(e: dict) -> dict:
        e.setdefault("follow_up_status", "not_followed_up")
        e.setdefault("follow_up_at", None)
        e.setdefault("follow_ups", [])
        e.setdefault("replied", False)
        e.setdefault("bounced", False)
        e.setdefault("thread_message_id", None)
        e.setdefault("thread_status", "unchecked")
        e.setdefault("thread_subject", e.get("subject"))
        e.setdefault("company", e.get("company", ""))
        return e

    def _merge(self, raw: Any) -> int:
        added = 0
        if isinstance(raw, list):
            raw = {
                a: {"email": a, "sent_at": None, "sent_date": None}
                for a in raw
                if isinstance(a, str)
            }
        if isinstance(raw, dict) and "sent_emails" in raw:
            raw = raw["sent_emails"]
        for k, v in (raw or {}).items():
            if not isinstance(v, dict):
                continue
            email = str(k).strip().lower()
            if email in self.entries:
                continue
            v = dict(v)
            v["email"] = email
            self.entries[email] = self._defaults(v)
            added += 1
        return added

    def _merge_csv(self, path: Path) -> int:
        added = 0
        for r in csv.DictReader(path.read_text(encoding="utf-8-sig").splitlines()):
            email = (r.get("email") or "").strip().lower()
            if not email or email in self.entries:
                continue
            dt = parse_dt(r.get("sent_at"))
            self.entries[email] = self._defaults(
                {
                    "email": email,
                    "name": r.get("name") or email,
                    "company": r.get("company") or "",
                    "subject": None,
                    "sent_at": dt.isoformat(timespec="seconds") if dt else None,
                    "sent_date": dt.date().isoformat() if dt else None,
                    "timestamp_precision": "second" if dt else "unknown",
                    "source": "legacy_csv",
                }
            )
            added += 1
        return added

    def load(self) -> None:
        with self.lock:
            self.entries, self.imported_from = {}, []
            for name in ("sent_log.json", "sent_log_1.json"):
                p = APP_DIR / name
                if p.exists():
                    n = self._merge(read_json(p, {}))
                    self.imported_from.append(f"{name} ({n})")
            for name in ("sent_log.csv", "sent_log_1.csv"):
                p = APP_DIR / name
                if p.exists():
                    n = self._merge_csv(p)
                    self.imported_from.append(f"{name} (+{n} new)")

    def save(self) -> None:
        with self.lock:
            if LOG_FILE.exists():
                bak = APP_DIR / "sent_log.backup.json"
                if not bak.exists():
                    bak.write_bytes(LOG_FILE.read_bytes())
            write_json_atomic(
                LOG_FILE,
                {
                    "schema_version": 2,
                    "timezone": "Asia/Kolkata",
                    "sent_emails": dict(sorted(self.entries.items())),
                },
            )

    def import_file(self, path: Path) -> int:
        with self.lock:
            n = (
                self._merge_csv(path)
                if path.suffix.lower() == ".csv"
                else self._merge(read_json(path, {}))
            )
            self.save()
            return n

    def reload_json_only(self) -> None:
        """Re-read the JSON log from disk (used right before sending to avoid duplicates)."""
        with self.lock:
            if LOG_FILE.exists():
                for k, v in (read_json(LOG_FILE, {}).get("sent_emails", {})).items():
                    self.entries.setdefault(k.lower(), self._defaults(dict(v)))

    def sent_today(self) -> int:
        n, t = 0, today()
        with self.lock:
            for e in self.entries.values():
                if parse_day(e.get("sent_at")) == t and e.get("sent_at"):
                    n += 1
                n += sum(
                    1
                    for f in e.get("follow_ups", [])
                    if parse_day(f.get("sent_at")) == t
                )
                n += sum(
                    1
                    for r in e.get("thread_replies", [])
                    if parse_day(r.get("sent_at")) == t
                )
        return n

    def record_first(self, c: Contact, subject: str, mid: str) -> None:
        with self.lock:
            t = now()
            self.entries[c.email.lower()] = self._defaults(
                {
                    "email": c.email.lower(),
                    "name": c.name,
                    "subject": subject,
                    "company": domain_of(c.email),
                    "sent_at": t.isoformat(timespec="seconds"),
                    "sent_date": t.date().isoformat(),
                    "timestamp_precision": "second",
                    "sent_message_id_hint": mid,
                }
            )
            self.save()

    def record_follow(self, email: str, subject: str, body: str) -> None:
        with self.lock:
            e = self.entries[email.lower()]
            t = now()
            e.setdefault("follow_ups", []).append(
                {
                    "sent_at": t.isoformat(timespec="seconds"),
                    "subject": subject,
                    "preview": body[:160],
                }
            )
            e["follow_up_status"] = "followed_up"
            e["follow_up_at"] = t.isoformat(timespec="seconds")
            self.save()

    def record_thread_reply(self, email: str, subject: str, body: str) -> None:
        with self.lock:
            e = self.entries[email.lower()]
            t = now()
            e.setdefault("thread_replies", []).append(
                {
                    "sent_at": t.isoformat(timespec="seconds"),
                    "subject": subject,
                    "preview": body[:160],
                }
            )
            self.save()


def render_followup(S: dict, e: dict, stage: int, update: str = "") -> str:
    tpl = S["followup_template_1"] if stage <= 1 else S["followup_template_2"]
    upd = update.strip()
    subj = e.get("thread_subject") or e.get("subject") or ""
    return tpl.format(
        first=first_name(e.get("name", "")),
        subject=subj or "my earlier email",
        subject_clause=f' ("{subj}")' if subj else "",
        company=e.get("company") or domain_of(e["email"]),
        update_line=(upd + " ") if upd else "",
    )


# ----------------------------------------------------------------------------- follow-up logic
def followup_state(e: dict, S: dict, on: date | None = None) -> tuple[str, int, int]:
    """-> (state, workdays_waiting, stage_to_send). states: due, waiting, replied, bounced, done"""
    on = on or today()
    n = len(e.get("follow_ups", []))
    last = (
        parse_day(e["follow_ups"][-1]["sent_at"])
        if n
        else (parse_day(e.get("sent_at")) or parse_day(e.get("sent_date")))
    )
    wd = workdays_between(last, on) if last else 0
    if e.get("bounced"):
        return "bounced", wd, n + 1
    if e.get("replied"):
        return "replied", wd, n + 1
    if e.get("stop_reason") or n >= int(S["max_followups"]):
        return "done", wd, n + 1
    if (e.get("back_on") or "") > on.isoformat():  # out of office: wait until they are back
        return "waiting", wd, n + 1
    need = int(S["followup_wait_workdays"] if n == 0 else S["followup_gap_workdays"])
    return ("due" if last and wd >= need else "waiting"), wd, n + 1


# ----------------------------------------------------------------------------- IMAP (thread lookup, replies, bounces)
def pick_original(
    cands: list[tuple], subject: str | None, sent_date: date | None
) -> tuple[str, str, str] | None:
    """cands: (datetime|None, subject, message_id). -> (message_id, subject, how)"""

    def day(dt):
        return (
            dt.astimezone(IST).date()
            if dt and dt.tzinfo
            else (dt.date() if dt else None)
        )

    def early(items):
        return sorted(
            items,
            key=lambda c: (c[1] is None, c[1] or datetime.max.replace(tzinfo=IST)),
        )[0]

    target = norm_subject(subject)
    scored = [
        (
            (
                1.0
                if (target and norm_subject(s) == target)
                else (
                    difflib.SequenceMatcher(None, norm_subject(s), target).ratio()
                    if target
                    else 0.0
                )
            ),
            dt,
            s,
            mid,
        )
        for dt, s, mid in cands
    ]
    exact = [c for c in scored if c[0] == 1.0]
    if exact:
        b = early(exact)
        return b[3], b[2], "exact"
    fuzzy = [c for c in scored if c[0] >= 0.80]
    if fuzzy:
        b = sorted(fuzzy, key=lambda c: (-c[0], c[1] is None))[0]
        return b[3], b[2], "fuzzy"
    if sent_date:
        win = [
            c
            for c in scored
            if c[1] and day(c[1]) and abs((day(c[1]) - sent_date).days) <= 2
        ]
        if win:
            b = early(win)
            return b[3], b[2], "by_date"
    return None


class Mailbox:
    def __init__(self, email: str, password: str) -> None:
        self.email, self.password, self.m = email, password, None
        self._sent_folder = None

    def __enter__(self) -> "Mailbox":
        self.m = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=40)
        self.m.login(self.email, self.password)
        return self

    def __exit__(self, *a) -> None:
        try:
            self.m.logout()
        except Exception:
            pass

    def sent_folder(self) -> str:
        if self._sent_folder:
            return self._sent_folder
        typ, data = self.m.list()
        for line in data or []:
            s = line.decode(errors="ignore") if isinstance(line, bytes) else str(line)
            if "\\Sent" in s:
                mm = re.search(r'"([^"]+)"\s*$', s) or re.search(r"(\S+)\s*$", s)
                if mm:
                    self._sent_folder = mm.group(1)
                    return self._sent_folder
        self._sent_folder = "[Gmail]/Sent Mail"
        return self._sent_folder

    def _select(self, folder: str) -> None:
        typ, _ = self.m.select(f'"{folder}"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f"Cannot open folder {folder}")

    def _search(self, *criteria: str) -> list[bytes]:
        typ, data = self.m.search(None, *criteria)
        return data[0].split() if typ == "OK" and data and data[0] else []

    def _headers(self, ids: list[bytes], fields_: str) -> list:
        out = []
        for i in range(0, len(ids), 40):
            chunk = b",".join(ids[i : i + 40]).decode()
            typ, data = self.m.fetch(chunk, f"(BODY.PEEK[HEADER.FIELDS ({fields_})])")
            for part in data or []:
                if isinstance(part, tuple):
                    out.append(BytesParser(policy=policy.default).parsebytes(part[1]))
        return out

    def find_original(self, to_email: str, subject: str | None, sent_date: date | None):
        self._select(self.sent_folder())
        cands = []
        for h in self._headers(
            self._search("TO", f'"{to_email}"'), "SUBJECT MESSAGE-ID DATE IN-REPLY-TO"
        ):
            mid = str(h.get("Message-ID", "")).strip()
            if not mid or h.get("In-Reply-To"):
                continue
            try:
                dt = parsedate_to_datetime(str(h.get("Date")))
            except Exception:
                dt = None
            cands.append((dt, str(h.get("Subject", "")), mid))
        return pick_original(cands, subject, sent_date)

    def reply_since(
        self,
        from_email: str,
        since: date,
        thread_message_id: str | None = None,
        thread_subject: str | None = None,
    ) -> dict | None:
        self._select("INBOX")
        wanted = (from_email or "").strip().lower()
        domain = domain_of(wanted)
        public_domains = {
            "gmail.com",
            "googlemail.com",
            "yahoo.com",
            "yahoo.in",
            "outlook.com",
            "hotmail.com",
            "icloud.com",
            "rediffmail.com",
            "proton.me",
            "protonmail.com",
        }
        since_s = imap_date(since - timedelta(days=1))  # 1 day of timezone slack
        ids = self._search("FROM", f'"{wanted}"', "SINCE", since_s)
        if domain and domain not in public_domains:
            # same-company fallback: a colleague (or another address) may have replied
            for i in self._search("FROM", f'"@{domain}"', "SINCE", since_s):
                if i not in ids:
                    ids.append(i)
        hs = self._headers(
            ids,
            "SUBJECT DATE AUTO-SUBMITTED FROM REPLY-TO TO CC MESSAGE-ID "
            "IN-REPLY-TO REFERENCES",
        )

        def addresses(h, name: str) -> list[str]:
            header = h.get(name)
            return [
                a.addr_spec for a in getattr(header, "addresses", ()) if a.addr_spec
            ]

        root_id = str(thread_message_id or "").strip()
        target = norm_subject(thread_subject or "")
        for h in reversed(hs):
            subj = str(h.get("Subject", ""))
            auto = str(h.get("Auto-Submitted", "no")).strip().lower()
            if auto not in ("", "no") or re.search(
                r"automatic reply|auto[- ]?reply|out of office|autoresponse",
                subj.lower(),
            ):
                continue
            from_addrs = addresses(h, "From")
            is_exact = wanted in {a.lower() for a in from_addrs}
            references = " ".join(
                str(h.get(n, "")).strip()
                for n in ("In-Reply-To", "References")
                if h.get(n)
            )
            related = bool(
                (root_id and root_id in references)
                or (
                    target
                    and (norm_subject(subj) == target or target in norm_subject(subj))
                )
            )
            # exact sender after we emailed = a reply; other same-domain senders
            # only count if they clearly belong to this thread
            if not is_exact and not related:
                continue
            return {
                "date": str(h.get("Date", "")),
                "subject": subj,
                "message_id": str(h.get("Message-ID", "")).strip(),
                "in_reply_to": str(h.get("In-Reply-To", "")).strip(),
                "references": str(h.get("References", "")).strip(),
                "from": from_addrs,
                "reply_to": addresses(h, "Reply-To"),
                "to": addresses(h, "To"),
                "cc": addresses(h, "Cc"),
            }
        return None

    def all_mail_folder(self) -> str:
        typ, data = self.m.list()
        for line in data or []:
            s = line.decode(errors="ignore") if isinstance(line, bytes) else str(line)
            if "\\All" in s:
                mm = re.search(r'"([^"]+)"\s*$', s) or re.search(r"(\S+)\s*$", s)
                if mm:
                    return mm.group(1)
        return "[Gmail]/All Mail"

    def fetch_thread(
        self, address: str, thread_message_id: str | None = None, limit: int = 150
    ) -> list[dict]:
        """Every message in the Gmail thread(s) that involve `address`, oldest first."""
        self._select(self.all_mail_folder())
        address = address.strip().lower()
        ids = self._search("OR", "FROM", f'"{address}"', "TO", f'"{address}"')
        if thread_message_id:
            ids += self._search("HEADER", "Message-ID", f'"{thread_message_id}"')
        thread_ids: list[str] = []
        for i in range(0, len(ids), 40):
            chunk = b",".join(ids[i : i + 40]).decode()
            typ, data = self.m.fetch(chunk, "(X-GM-THRID)")
            for part in data or []:
                raw = part[0] if isinstance(part, tuple) else part
                if isinstance(raw, bytes):
                    for t in re.findall(rb"X-GM-THRID\s+(\d+)", raw):
                        if t.decode() not in thread_ids:
                            thread_ids.append(t.decode())
        found: dict[str, dict] = {}
        me = self.email.lower()
        for tid in thread_ids:
            for mid in self._search("X-GM-THRID", tid):
                if len(found) >= limit:
                    break
                typ, data = self.m.fetch(mid.decode(), "(BODY.PEEK[])")
                for part in data or []:
                    if not isinstance(part, tuple):
                        continue
                    msg = BytesParser(policy=policy.default).parsebytes(part[1])
                    key = str(msg.get("Message-ID", "")).strip() or mid.decode()
                    try:
                        dt = parsedate_to_datetime(str(msg.get("Date")))
                        dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                    except Exception:
                        dt = None
                    senders = [
                        a.addr_spec.lower()
                        for a in getattr(msg.get("From"), "addresses", ())
                    ]
                    try:
                        files = [
                            p.get_filename() or "file" for p in msg.iter_attachments()
                        ]
                    except Exception:
                        files = []
                    found[key] = {
                        "from": str(msg.get("From", "")),
                        "to": str(msg.get("To", "")),
                        "cc": str(msg.get("Cc", "")),
                        "subject": str(msg.get("Subject", "")),
                        "date": dt,
                        "mine": me in senders,
                        "attachments": files,
                        "body": message_text(msg),
                    }
        return sorted(
            found.values(),
            key=lambda m: m["date"].timestamp() if m["date"] else 0,
        )


# ----------------------------------------------------------------------------- message building
def signature_lines(S: dict) -> list[str]:
    return [
        S["sender_name"],
        f"Mobile: {S['mobile']}",
        f"Email: {S['sender_email']}",
        f"LinkedIn: {S['linkedin']}",
    ]


def plain_email(greeting: str, paragraphs: list[str], S: dict) -> str:
    return (
        greeting
        + "\n\n"
        + "\n\n".join(paragraphs)
        + "\n\nRegards,\n"
        + "\n".join(signature_lines(S))
    )


def html_email(greeting: str, paragraphs: list[str], S: dict) -> str:
    ps = "".join(
        f'<p style="margin:0 0 12px;line-height:1.55;color:#252b35;font-size:14px;">{html.escape(p)}</p>'
        for p in paragraphs
    )
    tel = re.sub(r"[^\d+]", "", S["mobile"])
    li = html.escape(S["linkedin"])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#ffffff;font-family:Arial,Helvetica,sans-serif;color:#252b35;">
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="max-width:620px;margin:0 auto;">
<tr><td style="padding:20px 18px;">
<p style="margin:0 0 14px;font-size:14px;line-height:1.55;">{html.escape(greeting)}</p>
{ps}
<p style="margin:19px 0 6px;font-size:14px;line-height:1.55;">Regards,<br><strong>{html.escape(S['sender_name'])}</strong></p>
<table role="presentation" cellpadding="0" cellspacing="0" style="font-size:12px;line-height:1.7;color:#4d596a;">
<tr><td style="padding-right:10px;">Mobile</td><td><a style="color:#254d7a;text-decoration:none;" href="tel:{tel}">{html.escape(S['mobile'])}</a></td></tr>
<tr><td style="padding-right:10px;">Email</td><td><a style="color:#254d7a;text-decoration:none;" href="mailto:{html.escape(S['sender_email'])}">{html.escape(S['sender_email'])}</a></td></tr>
<tr><td style="padding-right:10px;">LinkedIn</td><td><a style="color:#254d7a;text-decoration:underline;" href="{li}">{li.replace('https://www.', '').rstrip('/')}</a></td></tr>
</table>
</td></tr></table></body></html>"""


def resume_file(S: dict) -> Path:
    p = Path(S["resume_path"])
    return p if p.is_absolute() else APP_DIR / p


def build_message(
    S: dict,
    to: str,
    subject: str,
    greeting: str,
    paragraphs: list[str],
    attach: bool,
    thread_id: str | None = None,
    cc: str | None = None,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((S["sender_name"], S["sender_email"]))
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=S["sender_email"].split("@")[-1])
    if thread_id:
        msg["In-Reply-To"] = in_reply_to or thread_id
        msg["References"] = references or thread_id
    msg.set_content(plain_email(greeting, paragraphs, S))
    msg.add_alternative(html_email(greeting, paragraphs, S), subtype="html")
    if attach:
        rp = resume_file(S)
        if not rp.is_file() or rp.stat().st_size == 0:
            raise FileNotFoundError(f"Resume missing or empty: {rp}")
        msg.add_attachment(
            rp.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=S["resume_filename"],
        )
    return msg


def smtp_send(S: dict, password: str, msg: EmailMessage) -> None:
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as s:
        s.ehlo()
        s.starttls(context=ssl.create_default_context())
        s.ehlo()
        s.login(S["sender_email"], password)
        s.send_message(msg)


@dataclass
class Job:
    kind: str  # "first" | "follow" | "reply"
    email: str
    name: str
    subject: str
    greeting: str
    paragraphs: list
    attach: bool
    stage: int = 0
    to_addrs: list[str] = field(default_factory=list)
    cc_addrs: list[str] = field(default_factory=list)


def preflight(
    S: dict, subject: str, greeting: str, paragraphs: list[str], attach: bool
) -> tuple[list[str], list[str]]:
    errors, warnings = [], []
    full = "\n".join([greeting] + paragraphs)
    if not subject.strip():
        errors.append("Subject is empty.")
    if len(full) < 60:
        errors.append("The message looks too short.")
    if re.search(r"\{[^{}\n]*\}|\[[^\[\]\n]*\]", full):
        errors.append("Placeholder-like text remains ({...} or [...]).")
    if attach and not resume_file(S).is_file():
        errors.append(f"Resume file not found: {resume_file(S)}")
    if re.search(r"\battach(ed|ing|ment)?\b|\bresume is\b", full, re.I) and not attach:
        warnings.append("The text mentions an attachment but 'Attach resume' is OFF.")
    if attach and not re.search(r"attach|resume", full, re.I):
        warnings.append("Resume is attached but the text never mentions it.")
    return errors, warnings


# ============================================================================= GUI
P = dict(
    bg="#F3F5FA",
    card="#FFFFFF",
    ink="#1F2937",
    muted="#6B7280",
    accent="#4F46E5",
    accent_d="#4338CA",
    header="#111827",
    ok="#15803D",
    warn="#B45309",
    bad="#B91C1C",
    line="#E5E7EB",
    stripe="#F8FAFC",
    sel="#E0E7FF",
    head2="#EEF2FF",
)

EXAMPLE = """Contact(
    name="Jane Doe",
    email="jane.doe@example.com",
    subject="Application for Data Analyst | Your Name",
    greeting="Hi Jane,",
    paragraphs=[
        "I recently applied for the Data Analyst role at Example Co and wanted to reach out directly.",
        "I am a computer science graduate with an analytics internship behind me, and I work in Python, SQL and Power BI.",
        "I have attached my resume and would be grateful if you could direct my application to the right team.",
    ],
    address_note="Email from the company website.",
),
"""


def _nk(v: Any) -> tuple:
    """Sort key that orders numbers numerically ('9' < '10', '1/2' -> 1) and text case-insensitively."""
    s = str(v).strip()
    m = re.match(r"^(\d+)(?:\s*/\s*\d+)?$", s)
    return (0, int(m.group(1)), "") if m else (1, 0, s.lower())


class ScrollFrame(ttk.Frame):
    """A frame whose content scrolls (mouse wheel + scrollbar) when it is taller than the window."""

    def __init__(self, parent: tk.Misc) -> None:
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg="#FFFFFF", highlightthickness=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, style="Card.TFrame", padding=12)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width)
        )
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.canvas.bind("<Enter>", self._bind)
        self.canvas.bind("<Leave>", self._unbind)

    def _bind(self, _e: Any) -> None:
        self.canvas.bind_all("<MouseWheel>", self._wheel)
        self.canvas.bind_all(
            "<Button-4>", lambda e: self.canvas.yview_scroll(-3, "units")
        )
        self.canvas.bind_all(
            "<Button-5>", lambda e: self.canvas.yview_scroll(3, "units")
        )

    def _unbind(self, _e: Any) -> None:
        for ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.unbind_all(ev)

    def _wheel(self, e: Any) -> None:
        self.canvas.yview_scroll(
            (
                int(-1 * (e.delta / 120))
                if abs(e.delta) >= 120
                else (-1 if e.delta > 0 else 1)
            ),
            "units",
        )


HELP_TEXT = """## What this app does
Outreach Studio sends your job-application emails after YOU review each one, and sends follow-ups and replies inside the original Gmail conversation. Nothing is sent until you approve or confirm it.

## Daily routine
1. Today tab: work down the list. Double-click a row to open it.
2. Inbox tab: answer people. New mail appears by itself; no button needed.
3. LinkedIn tab: Copy text + open profile, paste it on LinkedIn, then click I sent it, next person.
4. Jobs tab: open the jobs marked new and apply. Add contacts you find yourself in Add contacts or LinkedIn > Paste from LinkedIn.
5. Outbox and Follow-ups tabs: review, approve, send. You can keep working while emails go out.

## Inbox tab
Every reply is sorted: call, referral offer, wants resume, shared your profile, no opening, auto-reply, bounce. Auto-replies do not stop follow-ups. Not a real reply corrects a wrong one. Gmail is opened read-only, so nothing there is marked as read.
Check-in reminders: when someone wrote back and you answered, the app works out when to check in. It reads their words: 'on leave till 5th Jan' means a reminder after they are back; 'I will update you by Friday' or 'next week' sets that day; otherwise 4 working days. It shows in Today and pops up a small notice. Waiting on them lists all of these. Remind me in... sets your own date, No more reminders stops it. A new message from them starts it again. After 3 days of your messages without an answer it stops by itself.
Out-of-office replies to follow-ups hold the next follow-up until the person is back.

## Jobs tab
Reads the company career pages in Portals once a day while the app is open, then opens every new job and reads its description. New: in your cities (career_portal_monitor/config.json), full time, posted in the last 30 days, asks for at most 1 year (or 0-2 years / freshers), and uses at least two of your skills. Needs a look: a real posting that does not say the experience or has almost no description. Everything else (senior roles, internships, company service pages, old posts) is left out. Green rows are companies where you already know somebody.

## LinkedIn tab
Paste from LinkedIn: open the chat or profile, Ctrl+A, Ctrl+C, then this button. Name, title, company, role and job ID from your note, and who wrote last are read for you, and the next step is set.
If someone on this list answers by email, they are moved to On hold here, so you only answer them in the Inbox.
Tracks each person: invite, accepted, first message, two follow-ups, closed. The app never logs in to LinkedIn or clicks anything there. Accepted invites and new messages are noticed from LinkedIn's emails to your Gmail. Import LinkedIn data file fills in companies, links and who replied.

## Referrals tab
Everyone who offered, shared your profile, asked for your resume or replied, across email and LinkedIn, strongest first.

## Outbox tab
Left side: the list. Right side: the email editor.
- Status filter: Ready to review / Approved / Disabled / Sent / All.
- Company filter and the search box narrow the list. Click a column heading, or use "Sort by", to sort.
- Select several rows: Ctrl-click, Shift-click, or "Select all shown" (Ctrl+A).
- Approve selected / Unapprove selected / Send selected now / Disable selected / Delete selected work on every selected row.
- Send approved (n): sends everything that is approved.
- Stop: stops after the email currently being sent.
Right side (one person selected): edit subject and text, tick Attach resume, then Save edits, Preview in browser, Approve / Unapprove, Send now, Enable/Disable contact, Delete contact.
The signature (Regards, name, mobile, email, LinkedIn) is added automatically under every email, follow-up, and reply; do not type it yourself.

## Follow-ups tab
Shows sent emails that are eligible for follow-ups. People who replied are excluded from this list.
- State: DUE (time to follow up), WAITING (too soon), APPROVED (draft approved), BOUNCED, DONE (maximum follow-ups reached).
- Days = working days since your last email to that person. F/U = follow-ups sent / maximum.
- Thread: exact / fuzzy / by date = the original email was found in Gmail; "-" = not looked up yet; missing = not found.
- 1. Sync threads: finds each original email in your Gmail Sent folder so the follow-up lands in the same conversation.
- Replies and bounces are picked up automatically. Right before a follow-up goes out, the app looks once more and cancels it if they answered.
- Select all due, Approve selected (due), Unapprove selected, Send selected now, Send approved follow-ups.
Right side: the draft follow-up. "Update" is an optional true sentence (for example, a new project you finished) inserted into the draft; click Regenerate to apply it. They replied (stop follow-ups) marks the person as replied.

## Add contacts tab
Paste Contact(...) code, a JSON list, or CSV (header: name,email,subject,greeting,body). Nothing you paste is ever executed. Parse shows each person as: new, exists (unsent), already sent, emailed before (same person, other address), on your exclude list, or duplicate in paste. Add puts the new ones in the Outbox. "Update existing unsent contacts" overwrites unsent ones with the pasted version.

## Sent log tab
Every email ever sent (from sent_log.json and the older sent_log.csv). Filter, search, sort, Export CSV, Import log file. Select a replied contact and choose Reply in thread. The composer pre-fills the latest reply's subject, To, and Cc; review/edit them, then confirm the recipient list before sending. Mark replied / Clear replied / Mark bounced. "Remove from log" makes an address sendable again; use it rarely.

## Settings tab
Your name, Gmail, phone, LinkedIn, resume path, daily limit, delay between emails, follow-up timing (first follow-up after 3 working days, then every 3, maximum 2), and the two follow-up templates. Save settings applies them immediately.

## Safety rules built in
- Nothing is sent without your approval; a confirmation box appears before sending.
- An address already in the sent log can never be emailed twice as a first email.
- Messages with leftover [brackets] or {placeholders} cannot be approved.
- You are warned if the text mentions an attachment but Attach resume is off.
- The daily limit counts first emails and follow-ups together.
- A follow-up is never sent as a new email unless you switch that on in Settings.

## If something goes wrong
- Test Gmail login (top right) checks sending and thread lookup. It needs a Gmail App Password and IMAP enabled in Gmail settings.
- Resume not found: set the correct path in Settings.
- Thread missing after Sync threads: the original was sent from a different account or deleted.
"""


class App(SmartTabs, tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"{APP_NAME} - review-first outreach")
        self.geometry("1360x830")
        self.minsize(1180, 660)
        self.S = self._load_settings()
        self.store, self.sent = Store(), SentLog()
        self.drafts: dict = read_json(DRAFTS_FILE, {})
        self.password: str | None = vault.get("gmail")
        self.msgq: queue.Queue = queue.Queue()
        self.workers: dict[str, threading.Thread] = {}
        self.stop_flag = threading.Event()
        self.queues = {"send": collections.deque(), "reply": collections.deque()}
        self.queue_lock = threading.Lock()
        self.running: set[str] = set()  # send lanes that are working right now
        self.pending: set[tuple[str, str]] = set()  # (kind, email) queued or being sent
        self.panes: list[tuple[str, Any, float]] = []
        self.init_smart()
        self.parsed: list[dict] = []
        self.sig_labels: list[ttk.Label] = []
        self._style()
        self._header()
        self._activity()
        self._tabs()
        self.first_run()
        self.refresh_all()
        self.log_line(
            f"Loaded {len(self.sent.entries)} sent emails ({', '.join(self.sent.imported_from) or 'no log found'}) "
            f"and {len(self.store.contacts)} outbox contacts.",
            "info",
        )
        self.after(150, self._poll)
        self.after(400, self._set_panes)
        self.after(700, self.start_watcher)
        self.after(5000, self.auto_jobs)
        self.after(20000, self.ping_due)
        self.nb.bind(
            "<<NotebookTabChanged>>", lambda e: self.after(120, self._set_panes)
        )

    def _set_panes(self, *_: Any) -> None:
        """Give each split view a sensible width the first time its tab is shown (hidden tabs report width 1)."""
        done = getattr(self, "_panes_done", set())
        for key, pan, frac in [("o", self.o_pan, 0.40), ("f", self.f_pan, 0.50)] + self.panes:
            w = pan.winfo_width()
            if key not in done and w > 400:
                try:
                    pan.sashpos(0, int(w * frac))
                    done.add(key)
                except tk.TclError:
                    pass
        self._panes_done = done

        # ================================================================== THREAD VIEWER

    def view_thread(self, tree: ttk.Treeview) -> None:
        ids = self.sel_ids(tree)
        if len(ids) != 1 or ids[0] not in self.sent.entries:
            messagebox.showinfo("Select one", "Select exactly one contact first.")
            return
        em = ids[0]
        e = self.sent.entries[em]
        saved = self.cache.conversation(em)
        if saved:  # instant: already on this PC
            self.show_thread_window(
                em,
                e.get("name", em),
                [
                    {
                        "from": f"{m['from_name']} <{m['from_addr']}>",
                        "to": ", ".join(m["headers"]["to"]),
                        "cc": ", ".join(m["headers"]["cc"]),
                        "subject": m["subject"],
                        "date": datetime.fromtimestamp(m["ts"], IST),
                        "mine": m["mine"],
                        "attachments": m["headers"].get("attachments") or [],
                        "body": m["body"],
                    }
                    for m in saved
                ],
            )
            return
        self.start_task(
            self._fetch_thread, em, e.get("name", em), e.get("thread_message_id")
        )

    def _fetch_thread(self, em: str, name: str, tid: str | None) -> None:
        self.post("busy", f"Loading thread with {name}...")
        try:
            with Mailbox(self.S["sender_email"], self.password) as mb:
                msgs = mb.fetch_thread(em, tid)
            self.post("thread", em, name, msgs)
            self.post(
                "done",
                f"Loaded {len(msgs)} message(s) for {name}.",
                "ok" if msgs else "warn",
            )
        except Exception as exc:
            self.post("done", f"Thread load failed: {exc} (is IMAP enabled?)", "bad")

    def show_thread_window(self, em: str, name: str, msgs: list[dict]) -> None:
        win = tk.Toplevel(self)
        win.title(f"Thread with {name} <{em}>")
        win.geometry("880x720")
        win.minsize(600, 400)
        top = ttk.Frame(win, padding=(10, 8))
        top.pack(fill="x")
        hide = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            top, text="Hide quoted text", variable=hide, command=lambda: render()
        ).pack(side="left")
        ttk.Label(top, text=f"{len(msgs)} message(s)").pack(side="left", padx=14)
        body_frame = ttk.Frame(win, padding=(10, 0, 10, 10))
        body_frame.pack(fill="both", expand=True)
        t = self.text_widget(body_frame, 30)
        t.pack(fill="both", expand=True)
        t.tag_configure(
            "me", background="#E0E7FF", font=self.fb, spacing1=14, lmargin1=4
        )
        t.tag_configure(
            "them", background="#DCFCE7", font=self.fb, spacing1=14, lmargin1=4
        )
        t.tag_configure("meta", foreground=P["muted"], font=self.fs, lmargin1=4)
        t.tag_configure("body", spacing1=6, spacing3=6, lmargin1=4, lmargin2=4)

        def stamp(m: dict) -> str:
            return (
                m["date"].astimezone(IST).strftime("%d %b %Y, %H:%M IST")
                if m["date"]
                else "unknown date"
            )

        def render() -> None:
            t.config(state="normal")
            t.delete("1.0", "end")
            if not msgs:
                t.insert("end", "No messages found for this address in Gmail All Mail.")
            for m in msgs:
                who = "YOU" if m["mine"] else "THEM"
                t.insert(
                    "end",
                    f" {who}   {m['from']}   |   {stamp(m)}\n",
                    "me" if m["mine"] else "them",
                )
                meta = (
                    f"To: {m['to']}\n"
                    + (f"Cc: {m['cc']}\n" if m["cc"] else "")
                    + f"Subject: {m['subject']}\n"
                )
                if m["attachments"]:
                    meta += "Attachments: " + ", ".join(m["attachments"]) + "\n"
                t.insert("end", meta, "meta")
                text = strip_quoted(m["body"]) if hide.get() else m["body"]
                t.insert("end", (text or "(no text content)") + "\n", "body")
            t.config(state="disabled")

        def save_txt() -> None:
            p = filedialog.asksaveasfilename(
                parent=win,
                defaultextension=".txt",
                initialfile=re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
                + "_thread.txt",
            )
            if not p:
                return
            with open(p, "w", encoding="utf-8") as f:
                for m in msgs:
                    f.write("=" * 70 + f"\nFrom: {m['from']}\nTo: {m['to']}\n")
                    if m["cc"]:
                        f.write(f"Cc: {m['cc']}\n")
                    f.write(
                        f"Date: {stamp(m)}\nSubject: {m['subject']}\n"
                        + "-" * 70
                        + f"\n{m['body']}\n\n"
                    )
            self.log_line(f"Saved thread to {p}", "ok")

        ttk.Button(top, text="Save as .txt", command=save_txt).pack(side="right")
        render()

    # ------------------------------------------------------------------ settings
    def _load_settings(self) -> dict:
        S = dict(DEFAULT_SETTINGS)
        S.update(read_json(SETTINGS_FILE, {}))
        S.pop("claude_model", None)  # setting from the previous version
        if os.environ.get("GMAIL_ADDRESS"):
            S["sender_email"] = os.environ["GMAIL_ADDRESS"].strip()
        return S

    # ------------------------------------------------------------------ styling / frame
    def _style(self) -> None:
        base = tkfont.nametofont("TkDefaultFont").actual("family")
        self.f = (base, 10)
        self.fb = (base, 10, "bold")
        self.fh = (base, 15, "bold")
        self.fs = (base, 9)
        self.configure(bg=P["bg"])
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", font=self.f, background=P["bg"], foreground=P["ink"])
        s.configure("TFrame", background=P["bg"])
        s.configure("Card.TFrame", background=P["card"])
        s.configure("TLabel", background=P["bg"])
        s.configure("Card.TLabel", background=P["card"])
        s.configure(
            "Muted.TLabel", background=P["card"], foreground=P["muted"], font=self.fs
        )
        s.configure("H.TLabel", background=P["card"], font=(self.fb[0], 12, "bold"))
        s.configure(
            "TButton",
            padding=(12, 6),
            background="#E5E7EB",
            relief="flat",
            borderwidth=0,
        )
        s.map(
            "TButton",
            background=[("active", "#D1D5DB"), ("disabled", "#F3F4F6")],
            foreground=[("disabled", "#9CA3AF")],
        )
        s.configure(
            "Accent.TButton", background=P["accent"], foreground="white", font=self.fb
        )
        s.map(
            "Accent.TButton",
            background=[("active", P["accent_d"]), ("disabled", "#C7D2FE")],
        )
        s.configure("Danger.TButton", background="#FEE2E2", foreground=P["bad"])
        s.map("Danger.TButton", background=[("active", "#FECACA")])
        s.configure(
            "Treeview",
            rowheight=29,
            background="white",
            fieldbackground="white",
            borderwidth=0,
            font=self.f,
        )
        s.configure(
            "Treeview.Heading",
            background=P["head2"],
            font=self.fb,
            padding=6,
            relief="flat",
        )
        s.map(
            "Treeview",
            background=[("selected", P["sel"])],
            foreground=[("selected", P["ink"])],
        )
        s.configure(
            "TNotebook", background=P["bg"], borderwidth=0, tabmargins=(8, 8, 8, 0)
        )
        s.configure(
            "TNotebook.Tab", padding=(7, 9), font=self.fb, background="#E5E7EB"
        )
        s.map(
            "TNotebook.Tab",
            background=[("selected", "white")],
            foreground=[("selected", P["accent"])],
        )
        s.configure("TCheckbutton", background=P["card"])
        s.configure("TEntry", padding=5)
        s.configure("TCombobox", padding=4)

    def _header(self) -> None:
        h = tk.Frame(self, bg=P["header"], height=58)
        h.pack(fill="x")
        tk.Label(
            h, text="Outreach Studio", bg=P["header"], fg="white", font=self.fh
        ).pack(side="left", padx=18, pady=12)
        tk.Label(
            h,
            text="review first, send second",
            bg=P["header"],
            fg="#9CA3AF",
            font=self.fs,
        ).pack(side="left")
        self.busy_lbl = tk.Label(h, text="", bg=P["header"], fg="#FCD34D", font=self.fb)
        self.busy_lbl.pack(side="right", padx=8)
        ttk.Button(h, text="Test Gmail login", command=self.test_login).pack(
            side="right", padx=6, pady=10
        )
        self.today_lbl = tk.Label(h, text="", bg=P["header"], fg="white", font=self.fb)
        self.today_lbl.pack(side="right", padx=14)
        self.acct_lbl = tk.Label(h, text="", bg=P["header"], fg="#9CA3AF", font=self.fs)
        self.acct_lbl.pack(side="right")
        self.watch_lbl = tk.Label(
            h, text="Inbox not connected", bg=P["header"], fg="#FCA5A5", font=self.fb, cursor="hand2"
        )
        self.watch_lbl.pack(side="right", padx=14)
        self.watch_lbl.bind("<Button-1>", lambda e: self.start_watcher())

    def _tabs(self) -> None:
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10, pady=(8, 0))
        self.t_out, self.t_fu, self.t_add, self.t_log, self.t_set, self.t_help = (
            ttk.Frame(self.nb) for _ in range(6)
        )
        self.t_today, self.t_inbox, self.t_jobs, self.t_li, self.t_ref = (
            ttk.Frame(self.nb) for _ in range(5)
        )
        for fr, name in (
            (self.t_today, "  Today  "),
            (self.t_inbox, "  Inbox  "),
            (self.t_jobs, "  Jobs  "),
            (self.t_out, "  Outbox  "),
            (self.t_fu, "  Follow-ups  "),
            (self.t_li, "  LinkedIn  "),
            (self.t_ref, "  Referrals  "),
            (self.t_add, "  Add contacts  "),
            (self.t_log, "  Sent log  "),
            (self.t_set, "  Settings  "),
            (self.t_help, "  Help  "),
        ):
            self.nb.add(fr, text=name)
        self._build_today()
        self._build_inbox()
        self._build_jobs()
        self._build_li()
        self._build_refs()
        self._build_outbox()
        self._build_follow()
        self._build_add()
        self._build_logtab()
        self._build_settings()
        self._build_help()

    def _activity(self) -> None:
        f = ttk.Frame(self)
        f.pack(side="bottom", fill="x", padx=10, pady=8)
        self.act = tk.Text(
            f,
            height=4,
            bg="#0F172A",
            fg="#E5E7EB",
            font=("Courier", 9),
            bd=0,
            state="disabled",
            wrap="word",
        )
        self.act.pack(fill="x")
        for tag, col in (
            ("info", "#93C5FD"),
            ("ok", "#86EFAC"),
            ("bad", "#FCA5A5"),
            ("warn", "#FCD34D"),
        ):
            self.act.tag_configure(tag, foreground=col)

    def log_line(self, text: str, tag: str = "info") -> None:
        self.act.config(state="normal")
        self.act.insert("end", f"{now().strftime('%H:%M:%S')}  {text}\n", tag)
        self.act.see("end")
        self.act.config(state="disabled")

    def card(self, parent: tk.Misc, **kw) -> ttk.Frame:
        f = ttk.Frame(parent, style="Card.TFrame", padding=12)
        f.pack(**kw)
        return f

    def tree(
        self,
        parent,
        cols: list[tuple[str, str, int]],
        mode: str = "browse",
        height: int = 12,
    ) -> ttk.Treeview:
        wrap = ttk.Frame(parent)
        t = ttk.Treeview(
            wrap,
            columns=[c[0] for c in cols],
            show="headings",
            selectmode=mode,
            height=height,
        )
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=t.yview)
        hsb = ttk.Scrollbar(wrap, orient="horizontal", command=t.xview)
        t.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        t.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)
        t.colids = [c[0] for c in cols]
        t.titles = {c[0]: c[1] for c in cols}
        t.sortspec = None
        t.refresh_cb = None
        for cid, title, w in cols:
            t.heading(
                cid, text=title, command=lambda c=cid, tt=t: self.sort_click(tt, c)
            )
            t.column(
                cid,
                width=w,
                minwidth=int(w * (0.6 if cid in ("subject", "name") else 1)),
                anchor="w",
                stretch=(cid in ("subject", "name")),
            )
        for tag, fg in (
            ("sent", P["ok"]),
            ("approved", P["accent"]),
            ("disabled", "#9CA3AF"),
            ("due", P["warn"]),
            ("bad", P["bad"]),
            ("ok", P["ok"]),
            ("muted", P["muted"]),
        ):
            t.tag_configure(tag, foreground=fg)
        t.tag_configure("odd", background=P["stripe"])
        t.bind("<Control-a>", lambda e, tt=t: self.select_all(tt) or "break")
        t.pack = wrap.pack  # the scrollbars travel with the tree when it is packed
        return t

    @staticmethod
    def sel_ids(t: ttk.Treeview) -> list[str]:
        return list(t.selection())

    @staticmethod
    def select_all(t: ttk.Treeview) -> None:
        t.selection_set(t.get_children())

    def sort_click(self, t: ttk.Treeview, col: str) -> None:
        reverse = bool(t.sortspec and t.sortspec[0] == col and not t.sortspec[1])
        t.sortspec = (col, reverse)
        if t.refresh_cb:
            t.refresh_cb()

    def sort_controls(
        self, parent, t: ttk.Treeview, options: dict[str, str | None], refresh
    ) -> ttk.Frame:
        t.refresh_cb = refresh
        f = ttk.Frame(parent)
        var, rev = tk.StringVar(value=next(iter(options))), tk.BooleanVar(value=False)

        def apply(*_: Any) -> None:
            col = options[var.get()]
            t.sortspec = (col, rev.get()) if col else None
            refresh()

        ttk.Label(f, text="Sort by").pack(side="left")
        cb = ttk.Combobox(
            f, textvariable=var, values=list(options), state="readonly", width=16
        )
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", apply)
        ttk.Checkbutton(f, text="Reverse order", variable=rev, command=apply).pack(
            side="left", padx=6
        )
        ttk.Label(f, text="(or click a column heading)", foreground=P["muted"]).pack(
            side="left"
        )
        return f

    def fill_tree(self, t: ttk.Treeview, rows: list[tuple[str, tuple, str]]) -> None:
        if t.sortspec and t.sortspec[0] in t.colids:
            idx = t.colids.index(t.sortspec[0])
            rows = sorted(rows, key=lambda r: _nk(r[1][idx]), reverse=t.sortspec[1])
        shown = (rows, t.sortspec)
        if getattr(t, "shown", None) == shown:
            return  # nothing changed: keep selection, scroll position and typing untouched
        t.shown = (list(rows), t.sortspec)
        for cid in t.colids:
            arrow = (
                (" \u25bc" if t.sortspec[1] else " \u25b2")
                if (t.sortspec and t.sortspec[0] == cid)
                else ""
            )
            t.heading(cid, text=t.titles[cid] + arrow)
        keep = set(t.selection())
        yview = t.yview()
        t.delete(*t.get_children())
        for i, (iid, vals, tag) in enumerate(rows):
            t.insert(
                "",
                "end",
                iid=iid,
                values=vals,
                tags=(tag if isinstance(tag, tuple) else (tag,))
                + ("odd" if i % 2 else "even",),
            )
        again = [i for i in keep if t.exists(i)]
        if again:
            t.selection_set(again)
        t.yview_moveto(yview[0])

    def text_widget(self, parent, height: int) -> tk.Text:
        wrap = ttk.Frame(parent)
        w = tk.Text(
            wrap,
            height=height,
            wrap="word",
            font=self.f,
            bd=1,
            relief="solid",
            highlightthickness=0,
            padx=10,
            pady=8,
            undo=True,
            bg="white",
            fg=P["ink"],
        )
        sb = ttk.Scrollbar(wrap, orient="vertical", command=w.yview)
        w.configure(yscrollcommand=sb.set)
        w.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        w.pack = wrap.pack  # scrollbar travels with the text box
        return w

    def sig_label(self, parent) -> ttk.Label:
        lbl = ttk.Label(
            parent, text="", style="Muted.TLabel", wraplength=640, justify="left"
        )
        self.sig_labels.append(lbl)
        self._update_sig()
        return lbl

    def _update_sig(self) -> None:
        text = (
            "Signature, added automatically to first emails AND follow-ups:  Regards, "
            + "  |  ".join(signature_lines(self.S))
        )
        for l in self.sig_labels:
            l.config(text=text)

    def refresh_all(self) -> None:
        self.acct_lbl.config(text=self.S["sender_email"] + "   ")
        self.today_lbl.config(
            text=f"Today {self.sent.sent_today()}/{self.S['daily_limit']}"
        )
        self.refresh_outbox()
        self.refresh_follow()
        self.refresh_log()
        self.refresh_smart()

    # ------------------------------------------------------------------ worker plumbing
    def post(self, *item: Any) -> None:
        self.msgq.put(item)

    def _poll(self) -> None:
        try:
            while True:
                kind, *rest = self.msgq.get_nowait()
                if kind == "log":
                    self.log_line(*rest)
                elif kind == "refresh":
                    self.refresh_all()
                elif kind == "thread":
                    self.show_thread_window(*rest)
                elif kind == "busy":
                    self.busy_lbl.config(text=rest[0])
                elif kind == "done":
                    self.busy_lbl.config(text="")
                    self.refresh_all()
                    self.log_line(rest[0], rest[1] if len(rest) > 1 else "ok")
                elif kind == "reply_sent":
                    self.reply_sent(*rest)
                else:
                    self.smart_message(kind, rest)
        except queue.Empty:
            pass
        except Exception as exc:  # one bad message must not stop the screen from updating
            self.log_line(f"Screen update problem: {type(exc).__name__}: {exc}", "bad")
        self.after(200, self._poll)

    def is_busy(self, lane: str = "mail") -> bool:
        w = self.workers.get(lane)
        return bool(w and w.is_alive())

    def ensure_password(self) -> bool:
        if self.S["sender_email"].strip().lower() == PLACEHOLDER_EMAIL:
            messagebox.showinfo(
                "Set up your details first",
                "Open the Settings tab, enter your name, Gmail address, phone, "
                "LinkedIn URL and resume path, then click Save settings.",
            )
            self.nb.select(self.t_set)
            return False
        if self.password:
            return True
        pw = simpledialog.askstring(
            "Gmail App Password",
            f"Enter the 16-character App Password for\n{self.S['sender_email']}",
            show="*",
            parent=self,
        )
        if not pw:
            return False
        self.password = pw.replace(" ", "").strip()
        remember = vault.can_remember() and messagebox.askyesno(
            "Remember it?",
            "Remember this App Password in this PC's credential store, so the inbox connects by itself next time?\n\n"
            "Anyone who can use your Windows account could then use it.",
            parent=self,
        )
        vault.put("gmail", self.password, remember)
        return True

    def start_task(self, target, *args, lane: str = "mail", need_password: bool = True) -> bool:
        """Each lane runs on its own: sending, replying, mail lookups, web lookups and job checks never wait for each other."""
        if self.is_busy(lane):
            messagebox.showinfo("Busy", "That is already running. You can keep using the rest of the app.")
            return False
        if need_password and not self.ensure_password():
            return False
        self.workers[lane] = threading.Thread(target=target, args=args, daemon=True)
        self.workers[lane].start()
        return True

    def test_login(self) -> None:
        def run() -> None:
            self.post("busy", "Testing login...")
            try:
                with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as s:
                    s.ehlo()
                    s.starttls(context=ssl.create_default_context())
                    s.ehlo()
                    s.login(self.S["sender_email"], self.password)
                self.post("log", "SMTP login OK (sending works).", "ok")
                with Mailbox(self.S["sender_email"], self.password) as mb:
                    self.post(
                        "log",
                        f"IMAP login OK (thread lookup works). Sent folder: {mb.sent_folder()}",
                        "ok",
                    )
                self.post("done", "Gmail connection verified.", "ok")
            except Exception as exc:
                if isinstance(exc, (smtplib.SMTPAuthenticationError, imaplib.IMAP4.error)):
                    self.password = None
                self.post(
                    "done",
                    f"Login test failed: {exc}. Use an App Password and make sure IMAP is enabled in Gmail settings.",
                    "bad",
                )

        self.start_task(run)

    # ================================================================== OUTBOX
    def _build_outbox(self) -> None:
        pan = ttk.PanedWindow(self.t_out, orient="horizontal")
        pan.pack(fill="both", expand=True, pady=8)
        self.o_pan = pan
        left = ttk.Frame(pan)
        pan.add(left, weight=2)
        r1 = ttk.Frame(left)
        r1.pack(fill="x", pady=(0, 4))
        self.o_filter = tk.StringVar(value="Ready to review")
        cb = ttk.Combobox(
            r1,
            textvariable=self.o_filter,
            state="readonly",
            width=15,
            values=["Ready to review", "Approved", "Disabled", "Sent", "All"],
        )
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_outbox())
        self.o_company = tk.StringVar(value="All companies")
        self.o_company_cb = ttk.Combobox(
            r1,
            textvariable=self.o_company,
            state="readonly",
            width=16,
            values=["All companies"],
        )
        self.o_company_cb.pack(side="left", padx=4)
        self.o_company_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_outbox())
        self.o_search = tk.StringVar()
        self.o_search.trace_add("write", lambda *a: self.refresh_outbox())
        ttk.Entry(r1, textvariable=self.o_search, width=14).pack(side="left", padx=2)
        self.o_count = ttk.Label(r1, text="")
        self.o_count.pack(side="right")
        self.o_tree = self.tree(
            left,
            [
                ("st", "Status", 74),
                ("name", "Name", 140),
                ("dom", "Company", 110),
                ("subject", "Subject", 240),
            ],
            mode="extended",
            height=16,
        )
        sc = self.sort_controls(
            left,
            self.o_tree,
            {
                "Added order": None,
                "Name": "name",
                "Company": "dom",
                "Status": "st",
                "Subject": "subject",
            },
            self.refresh_outbox,
        )
        sc.pack(fill="x", pady=(0, 4))
        self.o_tree.bind("<<TreeviewSelect>>", lambda e: self.show_contact())
        b0 = ttk.Frame(left)
        self.o_send_all = ttk.Button(
            b0,
            text="Send approved (0)",
            style="Accent.TButton",
            command=self.send_approved_first,
        )
        self.o_send_all.pack(side="left")
        ttk.Button(
            b0, text="Stop", style="Danger.TButton", command=self.request_stop
        ).pack(side="left", padx=6)
        b1 = ttk.Frame(left)
        for text, cmd in (
            ("Select all shown", lambda: self.select_all(self.o_tree)),
            ("Approve selected", self.approve_selected_first),
            ("Unapprove selected", self.unapprove_selected_first),
        ):
            ttk.Button(b1, text=text, command=cmd).pack(side="left", padx=(0, 4))
        b2 = ttk.Frame(left)
        ttk.Button(
            b2,
            text="Send selected now",
            style="Accent.TButton",
            command=self.send_selected_first,
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            b2, text="Disable selected", command=self.disable_selected_first
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            b2,
            text="Delete selected",
            style="Danger.TButton",
            command=self.delete_selected_first,
        ).pack(side="left")
        b2.pack(side="bottom", fill="x", pady=(6, 0))
        b1.pack(side="bottom", fill="x", pady=(6, 0))
        b0.pack(side="bottom", fill="x", pady=(8, 0))
        self.o_tree.pack(fill="both", expand=True)

        right = ttk.Frame(pan)
        pan.add(right, weight=3)
        c = self.card(right, fill="both", expand=True, padx=(10, 0))
        self.o_title = ttk.Label(c, text="Select a contact", style="H.TLabel")
        self.o_title.pack(anchor="w")
        self.o_note = ttk.Label(
            c, text="", style="Muted.TLabel", wraplength=620, justify="left"
        )
        self.o_note.pack(anchor="w", pady=(0, 8))
        row = ttk.Frame(c, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="Subject", style="Card.TLabel").pack(side="left")
        self.o_subject = tk.StringVar()
        ttk.Entry(row, textvariable=self.o_subject).pack(
            side="left", fill="x", expand=True, padx=8
        )
        ttk.Label(
            c,
            text="Message (first line = greeting; blank line between paragraphs)",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(10, 3))
        self.o_text = self.text_widget(c, 10)
        sig = self.sig_label(c)
        opts = ttk.Frame(c, style="Card.TFrame")
        self.o_attach = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Attach resume", variable=self.o_attach).pack(
            side="left"
        )
        self.o_state = ttk.Label(opts, text="", style="Card.TLabel", font=self.fb)
        self.o_state.pack(side="right")
        b = ttk.Frame(c, style="Card.TFrame")
        for text, cmd, sty in (
            ("Save edits", self.save_contact, "TButton"),
            ("Preview in browser", self.preview_first, "TButton"),
            ("Approve / Unapprove", self.toggle_approve_first, "TButton"),
            ("Send now", self.send_now_first, "Accent.TButton"),
        ):
            ttk.Button(b, text=text, style=sty, command=cmd).pack(
                side="left", padx=(0, 6)
            )
        b2r = ttk.Frame(c, style="Card.TFrame")
        ttk.Button(
            b2r, text="Enable / Disable contact", command=self.toggle_enabled
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            b2r,
            text="Delete contact",
            style="Danger.TButton",
            command=self.delete_contact,
        ).pack(side="left")
        b2r.pack(side="bottom", fill="x", pady=(6, 0))
        b.pack(side="bottom", fill="x")
        opts.pack(side="bottom", fill="x", pady=6)
        sig.pack(side="bottom", anchor="w", pady=(4, 0))
        self.o_text.pack(fill="both", expand=True)

    def contact_status(self, c: Contact) -> str:
        if c.email.lower() in self.sent.entries:
            return "Sent"
        if not c.enabled:
            return "Disabled"
        return "Approved" if c.approved else "Ready"

    def refresh_outbox(self) -> None:
        doms = sorted({domain_of(c.email) for c in self.store.contacts})
        self.o_company_cb.config(values=["All companies"] + doms)
        if self.o_company.get() not in ["All companies"] + doms:
            self.o_company.set("All companies")
        f, q, comp = (
            self.o_filter.get(),
            self.o_search.get().lower().strip(),
            self.o_company.get(),
        )
        want = {
            "Ready to review": "Ready",
            "Approved": "Approved",
            "Disabled": "Disabled",
            "Sent": "Sent",
        }.get(f)
        rows = []
        for c in self.store.contacts:
            st = self.contact_status(c)
            if want and st != want:
                continue
            if comp != "All companies" and domain_of(c.email) != comp:
                continue
            if q and q not in f"{c.name} {c.email} {c.subject}".lower():
                continue
            rows.append(
                (
                    c.email,
                    (st, c.name, domain_of(c.email), c.subject),
                    st.lower() if st != "Ready" else "muted",
                )
            )
        self.fill_tree(self.o_tree, rows)
        n_app = sum(
            1 for c in self.store.contacts if self.contact_status(c) == "Approved"
        )
        self.o_send_all.config(text=f"Send approved ({n_app})")
        self.o_count.config(text=f"{len(rows)} shown / {len(self.store.contacts)}")
        self.today_lbl.config(
            text=f"Today {self.sent.sent_today()}/{self.S['daily_limit']}"
        )
        if not self.sel_ids(self.o_tree):
            self.show_contact()

    def cur_contact(self) -> Contact | None:
        """The contact on screen. Only exists when exactly one row is selected."""
        ids = self.sel_ids(self.o_tree)
        return self.store.get(ids[0]) if len(ids) == 1 else None

    def _selected_contacts(self) -> list[Contact]:
        return [c for c in (self.store.get(i) for i in self.sel_ids(self.o_tree)) if c]

    def show_contact(self) -> None:
        ids = self.sel_ids(self.o_tree)
        if len(ids) > 1:
            self.o_title.config(text=f"{len(ids)} contacts selected")
            self.o_note.config(
                text="Use the buttons under the list (Approve / Unapprove / Send selected now / Disable / Delete) to act on all of them. "
                "Select a single row to edit its email.",
                foreground=P["muted"],
            )
            self.o_subject.set("")
            self.o_text.delete("1.0", "end")
            self.o_state.config(text="")
            return
        c = self.cur_contact()
        if c and self._typing("o", c.email, self.o_text, self.o_subject.get()):
            return
        if not c:
            self.o_title.config(text="Select a contact")
            self.o_note.config(text="")
            self.o_subject.set("")
            self.o_text.delete("1.0", "end")
            self.o_state.config(text="")
            return
        self.o_title.config(text=f"{c.name}   <{c.email}>")
        warn = bool(
            re.search(
                r"unconfirmed|not independently verified|verify|mismatch|external domain",
                c.address_note,
                re.I,
            )
        )
        self.o_note.config(
            text=("Note: " + c.address_note) if c.address_note else "",
            foreground=P["warn"] if warn else P["muted"],
        )
        self.o_subject.set(c.subject)
        self.o_text.delete("1.0", "end")
        self.o_text.insert("1.0", join_message(c.greeting, c.paragraphs))
        self.o_attach.set(
            self.S["attach_resume_default"]
            if c.attach_resume is None
            else c.attach_resume
        )
        self._loaded("o", c.email, self.o_text, self.o_subject.get())
        st = self.contact_status(c)
        self.o_state.config(
            text=st.upper(),
            foreground={
                "Sent": P["ok"],
                "Approved": P["accent"],
                "Disabled": "#9CA3AF",
            }.get(st, P["muted"]),
        )

    def _loaded(self, key: str, who: str, text: tk.Text, extra: str) -> None:
        self.__dict__.setdefault("_edit", {})[key] = (who, text.get("1.0", "end-1c"), extra)

    def _typing(self, key: str, who: str, text: tk.Text, extra: str) -> bool:
        """True while the same person is open with unsaved edits, so a background refresh must not reload the box."""
        old = self.__dict__.setdefault("_edit", {}).get(key)
        return bool(old and old[0] == who and (text.get("1.0", "end-1c"), extra) != old[1:])

    def save_contact(self, quiet: bool = False) -> bool:
        c = self.cur_contact()
        if not c:
            return False
        greeting, paras = split_message(self.o_text.get("1.0", "end-1c"))
        changed = (greeting, paras, self.o_subject.get().strip()) != (
            c.greeting,
            c.paragraphs,
            c.subject,
        )
        c.greeting, c.paragraphs, c.subject = (
            greeting,
            paras,
            self.o_subject.get().strip(),
        )
        c.attach_resume = self.o_attach.get()
        self._loaded("o", c.email, self.o_text, self.o_subject.get())
        if changed and c.approved:
            c.approved = False
            self.log_line(
                f"{c.name}: edited after approval, approval cleared. Approve again.",
                "warn",
            )
        self.store.save()
        if not quiet:
            self.log_line(f"Saved {c.name}.", "ok")
        self.refresh_outbox()
        return True

    def preview_first(self) -> None:
        c = self.cur_contact()
        if not c:
            return
        greeting, paras = split_message(self.o_text.get("1.0", "end-1c"))
        PREVIEW_DIR.mkdir(exist_ok=True)
        p = PREVIEW_DIR / (
            re.sub(r"[^a-z0-9]+", "_", c.name.lower()).strip("_") + ".html"
        )
        p.write_text(html_email(greeting, paras, self.S), encoding="utf-8")
        webbrowser.open(p.resolve().as_uri())

    def _contact_attach(self, c: Contact) -> bool:
        return (
            self.S["attach_resume_default"]
            if c.attach_resume is None
            else c.attach_resume
        )

    def _check_contact(self, c: Contact) -> bool:
        errs, warns = preflight(
            self.S, c.subject, c.greeting, c.paragraphs, self._contact_attach(c)
        )
        if errs:
            messagebox.showerror(
                "Fix before approving", f"{c.name}:\n- " + "\n- ".join(errs)
            )
            return False
        if warns and not messagebox.askyesno(
            "Check this", f"{c.name}:\n- " + "\n- ".join(warns) + "\n\nContinue anyway?"
        ):
            return False
        return True

    def toggle_approve_first(self) -> None:
        c = self.cur_contact()
        if not c or c.email.lower() in self.sent.entries:
            return
        if not c.approved:
            if not self.save_contact(quiet=True) or not c.enabled:
                if not c.enabled:
                    messagebox.showinfo("Disabled", "Enable this contact first.")
                return
            if not self._check_contact(c):
                return
        c.approved = not c.approved
        self.store.save()
        self.refresh_outbox()
        self.show_contact()

    def toggle_enabled(self) -> None:
        c = self.cur_contact()
        if c:
            c.enabled = not c.enabled
            if not c.enabled:
                c.approved = False
            self.store.save()
            self.refresh_outbox()
            self.show_contact()

    def delete_contact(self) -> None:
        c = self.cur_contact()
        if c and messagebox.askyesno(
            "Delete",
            f"Remove {c.name} from the outbox?\n(Sent history is not affected.)",
        ):
            self.store.contacts.remove(c)
            self.store.save()
            self.refresh_outbox()

    # ---- batch actions on several selected rows
    def _problems(self, c: Contact) -> str:
        if c.email.lower() in self.sent.entries:
            return "already sent"
        if not c.enabled:
            return "disabled"
        errs, warns = preflight(
            self.S, c.subject, c.greeting, c.paragraphs, self._contact_attach(c)
        )
        return (errs + warns)[0] if (errs or warns) else ""

    @staticmethod
    def _skipped_text(skipped: list[str]) -> str:
        return "\n".join(f"  - {s}" for s in skipped[:10]) + (
            f"\n  ... and {len(skipped) - 10} more" if len(skipped) > 10 else ""
        )

    def approve_selected_first(self) -> None:
        ok, skipped = 0, []
        for c in self._selected_contacts():
            p = self._problems(c)
            if p:
                skipped.append(f"{c.name}: {p}")
                continue
            c.approved = True
            ok += 1
        self.store.save()
        self.log_line(
            f"Approved {ok} contact(s); skipped {len(skipped)}.",
            "ok" if not skipped else "warn",
        )
        if skipped:
            messagebox.showinfo(
                "Some were skipped",
                "Not approved (fix these individually):\n"
                + self._skipped_text(skipped),
            )
        self.refresh_outbox()

    def unapprove_selected_first(self) -> None:
        n = 0
        for c in self._selected_contacts():
            if c.approved:
                c.approved = False
                n += 1
        self.store.save()
        self.log_line(f"Removed approval from {n} contact(s).", "info")
        self.refresh_outbox()

    def disable_selected_first(self) -> None:
        n = 0
        for c in self._selected_contacts():
            if c.email.lower() not in self.sent.entries and c.enabled:
                c.enabled = False
                c.approved = False
                n += 1
        self.store.save()
        self.log_line(f"Disabled {n} contact(s).", "info")
        self.refresh_outbox()

    def delete_selected_first(self) -> None:
        sel = self._selected_contacts()
        if sel and messagebox.askyesno(
            "Delete selected",
            f"Remove {len(sel)} contact(s) from the Outbox?\n(Sent history is not affected.)",
        ):
            for c in sel:
                self.store.contacts.remove(c)
            self.store.save()
            self.refresh_outbox()

    def send_selected_first(self) -> None:
        ok, skipped = [], []
        for c in self._selected_contacts():
            p = self._problems(c)
            (skipped.append(f"{c.name}: {p}") if p else ok.append(c))
        if not ok:
            messagebox.showinfo(
                "Nothing to send",
                "No selected contact is ready.\n" + self._skipped_text(skipped),
            )
            return
        room = int(self.S["daily_limit"]) - self.sent.sent_today()
        if room <= 0:
            messagebox.showwarning("Daily limit", "Daily limit reached (see Settings).")
            return
        over = max(0, len(ok) - room)
        ok = ok[:room]
        names = "\n".join(f"  - {c.name} <{c.email}>" for c in ok[:12]) + (
            "\n  ..." if len(ok) > 12 else ""
        )
        extra = (f"\n\nSkipped (need attention): {len(skipped)}" if skipped else "") + (
            f"\nNot sent today (daily limit): {over}" if over else ""
        )
        if messagebox.askyesno(
            "Send selected emails together",
            f"Send {len(ok)} email(s), one every {self.S['delay_min']}-{self.S['delay_max']} s?\n\n{names}{extra}",
        ):
            for c in ok:
                c.approved = True
            self.store.save()
            self.run_jobs([self._job_for(c) for c in ok])

    def _job_for(self, c: Contact) -> Job:
        return Job(
            "first",
            c.email,
            c.name,
            c.subject,
            c.greeting,
            list(c.paragraphs),
            self._contact_attach(c),
        )

    def send_now_first(self) -> None:
        c = self.cur_contact()
        if not c or not self.save_contact(quiet=True):
            return
        if c.email.lower() in self.sent.entries:
            messagebox.showinfo(
                "Already sent", "This address is already in the sent log."
            )
            return
        if not c.enabled:
            messagebox.showinfo("Disabled", "Enable this contact first.")
            return
        if not self._check_contact(c):
            return
        if self.sent.sent_today() >= int(self.S["daily_limit"]):
            messagebox.showwarning("Daily limit", "Daily limit reached (see Settings).")
            return
        if messagebox.askyesno(
            "Send this email?",
            f"To: {c.name} <{c.email}>\nSubject: {c.subject}\n\n{join_message(c.greeting, c.paragraphs)[:600]}\n\nSend now?",
        ):
            self.run_jobs([self._job_for(c)])

    def send_approved_first(self) -> None:
        todo = [c for c in self.store.contacts if self.contact_status(c) == "Approved"]
        if not todo:
            messagebox.showinfo("Nothing approved", "Approve contacts first.")
            return
        room = int(self.S["daily_limit"]) - self.sent.sent_today()
        if room <= 0:
            messagebox.showwarning("Daily limit", "Daily limit reached (see Settings).")
            return
        todo = todo[:room]
        names = "\n".join(f"  - {c.name} <{c.email}>" for c in todo[:15]) + (
            "\n  ..." if len(todo) > 15 else ""
        )
        if messagebox.askyesno(
            "Send approved emails",
            f"Send {len(todo)} approved email(s), one every {self.S['delay_min']}-{self.S['delay_max']} s?\n\n{names}",
        ):
            self.run_jobs([self._job_for(c) for c in todo])

    # ================================================================== FOLLOW-UPS
    def _build_follow(self) -> None:
        pan = ttk.PanedWindow(self.t_fu, orient="horizontal")
        pan.pack(fill="both", expand=True, pady=8)
        self.f_pan = pan
        left = ttk.Frame(pan)
        pan.add(left, weight=5)
        top = ttk.Frame(left)
        top.pack(fill="x", pady=(0, 4))
        self.f_filter = tk.StringVar(value="Due now")
        cb = ttk.Combobox(
            top,
            textvariable=self.f_filter,
            state="readonly",
            width=19,
            values=[
                "Due now",
                "Waiting",
                "Approved drafts",
                "Thread not linked",
                "Never followed up",
                "Bounced / done",
                "All",
            ],
        )
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_follow())
        self.f_company = tk.StringVar(value="All companies")
        self.f_company_cb = ttk.Combobox(
            top,
            textvariable=self.f_company,
            state="readonly",
            width=15,
            values=["All companies"],
        )
        self.f_company_cb.pack(side="left", padx=4)
        self.f_company_cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_follow())
        self.f_search = tk.StringVar()
        self.f_search.trace_add("write", lambda *a: self.refresh_follow())
        ttk.Entry(top, textvariable=self.f_search, width=12).pack(side="left", padx=2)
        self.f_count = ttk.Label(top, text="")
        self.f_count.pack(side="right")
        top2 = ttk.Frame(left)
        top2.pack(fill="x", pady=(0, 4))
        ttk.Button(
            top2, text="1. Sync threads", command=self.sync_threads_clicked
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            top2, text="2. See replies (automatic)", command=self.check_replies_clicked
        ).pack(side="left")
        self.f_tree = self.tree(
            left,
            [
                ("st", "State", 72),
                ("name", "Name", 125),
                ("dom", "Company", 100),
                ("subject", "Original subject", 150),
                ("sent", "Sent", 78),
                ("age", "Days", 40),
                ("fu", "F/U", 40),
                ("thr", "Thread", 60),
            ],
            mode="extended",
            height=14,
        )
        sc = self.sort_controls(
            left,
            self.f_tree,
            {
                "Oldest sent first": None,
                "State": "st",
                "Name": "name",
                "Company": "dom",
                "Sent date": "sent",
                "Days waiting": "age",
                "Follow-ups sent": "fu",
                "Thread": "thr",
            },
            self.refresh_follow,
        )
        sc.pack(fill="x", pady=(0, 4))
        self.f_tree.bind("<<TreeviewSelect>>", lambda e: self.show_follow())
        b0 = ttk.Frame(left)
        self.f_send_all = ttk.Button(
            b0,
            text="Send approved follow-ups (0)",
            style="Accent.TButton",
            command=self.send_approved_follow,
        )
        self.f_send_all.pack(side="left")
        ttk.Button(
            b0, text="Stop", style="Danger.TButton", command=self.request_stop
        ).pack(side="left", padx=6)
        b1 = ttk.Frame(left)
        for text, cmd in (
            ("Select all shown", lambda: self.select_all(self.f_tree)),
            ("Select all due", self.select_all_due),
            ("Approve selected (due)", self.approve_selected_follow),
            ("Unapprove selected", self.unapprove_selected_follow),
        ):
            ttk.Button(b1, text=text, command=cmd).pack(side="left", padx=(0, 4))
        b2 = ttk.Frame(left)
        ttk.Button(
            b2,
            text="Send selected now",
            style="Accent.TButton",
            command=self.send_selected_follow,
        ).pack(side="left", padx=(0, 4))
        ttk.Button(
            b2, text="They replied (selected)", command=self.mark_replied_follow
        ).pack(side="left")
        b2.pack(side="bottom", fill="x", pady=(6, 0))
        b1.pack(side="bottom", fill="x", pady=(6, 0))
        b0.pack(side="bottom", fill="x", pady=(8, 0))
        self.f_tree.pack(fill="both", expand=True)

        right = ttk.Frame(pan)
        pan.add(right, weight=4)
        c = self.card(right, fill="both", expand=True, padx=(10, 0))
        self.f_title = ttk.Label(c, text="Select a sent email", style="H.TLabel")
        self.f_title.pack(anchor="w")
        self.f_info = ttk.Label(
            c, text="", style="Muted.TLabel", wraplength=520, justify="left"
        )
        self.f_info.pack(anchor="w", pady=(0, 6))
        r1 = ttk.Frame(c, style="Card.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, text="Reply subject", style="Card.TLabel").pack(side="left")
        self.f_subject = tk.StringVar()
        ttk.Entry(r1, textvariable=self.f_subject, state="readonly").pack(
            side="left", fill="x", expand=True, padx=8
        )
        r2 = ttk.Frame(c, style="Card.TFrame")
        r2.pack(fill="x", pady=6)
        ttk.Label(r2, text="Update (optional, must be true)", style="Card.TLabel").pack(
            side="left"
        )
        self.f_update = tk.StringVar()
        ttk.Entry(r2, textvariable=self.f_update).pack(
            side="left", fill="x", expand=True, padx=8
        )
        ttk.Button(r2, text="Regenerate", command=self.regen_follow).pack(side="left")
        self.f_text = self.text_widget(c, 8)
        sig = self.sig_label(c)
        opts = ttk.Frame(c, style="Card.TFrame")
        self.f_attach = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Attach resume", variable=self.f_attach).pack(
            side="left"
        )
        self.f_state = ttk.Label(opts, text="", style="Card.TLabel", font=self.fb)
        self.f_state.pack(side="right")
        b = ttk.Frame(c, style="Card.TFrame")
        for text, cmd, sty in (
            ("Save draft", self.save_follow, "TButton"),
            ("Preview", self.preview_follow, "TButton"),
            ("Approve / undo", self.toggle_approve_follow, "TButton"),
            ("Send now", self.send_now_follow, "Accent.TButton"),
        ):
            ttk.Button(b, text=text, style=sty, command=cmd).pack(
                side="left", padx=(0, 6)
            )
        b2r = ttk.Frame(c, style="Card.TFrame")
        ttk.Button(
            b2r, text="They replied (stop follow-ups)", command=self.mark_replied_follow
        ).pack(side="left")
        ttk.Button(
            b2r, text="View thread", command=lambda: self.view_thread(self.f_tree)
        ).pack(side="left", padx=6)
        b2r.pack(side="bottom", fill="x", pady=(6, 0))
        b.pack(side="bottom", fill="x")
        opts.pack(side="bottom", fill="x", pady=6)
        sig.pack(side="bottom", anchor="w", pady=(4, 0))
        self.f_text.pack(fill="both", expand=True)

    def follow_rows(self) -> list[tuple[str, tuple, str, str]]:
        f, q, comp, rows = (
            self.f_filter.get(),
            self.f_search.get().lower().strip(),
            self.f_company.get(),
            [],
        )
        for email, e in sorted(
            list(self.sent.entries.items()),
            key=lambda kv: kv[1].get("sent_at") or kv[1].get("sent_date") or "",
        ):
            state, wd, stage = followup_state(e, self.S)
            if state == "replied":
                continue
            d = self.drafts.get(email, {})
            approved = bool(d.get("approved")) and d.get("stage") == stage
            n = len(e.get("follow_ups", []))
            if f == "Due now" and state != "due":
                continue
            if f == "Waiting" and state != "waiting":
                continue
            if f == "Approved drafts" and not approved:
                continue
            if f == "Thread not linked" and (
                e.get("thread_message_id") or state in ("replied", "bounced")
            ):
                continue
            if f == "Never followed up" and (n > 0 or state in ("replied", "bounced")):
                continue
            if f == "Bounced / done" and state not in ("bounced", "done"):
                continue
            if comp != "All companies" and domain_of(email) != comp:
                continue
            if (
                q
                and q
                not in f"{e.get('name','')} {email} {e.get('subject') or ''}".lower()
            ):
                continue
            label = (
                "APPROVED"
                if approved and state not in ("replied", "bounced")
                else state.upper()
            )
            tag = {
                "due": "due",
                "replied": "ok",
                "bounced": "bad",
                "done": "muted",
                "waiting": "muted",
            }[state]
            if approved and state in ("due", "waiting"):
                tag = "approved"
            thr = {
                "exact": "exact",
                "fuzzy": "fuzzy",
                "by_date": "by date",
                "not_found": "missing",
                "unchecked": "-",
            }.get(e.get("thread_status", "unchecked"), "ok")
            rows.append(
                (
                    email,
                    (
                        label,
                        e.get("name", email),
                        domain_of(email),
                        e.get("thread_subject")
                        or e.get("subject")
                        or "(subject not stored)",
                        (e.get("sent_date") or (e.get("sent_at") or "")[:10]),
                        wd,
                        f"{n}/{self.S['max_followups']}",
                        thr,
                    ),
                    tag,
                    state,
                )
            )
        return rows

    def refresh_follow(self) -> None:
        doms = sorted({domain_of(em) for em in self.sent.entries})
        self.f_company_cb.config(values=["All companies"] + doms)
        if self.f_company.get() not in ["All companies"] + doms:
            self.f_company.set("All companies")
        rows = self.follow_rows()
        self.fill_tree(self.f_tree, [(a, b, c) for a, b, c, _ in rows])
        due = sum(
            1
            for e in list(self.sent.entries.values())
            if followup_state(e, self.S)[0] == "due"
        )
        n_app = sum(
            1
            for em, e in list(self.sent.entries.items())
            if self.drafts.get(em, {}).get("approved")
            and self.drafts[em].get("stage") == followup_state(e, self.S)[2]
            and followup_state(e, self.S)[0] not in ("replied", "bounced", "done")
        )
        self.f_send_all.config(text=f"Send approved follow-ups ({n_app})")
        self.f_count.config(text=f"{len(rows)} shown | {due} due")
        if not self.sel_ids(self.f_tree):
            self.show_follow()

    def cur_follow(self) -> tuple[str, dict] | None:
        ids = self.sel_ids(self.f_tree)
        return (
            (ids[0], self.sent.entries[ids[0]])
            if len(ids) == 1 and ids[0] in self.sent.entries
            else None
        )

    def get_draft(self, email: str, e: dict, stage: int) -> dict:
        d = self.drafts.get(email)
        if not d or d.get("stage") != stage:
            d = {
                "stage": stage,
                "update": "",
                "body": render_followup(self.S, e, stage),
                "approved": False,
                "auto": True,
                "attach": bool(self.S["followup_attach_resume"]),
            }
            self.drafts[email] = d
        elif d.get("auto", True) and not d.get("approved"):
            d["body"] = render_followup(
                self.S, e, stage, d.get("update", "")
            )  # unedited draft: keep it fresh
        return d

    def show_follow(self) -> None:
        ids = self.sel_ids(self.f_tree)
        if len(ids) > 1:
            self.f_title.config(text=f"{len(ids)} sent emails selected")
            self.f_info.config(
                text="Use the buttons under the list to approve or send follow-ups for all of them. Select one row to edit its draft."
            )
            self.f_subject.set("")
            self.f_text.delete("1.0", "end")
            self.f_state.config(text="")
            return
        cur = self.cur_follow()
        if not cur:
            self.f_title.config(text="Select a sent email")
            self.f_info.config(text="")
            self.f_subject.set("")
            self.f_text.delete("1.0", "end")
            self.f_state.config(text="")
            return
        email, e = cur
        state, wd, stage = followup_state(e, self.S)
        if self._typing("f", f"{email}#{stage}", self.f_text, self.f_update.get()):
            return
        d = self.get_draft(email, e, stage)
        subj = e.get("thread_subject") or e.get("subject")
        self.f_title.config(text=f"{e.get('name', email)}   <{email}>")
        self.f_info.config(
            text=f"Sent {e.get('sent_at') or e.get('sent_date')}  |  {wd} working day(s) ago  |  follow-up {stage} of {self.S['max_followups']}  |  "
            f"thread: {e.get('thread_status', 'unchecked')}"
            + (
                ""
                if e.get("thread_message_id")
                else " (will be looked up in Gmail when you send)"
            )
        )
        self.f_subject.set(
            ("Re: " + subj) if subj else "(will reuse the original Gmail subject)"
        )
        self.f_update.set(d.get("update", ""))
        self.f_text.delete("1.0", "end")
        self.f_text.insert("1.0", d["body"])
        self._loaded("f", f"{email}#{stage}", self.f_text, self.f_update.get())
        self.f_attach.set(bool(d.get("attach")))
        approved = bool(d.get("approved"))
        self.f_state.config(
            text=("APPROVED" if approved else state.upper()),
            foreground=(
                P["accent"]
                if approved
                else {"due": P["warn"], "replied": P["ok"], "bounced": P["bad"]}.get(
                    state, P["muted"]
                )
            ),
        )

    def save_follow(self, quiet: bool = False) -> bool:
        cur = self.cur_follow()
        if not cur:
            return False
        email, e = cur
        stage = followup_state(e, self.S)[2]
        d = self.get_draft(email, e, stage)
        body = self.f_text.get("1.0", "end-1c").strip()
        if body != d["body"] and d.get("approved"):
            d["approved"] = False
            self.log_line(
                f"{e.get('name')}: edited after approval, approval cleared.", "warn"
            )
        upd = self.f_update.get().strip()
        d.update(
            body=body,
            update=upd,
            attach=self.f_attach.get(),
            auto=(body == render_followup(self.S, e, stage, upd)),
        )
        self._loaded("f", f"{email}#{stage}", self.f_text, self.f_update.get())
        write_json_atomic(DRAFTS_FILE, self.drafts)
        if not quiet:
            self.log_line(f"Saved follow-up draft for {e.get('name')}.", "ok")
        self.refresh_follow()
        return True

    def regen_follow(self) -> None:
        cur = self.cur_follow()
        if not cur:
            return
        email, e = cur
        stage = followup_state(e, self.S)[2]
        d = self.get_draft(email, e, stage)
        d.update(
            body=render_followup(self.S, e, stage, self.f_update.get()),
            update=self.f_update.get().strip(),
            approved=False,
            auto=True,
        )
        write_json_atomic(DRAFTS_FILE, self.drafts)
        self._edit.pop("f", None)
        self.show_follow()

    def preview_follow(self) -> None:
        cur = self.cur_follow()
        if not cur:
            return
        g, ps = split_message(self.f_text.get("1.0", "end-1c"))
        PREVIEW_DIR.mkdir(exist_ok=True)
        p = PREVIEW_DIR / "followup_preview.html"
        p.write_text(html_email(g, ps, self.S), encoding="utf-8")
        webbrowser.open(p.resolve().as_uri())

    def _check_follow(
        self, email: str, e: dict, d: dict, ask_early: bool = True
    ) -> bool:
        state, wd, stage = followup_state(e, self.S)
        if state in ("replied", "bounced", "done"):
            messagebox.showinfo(
                "Not needed",
                f"{e.get('name')}: status is {state.upper()}, no follow-up will be sent.",
            )
            return False
        if (
            state == "waiting"
            and ask_early
            and not messagebox.askyesno(
                "Not due yet",
                f"{e.get('name')} is only {wd} working day(s) since the last email "
                f"(rule: {self.S['followup_wait_workdays'] if stage == 1 else self.S['followup_gap_workdays']}). Continue anyway?",
            )
        ):
            return False
        g, ps = split_message(d["body"])
        errs, warns = preflight(self.S, "Re: x", g, ps, bool(d.get("attach")))
        if errs:
            messagebox.showerror(
                "Fix before approving", f"{e.get('name')}:\n- " + "\n- ".join(errs)
            )
            return False
        if warns and not messagebox.askyesno(
            "Check this",
            f"{e.get('name')}:\n- " + "\n- ".join(warns) + "\n\nContinue anyway?",
        ):
            return False
        return True

    def toggle_approve_follow(self) -> None:
        cur = self.cur_follow()
        if not cur or not self.save_follow(quiet=True):
            return
        email, e = cur
        stage = followup_state(e, self.S)[2]
        d = self.get_draft(email, e, stage)
        if not d.get("approved") and not self._check_follow(email, e, d):
            return
        d["approved"] = not d.get("approved")
        write_json_atomic(DRAFTS_FILE, self.drafts)
        self.refresh_follow()
        self.show_follow()

    def select_all_due(self) -> None:
        ids = [
            em
            for em in self.f_tree.get_children()
            if followup_state(self.sent.entries[em], self.S)[0] == "due"
        ]
        self.f_tree.selection_set(ids)

    def _follow_problem(self, email: str, e: dict, d: dict) -> str:
        g, ps = split_message(d["body"])
        errs, warns = preflight(self.S, "Re: x", g, ps, bool(d.get("attach")))
        return (errs + warns)[0] if (errs or warns) else ""

    def approve_selected_follow(self) -> None:
        n, skipped = 0, []
        for email in self.sel_ids(self.f_tree):
            e = self.sent.entries.get(email)
            if not e:
                continue
            state, _wd, stage = followup_state(e, self.S)
            d = self.get_draft(email, e, stage)
            if state != "due":
                skipped.append(f"{e.get('name')}: {state}")
                continue
            p = self._follow_problem(email, e, d)
            if p:
                skipped.append(f"{e.get('name')}: {p}")
                continue
            d["approved"] = True
            n += 1
        write_json_atomic(DRAFTS_FILE, self.drafts)
        self.log_line(
            f"Approved {n} follow-up(s); skipped {len(skipped)} (only DUE rows are approved in bulk).",
            "ok" if not skipped else "warn",
        )
        if skipped:
            messagebox.showinfo(
                "Some were skipped", "Not approved:\n" + self._skipped_text(skipped)
            )
        self.refresh_follow()

    def unapprove_selected_follow(self) -> None:
        for email in self.sel_ids(self.f_tree):
            if email in self.drafts:
                self.drafts[email]["approved"] = False
        write_json_atomic(DRAFTS_FILE, self.drafts)
        self.refresh_follow()
        self.show_follow()

    def mark_replied_follow(self) -> None:
        for email in self.sel_ids(self.f_tree):
            if email in self.sent.entries:
                self.sent.entries[email]["replied"] = True
        self.sent.save()
        self.refresh_all()

    def _follow_job(self, email: str, e: dict, d: dict, stage: int) -> Job:
        g, ps = split_message(d["body"])
        subj = e.get("thread_subject") or e.get("subject") or ""
        return Job(
            "follow",
            email,
            e.get("name", email),
            ("Re: " + subj) if subj else "",
            g,
            ps,
            bool(d.get("attach")),
            stage,
        )

    def send_now_follow(self) -> None:
        cur = self.cur_follow()
        if not cur or not self.save_follow(quiet=True):
            return
        email, e = cur
        state, wd, stage = followup_state(e, self.S)
        d = self.get_draft(email, e, stage)
        if not self._check_follow(email, e, d):
            return
        if self.sent.sent_today() >= int(self.S["daily_limit"]):
            messagebox.showwarning("Daily limit", "Daily limit reached (see Settings).")
            return
        if messagebox.askyesno(
            "Send follow-up in the original thread?",
            f"To: {e.get('name')} <{email}>\nIn reply to: {e.get('thread_subject') or e.get('subject') or '(found via Gmail)'}\n\n{d['body'][:600]}\n\nSend now?",
        ):
            self.run_jobs([self._follow_job(email, e, d, stage)])

    def send_selected_follow(self) -> None:
        jobs, skipped, early = [], [], []
        for email in self.sel_ids(self.f_tree):
            e = self.sent.entries.get(email)
            if not e:
                continue
            state, wd, stage = followup_state(e, self.S)
            if state in ("replied", "bounced", "done"):
                skipped.append(f"{e.get('name')}: {state}")
                continue
            d = self.get_draft(email, e, stage)
            p = self._follow_problem(email, e, d)
            if p:
                skipped.append(f"{e.get('name')}: {p}")
                continue
            (early if state == "waiting" else jobs).append(
                self._follow_job(email, e, d, stage)
            )
        if early and messagebox.askyesno(
            "Not due yet",
            f"{len(early)} selected follow-up(s) are not due yet. Include them anyway?",
        ):
            jobs += early
        if not jobs:
            messagebox.showinfo(
                "Nothing to send",
                "No selected follow-up is ready.\n" + self._skipped_text(skipped),
            )
            return
        room = int(self.S["daily_limit"]) - self.sent.sent_today()
        if room <= 0:
            messagebox.showwarning("Daily limit", "Daily limit reached (see Settings).")
            return
        over = max(0, len(jobs) - room)
        jobs = jobs[:room]
        names = "\n".join(
            f"  - {j.name} <{j.email}> (follow-up {j.stage})" for j in jobs[:12]
        ) + ("\n  ..." if len(jobs) > 12 else "")
        extra = (f"\n\nSkipped: {len(skipped)}" if skipped else "") + (
            f"\nNot sent today (daily limit): {over}" if over else ""
        )
        if messagebox.askyesno(
            "Send selected follow-ups together",
            f"Send {len(jobs)} follow-up(s) as replies in their original threads, one every {self.S['delay_min']}-{self.S['delay_max']} s?\n\n{names}{extra}",
        ):
            for j in jobs:
                self.drafts[j.email]["approved"] = True
            write_json_atomic(DRAFTS_FILE, self.drafts)
            self.run_jobs(jobs)

    def send_approved_follow(self) -> None:
        jobs = []
        for email, e in list(self.sent.entries.items()):
            state, wd, stage = followup_state(e, self.S)
            d = self.drafts.get(email)
            if (
                d
                and d.get("approved")
                and d.get("stage") == stage
                and state in ("due", "waiting")
            ):
                jobs.append(self._follow_job(email, e, d, stage))
        if not jobs:
            messagebox.showinfo("Nothing approved", "Approve follow-ups first.")
            return
        room = int(self.S["daily_limit"]) - self.sent.sent_today()
        if room <= 0:
            messagebox.showwarning("Daily limit", "Daily limit reached (see Settings).")
            return
        jobs = jobs[:room]
        names = "\n".join(
            f"  - {j.name} <{j.email}> (follow-up {j.stage})" for j in jobs[:15]
        ) + ("\n  ..." if len(jobs) > 15 else "")
        if messagebox.askyesno(
            "Send approved follow-ups",
            f"Send {len(jobs)} follow-up(s) as replies in their original threads, one every "
            f"{self.S['delay_min']}-{self.S['delay_max']} s?\n\n{names}",
        ):
            self.run_jobs(jobs)

    # ================================================================== SEND ENGINE (background thread)
    def request_stop(self) -> None:
        self.stop_flag.set()
        self.log_line(
            "Stop requested - finishing the current email, then stopping.", "warn"
        )

    def run_jobs(self, jobs: list[Job]) -> None:
        """Queue emails. Replies go out at once on their own lane; more can be added while others are being sent."""
        if not jobs or not self.ensure_password():
            return
        lane = "reply" if jobs[0].kind == "reply" else "send"
        with self.queue_lock:
            fresh = [j for j in jobs if (j.kind, j.email.lower()) not in self.pending]
            self.pending |= {(j.kind, j.email.lower()) for j in fresh}
            self.queues[lane].extend(fresh)
            idle = lane not in self.running
            if idle and fresh:
                self.running.add(lane)
                if lane == "send":
                    self.stop_flag.clear()
        if len(fresh) < len(jobs):
            self.log_line(f"{len(jobs) - len(fresh)} already in the queue, not added twice.", "warn")
        if idle and fresh:
            self.workers[lane] = threading.Thread(target=self._run_jobs, args=(lane,), daemon=True)
            self.workers[lane].start()
        elif fresh:
            self.log_line(f"Added {len(fresh)} to the running queue.", "info")

    def _next_job(self, lane: str) -> Job | None:
        with self.queue_lock:
            q = self.queues[lane]
            if lane == "send" and self.stop_flag.is_set():
                for j in q:
                    self.pending.discard((j.kind, j.email.lower()))
                if q:
                    self.post("log", f"Stopped. {len(q)} not sent; they stay approved.", "warn")
                q.clear()
            if q:
                return q.popleft()
            self.running.discard(lane)
            return None

    def _run_jobs(self, lane: str) -> None:
        ok = fail = 0
        mb: Mailbox | None = None
        try:
            while (job := self._next_job(lane)) is not None:
                key = (job.kind, job.email.lower())
                if job.kind != "reply" and self.sent.sent_today() >= int(self.S["daily_limit"]):
                    self.post("log", "Daily limit reached - stopping.", "warn")
                    self.stop_flag.set()
                    with self.queue_lock:
                        self.pending.discard(key)
                    continue
                self.post("busy", f"Sending to {job.name} ({len(self.queues[lane])} waiting)")
                fatal = False
                try:
                    needs_mailbox = job.kind == "follow" or (
                        job.kind == "reply"
                        and not self.sent.entries.get(job.email.lower(), {}).get(
                            "thread_message_id"
                        )
                    )
                    if needs_mailbox and mb is None:
                        mb = Mailbox(self.S["sender_email"], self.password).__enter__()
                    self._execute(job, mb)
                    ok += 1
                    self.post(
                        "log", f"Sent {job.kind} -> {job.name} <{job.email}>", "ok"
                    )
                    if job.kind == "reply":
                        self.post("reply_sent", job.email.lower())
                    self.post("refresh")
                except Exception as exc:
                    fail += 1
                    self.post(
                        "log",
                        f"NOT sent -> {job.email}: {type(exc).__name__}: {exc}",
                        "bad",
                    )
                    if isinstance(exc, (imaplib.IMAP4.abort, OSError)) and mb:
                        mb.__exit__()  # dropped connection: reconnect for the next one
                        mb = None
                    if isinstance(exc, smtplib.SMTPAuthenticationError):
                        self.password = None
                        fatal = True
                finally:
                    with self.queue_lock:
                        self.pending.discard(key)
                if fatal:
                    with self.queue_lock:
                        for j in self.queues[lane]:
                            self.pending.discard((j.kind, j.email.lower()))
                        self.queues[lane].clear()
                    continue
                if lane == "send" and self.queues[lane] and not self.stop_flag.is_set():
                    wait = random.randint(
                        int(self.S["delay_min"]), int(self.S["delay_max"])
                    )
                    for s in range(wait, 0, -1):
                        if self.stop_flag.is_set():
                            break
                        self.post("busy", f"Next email in {s}s ({len(self.queues[lane])} waiting)")
                        time.sleep(1)
        finally:
            with self.queue_lock:
                self.running.discard(lane)
            if mb:
                mb.__exit__()
            self.post(
                "done",
                f"Finished: {ok} sent, {fail} failed.",
                "ok" if not fail else "warn",
            )

    def _execute(self, job: Job, mb: Mailbox | None) -> None:
        email = job.email.lower()
        if job.kind == "first":
            self.sent.reload_json_only()
            if email in self.sent.entries:
                raise RuntimeError("already in the sent log (duplicate protection)")
            msg = build_message(
                self.S, job.email, job.subject, job.greeting, job.paragraphs, job.attach
            )
            smtp_send(self.S, self.password, msg)
            c = self.store.get(email)
            self.sent.record_first(
                c or Contact(job.name, job.email, job.subject),
                job.subject,
                msg["Message-ID"],
            )
            if c:
                c.approved = False
                self.store.save()
            return
        e = self.sent.entries[email]
        if job.kind not in ("follow", "reply"):
            raise RuntimeError(f"unsupported send job kind: {job.kind}")
        if e.get("bounced"):
            raise RuntimeError("marked bounced - skipped")
        if job.kind == "follow" and e.get("replied"):
            raise RuntimeError("marked replied - follow-up skipped")
        if job.kind == "reply" and not e.get("replied"):
            raise RuntimeError("contact is not marked replied - reply skipped")
        if job.kind == "follow":
            if job.stage != followup_state(e, self.S)[2]:
                raise RuntimeError("this follow-up was already sent")
            self._last_look(email, e, mb)
        self._resolve_thread(email, e, mb)
        tid, subj = e.get("thread_message_id"), (
            e.get("thread_subject") or e.get("subject") or ""
        )
        if job.kind == "reply" and not tid:
            raise RuntimeError(
                "original email not found in Gmail Sent folder; cannot reply in-thread"
            )
        if not tid and not self.S["allow_unthreaded_fallback"]:
            raise RuntimeError(
                "original email not found in Gmail Sent folder, so a threaded reply is impossible "
                "(enable the fallback in Settings to send as a new email)"
            )
        subject = (
            job.subject
            if job.kind == "reply"
            else (
                ("Re: " + re.sub(r"^\s*((re|fwd?)\s*:\s*)+", "", subj, flags=re.I))
                if subj
                else "Following up on my earlier email"
            )
        )
        to_header, cc_header = job.email, None
        in_reply_to = references = None
        if job.kind == "reply":
            if not job.to_addrs:
                raise RuntimeError("thread reply has no To recipients")
            to_header = ", ".join(job.to_addrs)
            cc_header = ", ".join(job.cc_addrs) or None
            reply_details = e.get("reply_details") or {}
            in_reply_to = reply_details.get("message_id") or tid
            reference_ids = re.findall(
                r"<[^>]+>",
                " ".join(
                    (
                        str(reply_details.get("references") or ""),
                        str(reply_details.get("in_reply_to") or ""),
                    )
                ),
            )
            for message_id in (tid, in_reply_to):
                if message_id and message_id not in reference_ids:
                    reference_ids.append(message_id)
            references = " ".join(dict.fromkeys(reference_ids))
        msg = build_message(
            self.S,
            to_header,
            subject,
            job.greeting,
            job.paragraphs,
            job.attach,
            thread_id=tid,
            cc=cc_header,
            in_reply_to=in_reply_to,
            references=references,
        )
        smtp_send(self.S, self.password, msg)
        if job.kind == "reply":
            self.sent.record_thread_reply(
                email, subject, plain_email(job.greeting, job.paragraphs, self.S)
            )
            return
        self.sent.record_follow(
            email, subject, plain_email(job.greeting, job.paragraphs, self.S)
        )
        d = self.drafts.get(email)
        if d:
            d["approved"] = False
            write_json_atomic(DRAFTS_FILE, self.drafts)

    def _last_look(self, email: str, e: dict, mb: Mailbox | None) -> None:
        """Right before a follow-up: did they answer in the meantime? Then do not send it."""
        answered = self.cache.has_human_reply(email, float(e.get("reply_cleared_ts") or 0))
        since = parse_day(e.get("sent_at") or e.get("sent_date"))
        if not answered and not self.watcher_fresh() and mb and since and not e.get("reply_cleared_ts"):
            answered = mb.reply_since(
                email, since, e.get("thread_message_id"), e.get("thread_subject") or e.get("subject")
            )
        if answered:
            raise RuntimeError("they have replied - follow-up cancelled, see the Inbox tab")

    def _resolve_thread(self, email: str, e: dict, mb: Mailbox | None) -> None:
        if e.get("thread_message_id") or mb is None:
            return
        res = mb.find_original(
            email, e.get("subject"), parse_day(e.get("sent_at") or e.get("sent_date"))
        )
        with self.sent.lock:
            if res:
                e["thread_message_id"], e["thread_subject"], e["thread_status"] = res
            else:
                e["thread_status"] = "not_found"
            self.sent.save()

    # ------------------------------------------------------------------ IMAP tasks
    def sync_threads_clicked(self) -> None:
        todo = [
            em
            for em, e in list(self.sent.entries.items())
            if not e.get("thread_message_id") and not e.get("replied")
        ]
        if not todo:
            messagebox.showinfo(
                "Up to date", "Every sent email already has its Gmail thread linked."
            )
            return
        self.start_task(self._sync_threads, todo)

    def _sync_threads(self, emails: list[str]) -> None:
        found = miss = 0
        try:
            with Mailbox(self.S["sender_email"], self.password) as mb:
                for i, em in enumerate(emails, 1):
                    self.post("busy", f"Linking threads {i}/{len(emails)}")
                    self._resolve_thread(em, self.sent.entries[em], mb)
                    if self.sent.entries[em].get("thread_message_id"):
                        found += 1
                    else:
                        miss += 1
            self.post(
                "done",
                f"Thread sync: {found} linked, {miss} not found in Gmail Sent.",
                "ok" if not miss else "warn",
            )
        except Exception as exc:
            self.password = (
                None if isinstance(exc, imaplib.IMAP4.error) else self.password
            )
            self.post(
                "done",
                f"Thread sync failed: {exc} (is IMAP enabled in Gmail settings?)",
                "bad",
            )

    def check_replies_clicked(self) -> None:
        """Replies arrive by themselves. This only asks the watcher to look right now."""
        self.start_watcher()
        self.nb.select(self.t_inbox)

    # ================================================================== ADD CONTACTS
    def _build_add(self) -> None:
        c = self.card(self.t_add, fill="both", expand=True, pady=8)
        ttk.Label(c, text="Paste today's contacts", style="H.TLabel").pack(anchor="w")
        ttk.Label(
            c,
            text="Paste Contact(...) code from your script (comments and several contacts are fine - nothing is executed), "
            "a JSON list, or CSV with the header  name,email,subject,greeting,body.",
            style="Muted.TLabel",
            wraplength=1100,
        ).pack(anchor="w", pady=(0, 6))
        self.a_text = self.text_widget(c, 14)
        self.a_text.pack(fill="both", expand=True)
        bar = ttk.Frame(c, style="Card.TFrame")
        bar.pack(fill="x", pady=8)
        ttk.Button(
            bar, text="Parse", style="Accent.TButton", command=self.parse_clicked
        ).pack(side="left")
        self.a_add = ttk.Button(
            bar, text="Add 0 to Outbox", command=self.add_parsed, state="disabled"
        )
        self.a_add.pack(side="left", padx=6)
        self.a_update = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            bar, text="Update existing unsent contacts", variable=self.a_update
        ).pack(side="left", padx=10)
        ttk.Button(
            bar,
            text="Import file (.py / .json / .csv)...",
            command=self.import_contacts_file,
        ).pack(side="right")
        ttk.Button(
            bar,
            text="Insert example",
            command=lambda: (
                self.a_text.delete("1.0", "end"),
                self.a_text.insert("1.0", EXAMPLE),
            ),
        ).pack(side="right", padx=6)
        ttk.Button(
            bar, text="Clear", command=lambda: self.a_text.delete("1.0", "end")
        ).pack(side="right")
        self.a_tree = self.tree(
            c,
            [
                ("st", "Status", 130),
                ("name", "Name", 180),
                ("email", "Email", 260),
                ("subject", "Subject", 520),
            ],
            height=9,
        )
        self.a_tree.pack(fill="both", expand=True)
        self.a_err = ttk.Label(
            c,
            text="",
            style="Card.TLabel",
            foreground=P["bad"],
            wraplength=1100,
            justify="left",
        )
        self.a_err.pack(anchor="w", pady=(6, 0))

    def classify(self, d: dict) -> str:
        em = d["email"].lower()
        if em in self.sent.entries:
            return "already sent"
        if self.store.get(em):
            return "exists (unsent)"
        return self.name_block(d["name"], company_from_email(em)) or "new"

    def parse_clicked(self) -> None:
        self.parsed, errors = parse_contacts_text(self.a_text.get("1.0", "end"))
        self._show_parsed(errors)

    def _show_parsed(self, errors: list[str]) -> None:
        seen, rows = set(), []
        for d in self.parsed:
            st = self.classify(d)
            if d["email"] in seen:
                st = "duplicate in paste"
            seen.add(d["email"])
            d["_status"] = st
            rows.append(
                (
                    d["email"],
                    (st, d["name"], d["email"], d["subject"]),
                    {"new": "ok", "already sent": "muted", "emailed before": "bad", "on your exclude list": "bad"}.get(st, "due"),
                )
            )
        self.fill_tree(self.a_tree, rows)
        n = sum(
            1
            for d in self.parsed
            if d["_status"] == "new"
            or (self.a_update.get() and d["_status"] == "exists (unsent)")
        )
        self.a_add.config(
            text=f"Add {n} to Outbox", state="normal" if n else "disabled"
        )
        self.a_err.config(
            text=("Problems:\n" + "\n".join(errors[:8])) if errors else ""
        )
        self.log_line(
            f"Parsed {len(self.parsed)} contact(s), {len(errors)} problem(s).",
            "info" if not errors else "warn",
        )

    def add_parsed(self) -> None:
        added = upd = 0
        for d in self.parsed:
            st = d.get("_status")
            if st == "new":
                self.store.contacts.append(
                    Contact.from_dict(
                        {**d, "added_at": now().isoformat(timespec="seconds")}
                    )
                )
                added += 1
            elif st == "exists (unsent)" and self.a_update.get():
                c = self.store.get(d["email"])
                (
                    c.name,
                    c.subject,
                    c.greeting,
                    c.paragraphs,
                    c.address_note,
                    c.approved,
                ) = (
                    d["name"],
                    d["subject"],
                    d["greeting"],
                    d["paragraphs"],
                    d["address_note"],
                    False,
                )
                upd += 1
        self.store.save()
        self.parsed = []
        self.fill_tree(self.a_tree, [])
        self.a_add.config(text="Add 0 to Outbox", state="disabled")
        self.log_line(
            f"Added {added} new and updated {upd} contact(s). Review them in the Outbox tab.",
            "ok",
        )
        self.o_filter.set("Ready to review")
        self.refresh_all()
        self.nb.select(self.t_out)

    def import_contacts_file(self) -> None:
        p = filedialog.askopenfilename(
            title="Import contacts",
            filetypes=[("Contact files", "*.py *.json *.csv *.txt"), ("All", "*.*")],
        )
        if not p:
            return
        text = Path(p).read_text(encoding="utf-8", errors="ignore")
        self.a_text.delete("1.0", "end")
        self.a_text.insert("1.0", text if len(text) < 400_000 else text[:400_000])
        self.parse_clicked()

    # ================================================================== SENT LOG
    def _build_logtab(self) -> None:
        c = self.card(self.t_log, fill="both", expand=True, pady=8)
        top = ttk.Frame(c, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 6))
        self.l_summary = ttk.Label(top, text="", style="Card.TLabel", font=self.fb)
        self.l_summary.pack(side="left")
        for text, cmd in (
            ("Export CSV...", self.export_log),
            ("Import log file...", self.import_log),
            ("Open inbox", self.check_replies_clicked),
            ("Sync threads", self.sync_threads_clicked),
        ):
            ttk.Button(top, text=text, command=cmd).pack(side="right", padx=3)
        fr = ttk.Frame(c, style="Card.TFrame")
        fr.pack(fill="x", pady=(0, 6))
        ttk.Label(fr, text="Show", style="Card.TLabel").pack(side="left")
        self.l_filter = tk.StringVar(value="All")
        cb = ttk.Combobox(
            fr,
            textvariable=self.l_filter,
            state="readonly",
            width=18,
            values=[
                "All",
                "Due for follow-up",
                "Waiting",
                "Replied",
                "Bounced",
                "Follow-ups sent",
                "Thread not linked",
            ],
        )
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda e: self.refresh_log())
        ttk.Label(fr, text="Search", style="Card.TLabel").pack(
            side="left", padx=(10, 0)
        )
        self.l_search = tk.StringVar()
        self.l_search.trace_add("write", lambda *a: self.refresh_log())
        ttk.Entry(fr, textvariable=self.l_search, width=24).pack(side="left", padx=6)
        self.l_tree = self.tree(
            c,
            [
                ("name", "Name", 170),
                ("email", "Email", 250),
                ("subject", "Subject", 330),
                ("sent", "Sent", 130),
                ("fu", "Follow-ups", 80),
                ("thr", "Thread", 80),
                ("st", "Status", 90),
            ],
            mode="extended",
            height=16,
        )
        sc = self.sort_controls(
            fr,
            self.l_tree,
            {
                "Newest sent first": "sent",
                "Name": "name",
                "Email": "email",
                "Subject": "subject",
                "Follow-ups": "fu",
                "Status": "st",
            },
            self.refresh_log,
        )
        sc.pack(side="right")
        self.l_tree.sortspec = ("sent", True)
        bar = ttk.Frame(c, style="Card.TFrame")
        bar.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(
            bar, text="Select all shown", command=lambda: self.select_all(self.l_tree)
        ).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Reply in thread", command=self.reply_to_selected).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(
            bar, text="View thread", command=lambda: self.view_thread(self.l_tree)
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            bar, text="Mark replied", command=lambda: self._log_flag("replied", True)
        ).pack(side="left")
        ttk.Button(
            bar, text="Clear replied", command=lambda: self._log_flag("replied", False)
        ).pack(side="left", padx=6)
        ttk.Button(
            bar, text="Mark bounced", command=lambda: self._log_flag("bounced", True)
        ).pack(side="left")
        ttk.Button(
            bar,
            text="Remove from log (allows resending)",
            style="Danger.TButton",
            command=self.remove_log,
        ).pack(side="right")
        self.l_tree.bind("<Double-1>", lambda e: self.view_thread(self.l_tree))
        self.l_tree.pack(fill="both", expand=True)

    def reply_to_selected(self) -> None:
        ids = self.sel_ids(self.l_tree)
        if len(ids) != 1:
            messagebox.showinfo(
                "Select one replied contact",
                "Select exactly one replied contact in the Sent Log.",
            )
            return
        email = ids[0]
        e = self.sent.entries.get(email)
        if not e or not e.get("replied"):
            messagebox.showinfo(
                "Not marked replied",
                "Reply in thread is available for contacts marked as replied.",
            )
            return
        if e.get("bounced"):
            messagebox.showinfo(
                "Bounced address", "A reply cannot be sent to a bounced address."
            )
            return
        reply_details = e.get("reply_details") or {}
        original_subject = e.get("thread_subject") or e.get("subject") or ""
        subject = reply_details.get("subject") or (
            "Re: "
            + re.sub(r"^\s*((re|fwd?)\s*:\s*)+", "", original_subject, flags=re.I)
            if original_subject
            else "Re: your reply"
        )
        to_defaults = (
            reply_details.get("reply_to") or reply_details.get("from") or [email]
        )
        to_defaults = list(dict.fromkeys(to_defaults))
        to_default_keys = {address.casefold() for address in to_defaults}
        sender_email = self.S["sender_email"].casefold()
        cc_defaults = list(
            dict.fromkeys(
                address
                for address in reply_details.get("to", []) + reply_details.get("cc", [])
                if address.casefold() not in to_default_keys
                and address.casefold() != sender_email
            )
        )
        dialog = tk.Toplevel(self)
        dialog.title(f"Reply to {e.get('name', email)}")
        dialog.transient(self)
        dialog.geometry("700x580")
        dialog.minsize(560, 460)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="Choose the recipients. The incoming reply's recipients are prefilled.",
        ).pack(anchor="w", pady=(0, 8))
        subject_var = tk.StringVar(value=subject)
        to_var = tk.StringVar(value=", ".join(to_defaults))
        cc_var = tk.StringVar(value=", ".join(cc_defaults))

        def add_address_row(label: str, variable: tk.StringVar) -> None:
            row = ttk.Frame(frame)
            row.pack(fill="x", pady=(0, 5))
            ttk.Label(row, text=label, width=10).pack(side="left")
            ttk.Entry(row, textvariable=variable).pack(
                side="left", fill="x", expand=True
            )

        add_address_row("To", to_var)
        add_address_row("Cc", cc_var)
        add_address_row("Subject", subject_var)
        mode_label = ttk.Label(frame, style="Muted.TLabel")
        mode_label.pack(anchor="w", pady=(0, 6))

        def update_mode(*_args) -> None:
            to_addresses, _ = parse_recipients(to_var.get())
            cc_addresses, _ = parse_recipients(cc_var.get())
            count = len({a.casefold() for a in to_addresses + cc_addresses})
            if count > 1:
                mode_label.config(text=f"Send mode: Reply all ({count} recipients)")
            elif count == 1:
                mode_label.config(text="Send mode: Reply (1 recipient)")
            else:
                mode_label.config(text="Send mode: add a To recipient")

        to_var.trace_add("write", update_mode)
        cc_var.trace_add("write", update_mode)
        update_mode()
        if not reply_details:
            ttk.Label(
                frame,
                text=(
                    "This reply has not been read from Gmail yet. Check the recipients "
                    "and subject yourself before sending."
                ),
                style="Muted.TLabel",
                wraplength=650,
            ).pack(anchor="w", pady=(0, 6))
        ttk.Label(frame, text="Message (your signature is added automatically):").pack(
            anchor="w"
        )
        text = self.text_widget(frame, 12)
        first = str(e.get("name") or "").strip().split()
        text.insert("1.0", f"Hi {first[0] if first else 'there'},\n\n")
        text.pack(fill="both", expand=True, pady=(4, 8))

        attach_var = tk.BooleanVar(value=bool(self.S["followup_attach_resume"]))
        ttk.Checkbutton(frame, text="Attach resume", variable=attach_var).pack(
            anchor="w", pady=(0, 8)
        )

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="right")

        def send_reply() -> None:
            body = text.get("1.0", "end-1c").strip()
            if not body:
                messagebox.showwarning(
                    "Message is empty", "Write a message before sending.", parent=dialog
                )
                return
            to_addresses, invalid_to = parse_recipients(to_var.get())
            cc_addresses, invalid_cc = parse_recipients(cc_var.get())
            if invalid_to or invalid_cc or not to_addresses:
                invalid = invalid_to + invalid_cc
                detail = (
                    "Invalid address(es): " + ", ".join(invalid)
                    if invalid
                    else "Enter at least one valid To address."
                )
                messagebox.showerror("Check recipients", detail, parent=dialog)
                return
            cc_addresses = [
                address
                for address in cc_addresses
                if address.casefold() not in {to.casefold() for to in to_addresses}
            ]
            chosen_subject = subject_var.get().strip()
            if not chosen_subject:
                messagebox.showerror(
                    "Subject is empty", "Enter a subject before sending.", parent=dialog
                )
                return
            attach = attach_var.get()
            if attach and not resume_file(self.S).is_file():
                messagebox.showerror(
                    "Resume not found",
                    f"Resume file not found:\n{resume_file(self.S)}",
                    parent=dialog,
                )
                return
            mentions_attachment = bool(
                re.search(r"\battach(ed|ing|ment)?\b|\bresume\b", body, re.I)
            )
            if mentions_attachment and not attach:
                if not messagebox.askyesno(
                    "Check this",
                    "Your message mentions an attachment/resume but 'Attach resume' is OFF.\n\nContinue anyway?",
                    parent=dialog,
                ):
                    return
            recipient_summary = (
                f"To: {', '.join(to_addresses)}\n"
                f"Cc: {', '.join(cc_addresses) or '(none)'}\n"
                f"Subject: {chosen_subject}\n"
                f"Resume attached: {'Yes' if attach else 'No'}"
            )
            mode = "Reply all" if len(to_addresses) + len(cc_addresses) > 1 else "Reply"
            if not messagebox.askyesno(
                f"Confirm {mode.lower()}",
                f"Send in the original thread?\n\n{recipient_summary}",
                parent=dialog,
            ):
                return
            greeting, paragraphs = split_message(body)
            job = Job(
                "reply",
                email,
                e.get("name", email),
                chosen_subject,
                greeting,
                paragraphs,
                attach,
                to_addrs=to_addresses,
                cc_addrs=cc_addresses,
            )
            dialog.destroy()
            self.run_jobs([job])

        ttk.Button(
            buttons, text="Send reply", style="Accent.TButton", command=send_reply
        ).pack(side="right", padx=(0, 8))

    def refresh_log(self) -> None:
        f, q, rows = self.l_filter.get(), self.l_search.get().lower().strip(), []
        for em, e in list(self.sent.entries.items()):
            st = followup_state(e, self.S)[0]
            if f == "Due for follow-up" and st != "due":
                continue
            if f == "Waiting" and st != "waiting":
                continue
            if f == "Replied" and st != "replied":
                continue
            if f == "Bounced" and st != "bounced":
                continue
            if f == "Follow-ups sent" and not e.get("follow_ups"):
                continue
            if f == "Thread not linked" and e.get("thread_message_id"):
                continue
            if (
                q
                and q not in f"{e.get('name','')} {em} {e.get('subject') or ''}".lower()
            ):
                continue
            rows.append(
                (
                    em,
                    (
                        e.get("name", em),
                        em,
                        e.get("subject") or "(not stored: legacy log)",
                        (e.get("sent_at") or e.get("sent_date") or "")[:16].replace(
                            "T", " "
                        ),
                        len(e.get("follow_ups", [])),
                        e.get("thread_status", "unchecked"),
                        st.upper(),
                    ),
                    {"replied": "ok", "bounced": "bad", "due": "due"}.get(st, "muted"),
                )
            )
        self.fill_tree(self.l_tree, rows)
        self.l_summary.config(
            text=f"{len(rows)} of {len(self.sent.entries)} sent emails  ({', '.join(self.sent.imported_from)})"
        )

    def _log_flag(self, key: str, val: bool) -> None:
        for em in self.sel_ids(self.l_tree):
            self.sent.entries[em][key] = val
            if key == "replied":
                self.sent.entries[em]["reply_cleared_ts"] = 0 if val else time.time()
        self.sent.save()
        self.refresh_all()

    def remove_log(self) -> None:
        ids = self.sel_ids(self.l_tree)
        if ids and messagebox.askyesno(
            "Remove from log",
            f"Remove {len(ids)} entr{'y' if len(ids) == 1 else 'ies'}? The address(es) could be emailed again.",
        ):
            for em in ids:
                self.sent.entries.pop(em, None)
            self.sent.save()
            self.refresh_all()

    def import_log(self) -> None:
        p = filedialog.askopenfilename(
            title="Import sent log", filetypes=[("Sent logs", "*.json *.csv")]
        )
        if p:
            n = self.sent.import_file(Path(p))
            self.log_line(f"Imported {n} new entries from {Path(p).name}.", "ok")
            self.refresh_all()

    def export_log(self) -> None:
        p = filedialog.asksaveasfilename(
            defaultextension=".csv", initialfile="sent_log_export.csv"
        )
        if not p:
            return
        with open(p, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(
                [
                    "email",
                    "name",
                    "subject",
                    "sent_at",
                    "follow_ups",
                    "replied",
                    "bounced",
                    "thread_status",
                ]
            )
            for em, e in list(self.sent.entries.items()):
                w.writerow(
                    [
                        em,
                        e.get("name"),
                        e.get("subject"),
                        e.get("sent_at") or e.get("sent_date"),
                        len(e.get("follow_ups", [])),
                        e.get("replied"),
                        e.get("bounced"),
                        e.get("thread_status"),
                    ]
                )
        self.log_line(f"Exported log to {p}", "ok")

    # ================================================================== SETTINGS
    def _build_settings(self) -> None:
        sf = ScrollFrame(self.t_set)
        sf.pack(fill="both", expand=True, pady=8)
        c = sf.inner
        self.set_vars: dict[str, tk.Variable] = {}
        grid = ttk.Frame(c, style="Card.TFrame")
        grid.pack(fill="x")
        spec = [
            ("sender_name", "Your name", "s"),
            ("sender_email", "Gmail address", "s"),
            ("mobile", "Mobile", "s"),
            ("linkedin", "LinkedIn URL", "s"),
            ("resume_path", "Resume PDF path", "s"),
            ("resume_filename", "Attachment name", "s"),
            ("daily_limit", "Daily send limit", "i"),
            ("delay_min", "Min delay between emails (s)", "i"),
            ("delay_max", "Max delay between emails (s)", "i"),
            ("followup_wait_workdays", "First follow-up after (working days)", "i"),
            ("followup_gap_workdays", "Gap between follow-ups (working days)", "i"),
            ("max_followups", "Max follow-ups per person", "i"),
            ("poll_seconds", "Look for new mail every (s)", "i"),
            ("job_check_hours", "Check job portals every (h, 0 = off)", "i"),
            ("weekly_invites", "LinkedIn invites per week", "i"),
        ]
        for r, (key, label, kind) in enumerate(spec):
            ttk.Label(grid, text=label, style="Card.TLabel").grid(
                row=r // 2, column=(r % 2) * 2, sticky="w", padx=(0, 10), pady=4
            )
            v: tk.Variable = tk.StringVar(value=str(self.S[key]))
            self.set_vars[key] = v
            ttk.Entry(grid, textvariable=v, width=34).grid(
                row=r // 2, column=(r % 2) * 2 + 1, sticky="w", padx=(0, 30), pady=4
            )
        for key, label in (
            ("attach_resume_default", "Attach resume to first emails by default"),
            ("followup_attach_resume", "Attach resume to follow-ups by default"),
            (
                "allow_unthreaded_fallback",
                "If the original thread can't be found, send follow-up as a NEW email (not recommended)",
            ),
        ):
            v = tk.BooleanVar(value=bool(self.S[key]))
            self.set_vars[key] = v
            ttk.Checkbutton(c, text=label, variable=v).pack(anchor="w", pady=2)
        ttk.Label(
            c,
            text="Follow-up templates  ({first} {subject} {subject_clause} {company} {update_line}). The signature is added automatically.",
            style="H.TLabel",
        ).pack(anchor="w", pady=(12, 4))
        self.tpl1 = self.text_widget(c, 5)
        self.tpl1.pack(fill="x")
        self.tpl1.insert("1.0", self.S["followup_template_1"])
        ttk.Label(c, text="Follow-up 2 (final)", style="Muted.TLabel").pack(
            anchor="w", pady=(8, 2)
        )
        self.tpl2 = self.text_widget(c, 5)
        self.tpl2.pack(fill="x")
        self.tpl2.insert("1.0", self.S["followup_template_2"])
        self.li_tpl: dict[str, tk.Text] = {}
        for key, label in (
            ("li_template_first", "LinkedIn first message  ({first} {role} {company} {about} {sender} {mobile})"),
            ("li_template_fu1", "LinkedIn follow-up 1"),
            ("li_template_fu2", "LinkedIn follow-up 2 (final)"),
        ):
            ttk.Label(c, text=label, style="Muted.TLabel").pack(anchor="w", pady=(8, 2))
            self.li_tpl[key] = self.text_widget(c, 6)
            self.li_tpl[key].pack(fill="x")
            self.li_tpl[key].insert("1.0", self.S[key])
        row = ttk.Frame(c, style="Card.TFrame")
        row.pack(anchor="w", pady=12)
        ttk.Button(
            row, text="Save settings", style="Accent.TButton", command=self.save_settings
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            row, text="Forget saved password", command=self.forget_keys
        ).pack(side="left")

    def forget_keys(self) -> None:
        if messagebox.askyesno("Forget keys", "Remove the Gmail App Password saved on this PC?"):
            for name in (*vault.ENV, "claude", "hunter"):  # also clears keys saved by older versions
                vault.forget(name)
            self.log_line("Saved password and keys removed.", "ok")

    def save_settings(self) -> None:
        S, old_mail = dict(self.S), (self.S["sender_email"], self.S["poll_seconds"])
        for key, v in self.set_vars.items():
            if isinstance(v, tk.BooleanVar):
                S[key] = bool(v.get())
            elif isinstance(DEFAULT_SETTINGS[key], int):
                try:
                    S[key] = max(0, int(v.get()))
                except ValueError:
                    messagebox.showinfo("Settings", f"'{v.get()}' is not a whole number.")
                    return
            else:
                S[key] = v.get().strip()
        S["followup_template_1"], S["followup_template_2"] = (
            self.tpl1.get("1.0", "end-1c").strip(),
            self.tpl2.get("1.0", "end-1c").strip(),
        )
        S.update({k: t.get("1.0", "end-1c").strip() for k, t in self.li_tpl.items()})
        if S["delay_min"] > S["delay_max"]:
            S["delay_min"], S["delay_max"] = S["delay_max"], S["delay_min"]
        self.S = S
        write_json_atomic(SETTINGS_FILE, S)
        self._update_sig()
        self.log_line("Settings saved.", "ok")
        if S["sender_email"] != old_mail[0]:
            self.password = None
        if (S["sender_email"], S["poll_seconds"]) != old_mail:
            self.restart_watcher()
        self.refresh_all()

    # ================================================================== HELP
    def _build_help(self) -> None:
        c = self.card(self.t_help, fill="both", expand=True, pady=8)
        t = self.text_widget(c, 30)
        t.pack(fill="both", expand=True)
        t.tag_configure(
            "h",
            font=(self.fb[0], 12, "bold"),
            foreground=P["accent"],
            spacing1=10,
            spacing3=3,
        )
        for line in HELP_TEXT.strip().splitlines():
            if line.startswith("## "):
                t.insert("end", line[3:] + "\n", "h")
            else:
                t.insert("end", line + "\n")
        t.config(state="disabled")


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
