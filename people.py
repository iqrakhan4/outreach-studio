"""LinkedIn follow-up tracker and the 'who can refer me' finder.

This module never touches linkedin.com. It learns from: your notes, your buttons, chats you copy from LinkedIn,
LinkedIn's notification emails in Gmail, and the data file LinkedIn lets you download.
"""

from __future__ import annotations

import csv
import difflib
import io
import re
import unicodedata
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from mail_engine import classify_text
from smart_dates import when_to_write

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
STAGES = {
    "to_invite": "To invite",
    "invited": "Invite sent",
    "accepted": "Accepted",
    "messaged": "Messaged",
    "replied": "Replied",
    "on_hold": "On hold",
    "closed": "Closed",
}
MAX_FOLLOWUPS = 2
FROM_NOTES = "From your notes."

DM_RECRUITER = (
    "Hi {first},\n\nI recently came across the {role} opening at {company} and wanted to reach out to you about it. "
    "During my internship at HyperVerge, I worked with large-scale onboarding and API datasets using SQL and Python.\n\n"
    "I'd appreciate your guidance on whether my profile could be considered for this opportunity.\n\nRegards,\n{sender}\n{mobile}"
)
DM_FU1 = (
    "Hi {first},\n\nJust following up on my earlier message{about}, in case it got buried. "
    "I'd be grateful if you could consider my profile or guide me toward the right hiring contact.\n\n"
    "Thank you for your time.\n\nRegards,\n{sender}"
)
DM_FU2 = (
    "Hi {first},\n\nI wanted to leave a brief final note{about}. I'm still interested and would appreciate any guidance "
    "if my profile fits the team's needs.\n\nThank you for your time and consideration.\n\nRegards,\n{sender}"
)


# ---------------------------------------------------------------- names and companies
def norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\(.*?\)|,.*$", " ", s)
    s = re.sub(r"\b(mr|mrs|ms|dr|mba|phr|shrm|cp)\b\.?", " ", s)
    return re.sub(r"[^a-z]+", " ", s).strip()


def match_name(name: str, pool: dict[str, Any]) -> Any | None:
    """pool: normalised name -> value. Exact first, then one clear close match. Never guesses between two."""
    n = norm_name(name)
    if not n:
        return None
    if n in pool:
        return pool[n]
    parts = n.split()
    hits = []
    for other, v in pool.items():
        o = other.split()
        if not o or o[0][:1] != parts[0][:1]:
            continue
        if len(parts) > 1 and len(o) > 1 and o[0] == parts[0]:
            a, b = parts[-1], o[-1]
            if (len(a) == 1 or len(b) == 1) and a[0] == b[0]:  # 'Siddiq A' and 'Siddiq Akbar'
                hits.append((0.95, other, v))
                continue
            if set(parts) < set(o) or set(o) < set(parts):  # a middle name is missing on one side
                hits.append((0.94, other, v))
                continue
        r = difflib.SequenceMatcher(None, n, other).ratio()
        if r >= 0.9:
            hits.append((r, other, v))
    hits.sort(key=lambda h: -h[0])
    if not hits or (len(hits) > 1 and hits[0][0] - hits[1][0] < 0.02):
        return None
    return hits[0][2]


_CO_NOISE = {
    "pvt", "private", "ltd", "limited", "llp", "llc", "inc", "corp", "corporation", "co", "company", "plc", "gmbh",
    "india", "the", "group", "technologies", "technology", "solutions", "services", "global", "careers", "software",
}


def norm_company(s: str) -> str:
    words = re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split()
    return " ".join([w for w in words if w not in _CO_NOISE] or words)


def same_company(a: str, b: str) -> bool:
    a, b = norm_company(a), norm_company(b)
    if not a or not b:
        return False
    if a == b or a.replace(" ", "") == b.replace(" ", ""):
        return True
    short, long_ = sorted((a.split(), b.split()), key=len)
    return len("".join(short)) >= 3 and long_[: len(short)] == short


PUBLIC_MAIL = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "outlook.com", "hotmail.com",
               "icloud.com", "rediffmail.com", "proton.me", "protonmail.com"}


def company_from_email(email: str) -> str:
    d = email.split("@")[-1].lower()
    if not d or d in PUBLIC_MAIL:
        return ""
    parts = [p for p in d.split(".") if p not in ("com", "co", "in", "org", "net", "io", "ai", "uk", "us", "global")]
    return (parts[-1] if parts else d).replace("-", " ").title()


# ---------------------------------------------------------------- dates
def add_workdays(d: date, n: int) -> date:
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def next_weekday(today: date, name: str) -> date:
    return today + timedelta(days=(WEEKDAYS.index(name) - today.weekday()) % 7)


def next_day_of_month(today: date, day: int) -> date | None:
    d = today
    for _ in range(62):
        if d.day == day:
            return d
        d += timedelta(days=1)
    return None


def weekday_of(text: str) -> str | None:
    w = re.sub(r"[^a-z]", "", text.lower())
    if len(w) < 5:
        return None
    m = difflib.get_close_matches(w, WEEKDAYS, 1, 0.82)  # accepts typos such as 'Thurday'
    return m[0] if m else None


# ---------------------------------------------------------------- people
def new_person(name: str, **kw: Any) -> dict:
    p = {
        "name": re.sub(r"\s+", " ", name).strip(), "company": "", "position": "", "url": "", "email": "",
        "role": "", "job_location": "", "channel": "LinkedIn", "stage": "messaged", "followups": 0,
        "next_date": "", "note": "", "connection_note": "", "referral": "", "li_kind": "", "li_quote": "",
        "li_last": "", "strength": 0, "their_text": "", "their_on": "", "job_ref": "", "history": [],
    }
    p.update(kw)
    return p


def person_key(p: dict) -> str:
    return norm_name(p["name"]) or "company:" + norm_company(p["company"])


class People:
    """People keyed by normalised name, saved by the app in people.json."""

    def __init__(self, data: dict | None = None) -> None:
        data = data or {}
        self.items: dict[str, dict] = {person_key(p): {**new_person(""), **p} for p in data.get("people", [])}
        self.network: list[dict] = data.get("network", [])
        self.excluded: list[str] = data.get("excluded", [])
        self.meta: dict = data.get("meta", {})

    def to_dict(self) -> dict:
        return {"schema_version": 1, "meta": self.meta, "excluded": self.excluded,
                "people": list(self.items.values()), "network": self.network}

    def find(self, name: str) -> dict | None:
        return match_name(name, self.items)

    def add(self, p: dict) -> tuple[dict, bool]:
        """Add, or fill the gaps of the person already there. Returns (person, was_new)."""
        old = self.find(p["name"]) if p["name"] else self.items.get(person_key(p))
        if old is None:
            self.items[person_key(p)] = p
            return p, True
        for k, v in p.items():
            if v and not old.get(k):
                old[k] = v
        return old, False

    def log(self, p: dict, what: str, on: date) -> None:
        p.setdefault("history", []).append({"on": on.isoformat(), "what": what})

    # -- what is due
    def due(self, today: date) -> list[dict]:
        return [p for p in self.items.values()
                if p["stage"] not in ("closed", "to_invite") and p["next_date"] and p["next_date"] <= today.isoformat()]

    def invites_last_7_days(self, today: date) -> int:
        start, read_on = (today - timedelta(days=6)).isoformat(), self.meta.get("export_on", "")
        clicked = sum(1 for p in self.items.values() for h in p.get("history", [])
                      if h["what"] == "invite sent" and h["on"] >= max(start, read_on))
        return clicked + sum(1 for d in self.meta.get("invite_dates", []) if d >= start)

    @staticmethod
    def next_step(p: dict) -> str:
        s, n = p["stage"], int(p["followups"])
        if s == "to_invite":
            return "Send connection note"
        if s == "invited":
            return "Check if they accepted"
        if s == "accepted":
            return "Send first message"
        if s == "messaged" and p["note"].startswith(FROM_NOTES):
            return "Follow up, read chat first"
        if s == "messaged":
            return f"Send follow-up {n + 1}" + (" (final)" if n + 1 >= MAX_FOLLOWUPS else "") if n < MAX_FOLLOWUPS else "Close, no reply"
        if s == "replied":
            return "Reply to them"
        return "Check in" if s == "on_hold" else ""

    def advance(self, p: dict, today: date, wait: int = 3) -> str:
        """The user did the next step. Record it and plan the following one."""
        s = p["stage"]
        if p["note"].startswith(FROM_NOTES):
            p["note"] = ""
        if s == "to_invite":
            p["stage"], what = "invited", "invite sent"
            p["next_date"] = add_workdays(today, wait).isoformat()
        elif s == "invited":
            what = "checked, not accepted yet"
            p["next_date"] = add_workdays(today, 5).isoformat()
        elif s == "accepted":
            p["stage"], p["followups"], what = "messaged", 0, "first message sent"
            p["next_date"] = add_workdays(today, wait).isoformat()
        elif s == "messaged" and int(p["followups"]) < MAX_FOLLOWUPS:
            p["followups"] = int(p["followups"]) + 1
            what = f"follow-up {p['followups']} sent"
            p["next_date"] = add_workdays(today, wait).isoformat()
        elif s == "messaged":
            p["stage"], p["next_date"], what = "closed", "", "closed, no reply after final follow-up"
        elif s == "replied":
            when, why = check_in_after(p, today)
            p["stage"], p["next_date"], what = "on_hold", when.isoformat(), "answered their reply"
            p["note"] = why
        else:
            p["next_date"], what = add_workdays(today, 5).isoformat(), "checked in"
        self.log(p, what, today)
        return what

    def linkedin_event(self, kind: str, name: str, on: date) -> tuple[dict, bool]:
        """From a LinkedIn notification email. Returns (person, changed)."""
        p = self.find(name)
        if p is None:
            p, _ = self.add(new_person(name, stage="invited", next_date=""))
        if kind == "LI_ACCEPTED" and p["stage"] in ("to_invite", "invited"):
            p["stage"], p["next_date"] = "accepted", on.isoformat()
            self.log(p, "accepted (LinkedIn email)", on)
            return p, True
        if kind == "LI_MESSAGE":
            newest = max((h["on"] for h in p["history"]), default="")
            if on.isoformat() >= newest and p["stage"] != "replied":
                p["stage"], p["next_date"] = "replied", on.isoformat()
                self.log(p, "messaged you (LinkedIn email)", on)
                return p, True
        return p, False


def check_in_after(p: dict, answered: date, checkins: int = 0) -> tuple[date, str]:
    """When to check in after you answered them. Uses what they said: leave dates, 'I'll update you by Friday'."""
    their = p.get("their_text") or p.get("li_quote") or ""
    said_on = date.fromisoformat(p["their_on"]) if p.get("their_on") else answered
    when, why = when_to_write(their, said_on) if their and not checkins else (None, "")
    soonest = add_workdays(answered, 2)
    if when is None:
        return add_workdays(answered, 5 if checkins else 4), "No answer to your check-in" if checkins else "Check in, no answer since your reply"
    return max(when, soonest), why


def message_for(p: dict, S: dict) -> str:
    """The text to paste on LinkedIn for this person's next step."""
    first = (p["name"].split() or ["there"])[0].title()
    about = f" about the {p['role']} role" if p["role"] else ""
    about += f" at {p['company']}" if p["company"] and p["role"] else ""
    vals = {"first": first, "role": p["role"] or "[role]", "company": p["company"] or "[company]", "about": about,
            "sender": S["sender_name"], "mobile": S["mobile"]}
    if p["stage"] == "to_invite":
        return p["connection_note"]
    if p["stage"] == "accepted":
        tpl = S.get("li_template_first") or DM_RECRUITER
    elif p["stage"] == "messaged" and int(p["followups"]) < MAX_FOLLOWUPS:
        tpl = (S.get("li_template_fu1") or DM_FU1) if int(p["followups"]) == 0 else (S.get("li_template_fu2") or DM_FU2)
    else:
        return ""
    for k, v in vals.items():
        tpl = tpl.replace("{" + k + "}", v)
    return tpl


# ---------------------------------------------------------------- your notes file
_DAY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)


def parse_notes(text: str, today: date) -> tuple[list[dict], list[str]]:
    """Reads 'Monday - A, B, C', 'Name - linkedin - 17th', 'role on hold - A, B' and a 'Referrals:' list."""
    out: list[dict] = []
    remarks: list[str] = []
    seen: dict[str, str] = {}
    in_ref = False

    def put(p: dict, where: str) -> None:
        k = person_key(p)
        if k in seen and p["name"] and not p["referral"]:
            remarks.append(f"{p['name']} is listed twice ({seen[k]} and {where}). Kept once.")
        seen.setdefault(k, where)
        out.append(p)

    for raw in text.splitlines():
        line = raw.strip().strip("[]").strip()
        if not line:
            continue
        if re.match(r"referrals?\s*:?\s*$", line, re.I):
            in_ref = True
            continue
        if re.match(r"contacts? on linkedin\s*:?\s*$", line, re.I):
            in_ref = False
            continue
        if in_ref:
            line = re.sub(r"^\d+\s*[.)]\s*", "", line)
            who, sep, comp = line.partition(" - ")
            if not sep:
                put(new_person("", company=line, stage="on_hold", referral="from your notes",
                               note="Name missing in your notes"), "referrals")
                continue
            comp = re.sub(r"\breferrals?\b", "", comp, flags=re.I).strip()
            for n in filter(None, (x.strip() for x in who.split(","))):
                put(new_person(n.title() if n != n.title() and n[:2].isupper() else n, company=comp, stage="on_hold",
                               referral="from your notes"), "referrals")
            continue
        head, sep, rest = line.partition("-")
        day = weekday_of(head) if sep else None
        if day:
            for n in filter(None, (x.strip() for x in rest.split(","))):
                n = n[0] + n[1].lower() + n[2:] if len(n) > 2 and n[:2].isupper() and n[2].islower() else n
                put(new_person(n, next_date=next_weekday(today, day).isoformat(),
                               note=f"{FROM_NOTES} Earlier follow-ups not counted"), day.title())
            continue
        hold = re.match(r"(.+?)\s+on hold\s*-\s*(.+)$", line, re.I)
        if hold:
            names = re.split(r"\bwill\b", hold.group(2))[0]
            for n in filter(None, (x.strip() for x in names.split(","))):
                put(new_person(n, stage="on_hold", company=re.sub(r"\b(role|position)\b", "", hold.group(1), flags=re.I).strip().title(),
                               note="Role on hold, they will update"), "on hold")
            continue
        dm = _DAY.search(line)
        bits = [b.strip() for b in line.split("-") if b.strip()]
        if dm and bits:
            d = next_day_of_month(today, int(dm.group(1)))
            extra = _DAY.sub("", bits[-1]).strip()
            put(new_person(bits[0], stage="on_hold", channel="Email" if re.search(r"\be?-?mail\b", line, re.I) else "LinkedIn",
                           next_date=d.isoformat() if d else "", note=(extra or "Follow up").capitalize()), dm.group(0))
            continue
        remarks.append(f"Could not read this line: {line[:80]}")
    return out, remarks


# ---------------------------------------------------------------- LinkedIn data download
def _csv_rows(raw: bytes, must_have: str) -> list[dict]:
    lines = raw.decode("utf-8-sig", "replace").splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines[:15]) if must_have.lower() in ln.lower() and "," in ln
                  and not ln.lower().startswith('"when')), None)
    if start is None:
        return []
    rows = csv.DictReader(io.StringIO("".join(lines[start:])))
    return [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if isinstance(v, (str, type(None)))} for r in rows]


def load_export(path: Path) -> dict[str, list[dict]]:
    """Accepts the .zip from LinkedIn, or one of its CSV files."""
    blobs: dict[str, bytes] = {}
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                base = i.filename.rsplit("/", 1)[-1].lower()
                if base in ("connections.csv", "messages.csv", "invitations.csv") and i.file_size < 300_000_000:
                    blobs[base] = z.read(i)
    else:
        blobs[path.name.lower()] = path.read_bytes()
    out: dict[str, list[dict]] = {"connections": [], "messages": [], "invitations": []}
    for base, raw in blobs.items():
        if "connection" in base:
            out["connections"] = _csv_rows(raw, "First Name")
        elif "message" in base:
            out["messages"] = _csv_rows(raw, "CONVERSATION ID")
        elif "invitation" in base:
            out["invitations"] = _csv_rows(raw, "Direction")
    return out


def _any_date(s: str) -> date | None:
    s = s.strip()
    for f, n in (("%Y-%m-%d", 10), ("%d %b %Y", 11), ("%d %B %Y", 30), ("%m/%d/%y, %I:%M %p", 30), ("%m/%d/%Y, %I:%M %p", 30)):
        try:
            return datetime.strptime(s[:n].strip(), f).date()
        except ValueError:
            continue
    return None


_ROLE = re.compile(r"(?:interested in|applied for|came across|regarding|exploring)\s+(?:the |your |[A-Z][\w&'.]*(?: [A-Z][\w&'.]*)?'s )?"
                   r"(?:recently posted )?(.{4,90}?)\s+(?:opportunity|opening|role|position)\b")


def _squash(s: str) -> str:
    return re.sub(r"\W+", "", s).lower()[:80]


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


def merge_export(pp: People, data: dict[str, list[dict]], me: str, today: date, wait: int = 5) -> dict[str, int]:
    """Updates everybody from LinkedIn's own records. Returns counts for the summary line.

    LinkedIn shows an accepted connection note as the first message of the chat, so notes are matched against
    Invitations.csv and left out of the message count. Several messages on one day count as one.
    """
    mine = norm_name(me)
    stats = {"connections": 0, "accepted": 0, "replied": 0, "referral": 0, "conversations": 0, "invites": 0, "due": 0}
    if data["connections"]:
        pp.network = []
        for r in data["connections"]:
            name = f"{r.get('first name', '')} {r.get('last name', '')}".strip()
            if name:
                d = _any_date(r.get("connected on", ""))
                pp.network.append({"name": name, "url": r.get("url", ""), "email": r.get("email address", ""),
                                   "company": r.get("company", ""), "position": r.get("position", ""),
                                   "connected": d.isoformat() if d else ""})
        stats["connections"] = len(pp.network)
    net = {norm_name(n["name"]): n for n in pp.network}
    net_url = {n["url"]: n for n in pp.network if n["url"]}
    for p in pp.items.values():
        n = match_name(p["name"], net) if p["name"] else None
        if n:
            for k in ("url", "company", "position", "email"):
                p[k] = p[k] or n[k]

    sent = [r for r in data["invitations"] if r.get("direction", "").upper() == "OUTGOING"]
    stats["invites"] = len(sent)
    notes = {r.get("inviteeprofileurl", ""): _squash(r.get("message", "")) for r in sent if r.get("message")}
    if sent:
        pp.meta["invite_dates"] = sorted(d.isoformat() for d in (_any_date(r.get("sent at", "")) for r in sent) if d)

    convs: dict[str, list[dict]] = {}
    for r in data["messages"]:
        if r.get("is message draft", "").lower() not in ("yes", "true"):
            convs.setdefault(r.get("conversation id", ""), []).append(r)
    people: dict[str, list[dict]] = {}  # the same person can appear in several chats
    for cid, rows in convs.items():
        other = {u.strip() for r in rows if norm_name(r.get("from", "")) == mine for u in r.get("recipient profile urls", "").split(",") if u.strip()}
        people.setdefault(other.pop() if len(other) == 1 else cid, []).extend(rows)
    for rows in people.values():
        rows.sort(key=lambda r: r.get("date", ""))
        ours = [r for r in rows if norm_name(r.get("from", "")) == mine]
        if not ours or len([u for u in ours[0].get("recipient profile urls", "").split(",") if u.strip()]) > 1:
            continue  # adverts you never answered, and group chats
        theirs = [r for r in rows if norm_name(r.get("from", "")) != mine and r.get("content")]
        name = theirs[0]["from"] if theirs else ours[0].get("to", "")
        url = theirs[0].get("sender profile url", "") if theirs else ours[0].get("recipient profile urls", "")
        if not norm_name(name) or norm_name(name) == "linkedin member":
            continue
        stats["conversations"] += 1
        n = net_url.get(url) or match_name(name, net) or {}
        real = [r for r in ours if not (notes.get(url) and _squash(r.get("content", "")) == notes[url])]
        days = sorted({d for d in (_any_date(r.get("date", "")) for r in real) if d})
        last_day = _any_date(rows[-1].get("date", "")) or today
        p = pp.find(name)
        if p is None:
            p, _ = pp.add(new_person(re.sub(r",.*$", "", name).strip(), next_date=""))
        for k, v in (("url", url or n.get("url", "")), ("company", n.get("company", "")), ("position", n.get("position", ""))):
            p[k] = p[k] or v
        for r in real:
            m = None if p["role"] else _ROLE.search(_text(r.get("content", "")))
            if m:
                role = re.sub(r"^(?:my (?:application|candidature) for (?:the )?|profile while looking into (?:the )?|[A-Z]\w*'s )|\s*\([^)]*\)\s*$", "", m.group(1)).strip(" -–")
                p["role"] = role if role.lower() not in ("this", "another", "any", "the") else ""
        p["li_last"] = last_day.isoformat()
        if any(h["on"] > last_day.isoformat() for h in p["history"]):
            continue  # you recorded something newer in the app
        if p["note"].startswith(FROM_NOTES):
            p["note"], p["next_date"] = "", ""
        if theirs:
            stats["replied"] += 1
            best = ""
            for r in theirs:  # keep the most useful thing they ever said
                txt = _text(r["content"])
                k = classify_text(txt)
                if STRENGTH.get(k, 0) > STRENGTH.get(best, -1):
                    best, p["li_quote"] = k, txt[:240]
            p["li_kind"] = best
            if best in ("REFERRAL", "PROFILE_SHARED"):
                stats["referral"] += 1
            if p["stage"] == "closed":
                continue
            p["their_text"], p["their_on"] = _text(theirs[-1]["content"])[:600], (_any_date(theirs[-1].get("date", "")) or today).isoformat()
            if theirs[-1] is rows[-1]:
                p["stage"], p["next_date"] = "replied", today.isoformat() if (today - last_day).days <= 14 else ""
            else:
                after = sorted({d for d in (_any_date(r.get("date", "")) for r in real if r.get("date", "") > theirs[-1].get("date", "")) if d})
                if len(after) >= 3:
                    p["stage"], p["next_date"], p["note"] = "closed", "", "No answer after two check-ins"
                else:
                    when, why = check_in_after(p, after[-1] if after else last_day, max(len(after) - 1, 0))
                    p["stage"], p["next_date"], p["note"] = "on_hold", when.isoformat(), why
        elif p["stage"] == "on_hold" and p["note"]:
            pass  # you parked this person on purpose
        elif not days:  # accepted, and only the connection note is there
            stats["accepted"] += 1
            p["stage"], p["followups"], p["next_date"] = "accepted", 0, today.isoformat()
        else:
            p["followups"] = min(len(days) - 1, MAX_FOLLOWUPS)
            if p["followups"] >= MAX_FOLLOWUPS:
                p["stage"], p["next_date"], p["note"] = "closed", "", "Two follow-ups sent, no reply"
            else:
                p["stage"], p["next_date"] = "messaged", add_workdays(days[-1], wait).isoformat()
                p["note"] = p["note"] or f"Last message {days[-1]:%d %b}"
                stats["due"] += p["next_date"] <= today.isoformat()

    for r in sent:  # remember everybody who was ever invited, without nagging about them
        name, url = r.get("to", ""), r.get("inviteeprofileurl", "")
        if name and not pp.find(name) and url not in net_url:
            pp.add(new_person(re.sub(r",.*$", "", name).strip(), stage="invited", url=url, next_date="",
                              note=f"Invited {_any_date(r.get('sent at', '')) or ''}, not accepted yet"))
    for p in pp.items.values():
        if p["stage"] in ("to_invite", "invited") and p["name"] and match_name(p["name"], net):
            p["stage"], p["next_date"], p["note"] = "accepted", today.isoformat(), ""
            pp.log(p, "accepted (LinkedIn file)", today)
            stats["accepted"] += 1
    pp.meta["export_on"] = today.isoformat()
    return stats


# ---------------------------------------------------------------- a chat copied from LinkedIn
_MON = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_DIVIDER = re.compile(rf"^(today|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|(?:{_MON})[a-z]* \d{{1,2}}(?:, \d{{4}})?|\d{{1,2}} (?:{_MON})[a-z]*(?: \d{{4}})?)$", re.I)
_BLOCK = re.compile(r"^(.+?) sent the following messages? at (\d{1,2}:\d{2}\s*[ap]m)", re.I)
_TIME = re.compile(r"\d{1,2}:\d{2}\s*[ap]m$", re.I)
_SKIP = re.compile(r"^(?:view .{1,60}'s profile|seen by .*|seen|sent|delivered|like|react|reply|more|open the options list.*|"
                   r"\(?(?:she|he|they)/(?:her|him|them|hers|his|theirs)\)?|\W*\d+(?:st|nd|rd|th)?|.*degree connection.*|status is .*|active now|"
                   r"(?:mobile|web) ?•? ?\d+[mhd] ago|\d+[mhd] ago)$", re.I)
_ROLE_NOTE = re.compile(r"(?:regarding|about|for|interested in|applied (?:for|to)|came across)\s+(?:the |your |an? )?(?:([A-Z][\w&.-]*(?: [A-Z][\w&.-]*){0,3})'s )?"
                        r"(.{3,70}?)\s+(?:opening|role|position|opportunity|vacancy|job)\b(?:\s+(?:in|based in)\s+([A-Z][a-zA-Z]+))?(?:\s+(?:at|with)\s+([A-Z][\w&.-]*(?: [A-Z][\w&.-]*){0,2}))?"
                        r"(?:\s*\(([\w-]{3,})\))?")


def _day(label: str, today: date) -> date:
    low = label.lower()
    if low == "today":
        return today
    if low == "yesterday":
        return today - timedelta(days=1)
    if low in WEEKDAYS:
        return today - timedelta(days=(today.weekday() - WEEKDAYS.index(low)) % 7 or 7)
    for f in ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(label, f).date()
        except ValueError:
            pass
    for f in ("%b %d", "%B %d", "%d %b", "%d %B"):
        try:
            d = datetime.strptime(f"{label} {today.year}", f + " %Y").date()
            return d if d <= today else d.replace(year=today.year - 1)
        except ValueError:
            pass
    return today


def looks_like_note(text: str) -> bool:
    return len(text) <= 300 and bool(re.search(r"\bconnect(?:ing|ed)?\b", text, re.I))


def parse_linkedin_paste(text: str, today: date, me: str) -> dict | None:
    """Reads a chat or profile copied from LinkedIn: name, profile link, title, company, role, job ID and messages."""
    raw = text.replace("\u2019", "'").replace("\u00a0", " ")
    name = url = ""
    for label, link in re.findall(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", raw):
        label = label.strip()
        if "linkedin.com/in/" in link and not label.lower().startswith("view ") and norm_name(label) != norm_name(me):
            name, url = label, link.split("?")[0]
            break
    flat = re.sub(r"\[([^\]]*)\]\((?:https?://[^)\s]+)\)", r"\1", raw)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in flat.splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return None
    if not name:
        name = next((ln for ln in lines[:4] if 1 < len(ln.split()) <= 5 and re.fullmatch(r"[A-Za-z .'-]+(?:\(.*\))?", ln)
                     and norm_name(ln) != norm_name(me)), "")
    name = re.sub(r"\(.*?\)|,.*$", "", name).strip(" .")
    if not name:
        return None
    info = {"name": name, "url": url, "position": "", "company": "", "role": "", "job_ref": "", "job_location": "",
            "connected": bool(re.search(r"\b1st\b", flat[:400])), "msgs": []}
    i, start = 0, None
    while i < len(lines) and i < 12:  # the header: name, pronouns, degree, title
        ln = lines[i]
        if _BLOCK.match(ln) or _DIVIDER.match(ln):
            break
        tail = re.search(r",\s*([^,]+)$", ln)
        if " at " in ln and not info["position"] and norm_name(ln) != norm_name(name):
            if tail and _DIVIDER.match(tail.group(1).strip()):
                start = tail.group(1).strip()
                ln = ln[: tail.start()]
            info["position"], _, info["company"] = ln.rpartition(" at ")
        elif not info["position"] and norm_name(ln) not in (norm_name(name), "") and not _SKIP.match(ln) and i > 0 and len(ln) > 3:
            info["position"] = ln
        i += 1
    day = _day(start, today) if start else today
    sender, buf = None, []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if sender is not None and body:
            info["msgs"].append({"on": day, "mine": norm_name(sender) == norm_name(me), "text": body})
        buf.clear()

    for ln in lines[i:]:
        b = _BLOCK.match(ln)
        if b:
            flush()
            sender = b.group(1).strip()
            continue
        if _DIVIDER.match(ln):
            flush()
            day = _day(ln, today)
            continue
        if sender is None or _SKIP.match(ln) or _TIME.fullmatch(ln) or re.fullmatch(r"[*•\-]?\s*[^\w\s]{1,4}", ln):
            continue
        if norm_name(re.sub(r"\s*\d{1,2}:\d{2}\s*[ap]m$", "", ln, flags=re.I)) in (norm_name(sender), norm_name(me), norm_name(name)):
            continue  # the sender's name above each message
        buf.append(ln)
    flush()
    for m in info["msgs"]:
        r = _ROLE_NOTE.search(m["text"]) if m["mine"] else None
        if r:
            info["company"] = info["company"] or r.group(1) or r.group(4) or ""
            info["role"], info["job_location"], info["job_ref"] = r.group(2).strip(), r.group(3) or "", r.group(5) or ""
            break
    return info


def apply_paste(pp: "People", info: dict, today: date, wait: int = 3) -> tuple[dict, bool, str]:
    """Adds or updates the person from a pasted chat and works out the next step. -> (person, was new, summary)"""
    p, new = pp.add(new_person(info["name"], url=info["url"], position=info["position"], company=info["company"],
                               role=info["role"], job_ref=info["job_ref"], job_location=info["job_location"], next_date=""))
    for k in ("url", "position", "company", "role", "job_ref", "job_location"):
        if info[k]:
            p[k] = info[k]
    msgs = info["msgs"]
    theirs = [m for m in msgs if not m["mine"]]
    mine = [m for m in msgs if m["mine"]]
    note = mine[0] if mine and (not theirs or msgs.index(mine[0]) < msgs.index(theirs[0])) and looks_like_note(mine[0]["text"]) else None
    if note:
        p["connection_note"] = p["connection_note"] or note["text"]
    real = [m for m in mine if m is not note]
    p["note"] = ""
    if theirs:
        last = theirs[-1]
        p["their_text"], p["their_on"] = last["text"][:600], last["on"].isoformat()
        p["li_kind"] = classify_text(last["text"])
        p["li_quote"] = p["li_quote"] or last["text"][:240]
        p["li_last"] = msgs[-1]["on"].isoformat()
        if msgs[-1] is last:
            p["stage"], p["next_date"] = "replied", today.isoformat()
        else:
            after = sorted({m["on"] for m in real if msgs.index(m) > msgs.index(last)})
            if len(after) >= 3:
                p["stage"], p["next_date"], p["note"] = "closed", "", "No answer after two check-ins"
            else:
                when, why = check_in_after(p, after[-1], len(after) - 1)
                p["stage"], p["next_date"], p["note"] = "on_hold", when.isoformat(), why
    elif real:
        days = sorted({m["on"] for m in real})
        p["followups"], p["li_last"] = min(len(days) - 1, MAX_FOLLOWUPS), days[-1].isoformat()
        if len(days) > MAX_FOLLOWUPS:
            p["stage"], p["next_date"], p["note"] = "closed", "", "Two follow-ups sent, no reply"
        else:
            p["stage"], p["next_date"] = "messaged", add_workdays(days[-1], wait).isoformat()
    elif info["connected"]:
        p["stage"], p["followups"], p["next_date"] = "accepted", 0, today.isoformat()
    else:
        p["stage"], p["next_date"] = ("invited", "") if note else ("to_invite", "")
    pp.log(p, "updated from a pasted LinkedIn chat", today)
    job = " ".join(x for x in (p["role"], f"({p['job_ref']})" if p["job_ref"] else "", f"in {p['job_location']}" if p["job_location"] else "") if x)
    summary = (f"{p['name']}" + (f", {p['position']}" if p["position"] else "") + (f" at {p['company']}" if p["company"] else "")
               + (f"\nJob: {job}" if job else "") + f"\nMessages read: {len(real)} from you, {len(theirs)} from them"
               + (", plus your connection note" if note else "") + f"\nNext: {pp.next_step(p)}"
               + (f" on {date.fromisoformat(p['next_date']):%a %d %b}" if p["next_date"] else "")
               + (f"\nWhy: {p['note']}" if p["note"] else ""))
    return p, new, summary


# ---------------------------------------------------------------- referral finder
STRENGTH = {"REFERRAL": 5, "INTERVIEW": 4, "PROFILE_SHARED": 4, "RESUME_REQUEST": 3, "INFO_REQUEST": 3,
            "REDIRECT": 2, "WAIT": 2, "REPLY": 2, "NO_OPENING": 2, "LEFT_COMPANY": 0, "REJECTED": 0, "": 0}
STRENGTH_LABEL = {5: "5 Referral", 4: "4 Shared or spoke", 3: "3 Engaged", 2: "2 Replied", 1: "1 Connected only"}
WHY = {"REFERRAL": "Offered or discussed a referral", "INTERVIEW": "Discussed a call or interview",
       "PROFILE_SHARED": "Shared the profile inside the company", "RESUME_REQUEST": "Asked for the resume",
       "INFO_REQUEST": "Asked a question about the profile", "REDIRECT": "Pointed to the right person",
       "WAIT": "Said they would check", "REPLY": "Replied", "NO_OPENING": "No opening then, kept the profile in mind"}
_RECRUIT = re.compile(r"recruit|talent|\bhr\b|human resource|people (?:ops|partner|team)|hiring|staffing", re.I)


def build_referrals(pp: People, incoming: Iterable[dict], names: Callable[[str], str]) -> list[dict]:
    """Everyone who has a reason to help, strongest first. incoming: cached mail messages that came in."""
    rows: dict[str, dict] = {}

    def put(key: str, r: dict) -> None:
        old = rows.get(key)
        if old is None:
            rows[key] = r
            return
        old["channel"] = " + ".join(sorted(set(old["channel"].split(" + ")) | {r["channel"]}))
        old["company"] = old["company"] or r["company"]
        old["email"], old["url"] = old["email"] or r["email"], old["url"] or r["url"]
        old["last"] = max(old["last"], r["last"])
        if r["score"] > old["score"]:
            old.update(score=r["score"], why=r["why"], quote=r["quote"] or old["quote"])
        elif r["quote"] and not old["quote"]:
            old["quote"] = r["quote"]

    for p in pp.items.values():
        if p["referral"] == "no":
            continue
        score = int(p["strength"] or 0) or max(5 if p["referral"] else 0, STRENGTH.get(p["li_kind"], 0))
        if score:
            listed = p["referral"] in ("", "from your notes", "marked by you")
            why = WHY.get(p["li_kind"], "") if not p["referral"] else "On your referral list" if listed else p["referral"]
            put(person_key(p), {"name": p["name"], "company": p["company"], "score": score, "why": why,
                                "quote": p["li_quote"], "last": p["li_last"], "channel": p["channel"], "email": p["email"], "url": p["url"]})
    for m in incoming:
        score = STRENGTH.get(m["kind"], 0)
        if not score:
            continue
        sender = m["from_addr"]
        name = names(sender) if sender == m["contact"] else (m["from_name"] or sender)
        hit = next((p for p in pp.items.values() if p["email"] == sender), None) or pp.find(name)
        if hit and hit["referral"] == "no":
            continue
        put(person_key(hit) if hit else norm_name(name) or sender, {
            "name": name, "company": company_from_email(sender) or company_from_email(m["contact"]), "score": score,
            "why": WHY.get(m["kind"], ""), "quote": re.sub(r"\s+", " ", m["fresh"])[:240],
            "last": date.fromtimestamp(m["ts"]).isoformat(), "channel": "Email", "email": m["contact"], "url": ""})
    for n in pp.network:
        if _RECRUIT.search(n["position"]):
            key = norm_name(n["name"])
            hit = pp.items.get(key)
            if hit and hit["referral"] == "no":
                continue
            put(key, {"name": n["name"], "company": n["company"], "score": 1, "why": n["position"], "quote": "",
                      "last": n["connected"], "channel": "LinkedIn", "email": n["email"], "url": n["url"]})
    return sorted(rows.values(), key=lambda r: (-r["score"], r["company"].lower(), r["name"].lower()))


def warm_at(company: str, referrals: list[dict], pp: People) -> list[dict]:
    """People you already know at a company: referral list first, then every other connection there."""
    out = [r for r in referrals if same_company(company, r["company"])]
    have = {norm_name(r["name"]) for r in out}
    out += [{"name": n["name"], "company": n["company"], "score": 1, "why": n["position"] or "Connected on LinkedIn",
             "quote": "", "last": n["connected"], "channel": "LinkedIn", "email": n["email"], "url": n["url"]}
            for n in pp.network if norm_name(n["name"]) not in have and same_company(company, n["company"])]
    return out
