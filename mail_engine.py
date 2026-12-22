"""Background Gmail watcher + local mail cache for Outreach Studio.

How it works
  * One IMAP connection stays open on "All Mail" and asks only for messages newer than the last one seen.
  * Anything that belongs to your outreach is saved in mail_cache.db, so opening a conversation is instant.
  * Every incoming message is sorted: real reply / auto-reply / bounce / left company / LinkedIn notice.
The mailbox is opened read-only: nothing in Gmail is changed, moved or marked as read.
"""

from __future__ import annotations

import html
import imaplib
import json
import re
import sqlite3
import threading
import time
from datetime import date, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

# ---------------------------------------------------------------- kinds
# kind -> (label on screen, colour group, what to do next)
KINDS: dict[str, tuple[str, str, str]] = {
    "INTERVIEW": ("Call / interview", "hot", "Reply today with your availability."),
    "REFERRAL": ("Referral offer", "hot", "Thank them and send the details they need."),
    "RESUME_REQUEST": ("Wants resume", "hot", "Send the latest resume with the role and job link."),
    "INFO_REQUEST": ("Asked a question", "hot", "Answer the question."),
    "PROFILE_SHARED": ("Shared your profile", "good", "Send a short thank-you. No pressure."),
    "REDIRECT": ("Pointed to someone else", "good", "Contact the person they named."),
    "WAIT": ("Asked to wait", "good", "Respect their timeline. Set a reminder."),
    "REPLY": ("Reply", "good", "Read it and decide."),
    "NO_OPENING": ("No opening now", "muted", "Thank them once, then close."),
    "REJECTED": ("Rejected", "muted", "Close this one. Thank them if it fits."),
    "LEFT_COMPANY": ("Left the company", "bad", "Stop follow-ups. Find the current recruiter."),
    "AUTO_REPLY": ("Auto-reply", "muted", "Not a real reply. Follow-ups continue."),
    "BOUNCE": ("Bounced", "bad", "Address is dead. Do not reuse it."),
    "BOUNCE_DELAY": ("Delivery delayed", "muted", "Gmail is still trying. Nothing to do."),
    "LI_ACCEPTED": ("LinkedIn: accepted", "good", "Send the first message."),
    "LI_MESSAGE": ("LinkedIn: message", "hot", "Open LinkedIn and reply."),
    "SENT": ("You", "muted", ""),
}
HUMAN = {
    "INTERVIEW", "REFERRAL", "RESUME_REQUEST", "INFO_REQUEST", "PROFILE_SHARED",
    "REDIRECT", "WAIT", "REPLY", "NO_OPENING", "REJECTED",
}
NEEDS_ANSWER = HUMAN - {"REJECTED", "NO_OPENING", "WAIT"}


# ---------------------------------------------------------------- text helpers
def message_text(msg) -> str:
    """Readable plain text of a parsed email (falls back to stripped HTML)."""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is None:
            return ""
        text = part.get_content()
        if part.get_content_type() == "text/html":
            text = re.sub(r"(?is)<(script|style|head).*?</\1>", "", text)
            text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", text)
            text = html.unescape(re.sub(r"<[^>]+>", "", text))
    except Exception:
        return ""
    text = text.replace("\r", "").replace(" ", " ")
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


_QUOTE = re.compile(
    r"(?ms)^[>\s]*(?:"
    r"On\s.{5,250}?\bwrote:"
    r"|-{2,}\s*(?:Original|Forwarded) Message\s*-{2,}"
    r"|_{10,}\s*$"
    r"|\*?From:\*?[^\n]{3,200}\n+[>\s]*\*?(?:Sent|Date|To):\*?"  # Outlook style
    r")"
)


def strip_quoted(text: str) -> str:
    """Cut the older messages that replies carry along (Gmail and Outlook styles)."""
    m = _QUOTE.search(text)
    if m:
        text = text[: m.start()]
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith(">")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------- classifier
def _rx(p: str) -> re.Pattern:
    return re.compile(p, re.I | re.S)


_AUTO_SUBJ = _rx(r"automatic reply|auto[- ]?(?:matic )?re(?:ply|sponse)|out of (?:the )?office|autoresponse|\booo\b")
_AUTO_BODY = _rx(
    r"this is an? (?:auto|system)[- ]?(?:mated|matic|generated)|auto(?:mated|matic)[- ]?(?:reply|response)"
    r"|do not reply to this (?:e?-?mail|message)|this (?:mailbox|inbox) is not monitored"
)
_LEFT = _rx(
    r"no longer (?:with|work(?:ing)?|employed|associated|part of|at)\b"
    r"|(?:i|he|she|they|has|have|\w+) (?:has |have )?left (?:the |this )?(?:company|organi[sz]ation|firm)"
    r"|my last working day"
)
_RULES: list[tuple[str, re.Pattern]] = [
    ("REJECTED", _rx(
        r"regret to inform|not (?:be )?(?:moving|going|proceeding|progressing|taking) (?:ahead|forward|your)"
        r"|(?:move|moved|proceed|proceeding|go|going|moving) (?:ahead |forward )?with (?:other|another)"
        r"|(?:position|role|vacancy|opening|requisition) (?:has been|is|was|has) (?:already |now |been )*(?:filled|closed)"
        r"|not (?:a |the right |a suitable |the best )(?:fit|match) for (?:this|the)"
        r"|not (?:been )?(?:shortlisted|selected)")),
    ("INTERVIEW", _rx(
        r"(?:schedul|set ?up|arrang|book|invit|availab|convenient|free (?:for|to|on)|hop on|connect (?:over|on)).{0,60}"
        r"\b(?:call|interview|discussion|chat|screening|meeting|teams|zoom)\b"
        r"|\b(?:interview|screening)\b.{0,50}(?:schedul|slot|availab|tomorrow|monday|tuesday|wednesday|thursday|friday)"
        r"|(?:share|send|let (?:me|us) know) your availab|(?:online|technical|written) (?:test|assessment)")),
    ("NO_OPENING", _rx(
        r"(?:no|not any|don'?t have (?:any|an)|do not have (?:any|an)|aren'?t any)\s+(?:\w+\s+){0,4}"
        r"(?:openings?|vacanc\w+|positions?|roles?|requirements?)\b"
        r"|not (?:currently )?hiring|(?:keep|kept|retain\w*|save\w*) (?:your|the) (?:profile|resume|cv)")),
    ("REFERRAL", _rx(
        r"\b(?:refer|referring|referred) you\b|(?:happy|glad|can|will|would|let me|i'?ll) (?:to )?(?:\w+ )?refer\b"
        r"|(?:submit|raise|put|give|share|provide|do)\w* (?:\w+ ){0,3}(?:internal )?referral|refer your (?:profile|resume|cv)")),
    ("RESUME_REQUEST", _rx(
        r"(?:send|share|forward|provide|attach|email|mail)(?: me| us| across| over)*(?: with)?(?: me| us)?(?: your| the| an?)?"
        r"(?: most recent| updated| latest| current| recent)*(?: copy of your)? (?:resume|cv|curriculum)")),
    ("PROFILE_SHARED", _rx(
        r"(?:shared|forwarded|passed|sent|submitted|routed) (?:on |along |over )?(?:your|the|this|it)\b"
        r"(?: (?:profile|resume|cv|details|application|email|mail|on|along|to|with|internally))"
        r"|(?:will|i'?ll) (?:share|forward|pass|route) (?:on |along )?(?:your|this|it)\b")),
    ("INFO_REQUEST", _rx(
        r"(?:share|send|provide|confirm|let me know|tell me|what is|what'?s|which|may i know|mention)[^.?\n]{0,60}"
        r"(?:job ?(?:id|link|code)|requisition|req(?:uisition)? ?id|notice period|ctc|salary|location|position|role|experience|joining|phone|contact number)"
        r"|have you (?:already )?applied")),
    ("REDIRECT", _rx(
        r"(?:please |kindly |you (?:can|may|should) )(?:\w+ )?(?:contact|reach out to|write to|connect with|get in touch with|apply)"
        r"|not the right (?:person|contact)|(?:adding|looping in|looping|copying|cc'?ing|marking) [A-Z@]"
        r"|don'?t handle|do not handle|handled by")),
    ("WAIT", _rx(
        r"get back to you|(?:will|i'?ll|let me|we'?ll) (?:\w+ )?(?:check|review|revert|update|let you know|look into|get back|come back)"
        r"|on hold|in (?:the )?(?:next|coming) (?:few )?(?:day|week)|out of (?:the )?office|on (?:\w+ )?leave\b")),
]
_NO_REFER = _rx(r"(?:can'?t|cannot|can not|unable to|not able to|don'?t|do not|won'?t|not allowed to|not)\s+(?:\w+\s+){0,4}refer")


def classify_text(text: str) -> str:
    """Sort a human-written reply. `text` must already be free of quoted older mail."""
    t = re.sub(r"\s+", " ", text.replace("’", "'")).strip()
    if _LEFT.search(t):
        return "LEFT_COMPANY"
    for kind, rx in _RULES:
        if rx.search(t):
            if kind == "REFERRAL" and _NO_REFER.search(t):
                continue
            return kind
    return "INFO_REQUEST" if "?" in re.sub(r"how are you\??", "", t, flags=re.I) else "REPLY"


_LI_ACCEPT = [
    _rx(r"^(?P<n>.+?) (?:has )?accepted your (?:linkedin )?(?:invitation|connection|request)"),
    _rx(r"^you(?:'re| are) now connected (?:to|with) (?P<n>[^.!]+)"),
    _rx(r"start a conversation with (?:your new connection,? )?(?P<n>[^.!,]+)"),
    _rx(r"^congrat\w*[!,.]? (?:you(?:'re| are) connected (?:to|with) )(?P<n>[^.!]+)"),
]
_LI_MSG = [
    _rx(r"^(?P<n>.+?) (?:just )?(?:messaged you|sent you (?:a |an |\d+ )?(?:new )?(?:message|inmail)|replied)"),
    _rx(r"(?:new|unread) message from (?P<n>[^.!:]+)"),
]


def linkedin_event(subject: str) -> tuple[str, str] | None:
    s = re.sub(r"\s+", " ", subject.replace("’", "'")).strip()
    for kind, rules in (("LI_ACCEPTED", _LI_ACCEPT), ("LI_MESSAGE", _LI_MSG)):
        for rx in rules:
            m = rx.search(s)
            if m and 2 < len(m.group("n")) < 60:
                return kind, m.group("n").strip(" ,")
    return None


def classify_message(h: dict, body: str) -> str:
    """h: lower-case header dict; body: full plain text."""
    sender, subject = h.get("from_addr", ""), h.get("subject", "")
    if re.match(r"(mailer-daemon|postmaster)@", sender) or h.get("x-failed-recipients"):
        delayed = _rx(r"\(delay\)|delivery incomplete|will (?:be retried|retry|keep trying)|action: delayed|temporary problem")
        return "BOUNCE_DELAY" if delayed.search(subject + "\n" + body[:4000]) else "BOUNCE"
    fresh = strip_quoted(body) or body[:600]
    if _LEFT.search(fresh):
        return "LEFT_COMPANY"
    auto = h.get("auto-submitted", "").lower()
    if (
        (auto and not auto.startswith("no"))
        or h.get("x-autoreply") or h.get("x-autorespond")
        or h.get("precedence", "").lower() in ("auto_reply", "bulk", "junk", "list")
        or _AUTO_SUBJ.search(subject)
        or _AUTO_BODY.search(fresh)
    ):
        return "AUTO_REPLY"
    return classify_text(fresh)


# ---------------------------------------------------------------- cache
DEAD_END = re.compile(
    r"wrong (?:e-?mail|person|address|id)|not the right (?:person|contact)|do not have (?:any )?(?:entry|open|suitable|current)|"
    r"don't have (?:any )?(?:entry|open|suitable|current)|no (?:open|current|suitable) (?:position|opening|role|vacanc)|"
    r"unfortunately|we regret|upon (?:a )?(?:detailed )?review|not (?:be )?(?:moving|proceed)|(?:won't|will not|cannot|can't) be (?:processed|considered)|"
    r"apply (?:on|through|via|at|using) (?:the |our |this )?(?:attached |shared |given |below )?(?:open roles|portal|career|linkedin|(?:referral )?link|website)|"
    r"you (?:can|could|may) (?:try|reach out|contact|write to) (?:them|these|those|independently|directly)|try independently|check (?:the |our )?(?:\w+ )?careers? (?:portal|page|site)|"
    r"resend|forwarded to (?:the )?correct", re.I)
WILL_COME_BACK = re.compile(r"(?:will|they'll|she'll|he'll|i'll|we'll) (?:\w+ )?(?:reach ?out|get back|get in touch|update|revert|connect|contact)|"
                            r"keep you posted|by (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", re.I)


class MailCache:
    """SQLite store. One connection shared by the watcher and the screen, guarded by a lock."""

    def __init__(self, path: Path | str) -> None:
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS msgs(
                  gmid TEXT PRIMARY KEY, thrid TEXT, contact TEXT, mine INTEGER, kind TEXT,
                  from_name TEXT, from_addr TEXT, subject TEXT, ts REAL, body TEXT,
                  unread INTEGER DEFAULT 0, headers TEXT);
                CREATE INDEX IF NOT EXISTS i_contact ON msgs(contact, ts);
                CREATE TABLE IF NOT EXISTS threads(thrid TEXT, contact TEXT, PRIMARY KEY(thrid, contact));
                CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
                CREATE TABLE IF NOT EXISTS handled(contact TEXT PRIMARY KEY, ts REAL);
                CREATE TABLE IF NOT EXISTS remind(contact TEXT PRIMARY KEY, due TEXT, why TEXT, set_ts REAL, stop INTEGER);
                """
            )

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def get(self, k: str, default: Any = None) -> Any:
        with self.lock:
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def put(self, k: str, v: Any) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, json.dumps(v)))

    def has(self, gmid: str) -> bool:
        with self.lock:
            return bool(self.db.execute("SELECT 1 FROM msgs WHERE gmid=?", (gmid,)).fetchone())

    def add(self, m: dict) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO msgs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (m["gmid"], m["thrid"], m["contact"], int(m["mine"]), m["kind"], m["from_name"], m["from_addr"],
                 m["subject"], m["ts"], m["body"], int(m.get("unread", 0)), json.dumps(m["headers"])),
            )

    def link_thread(self, thrid: str, contact: str) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO threads VALUES(?,?)", (thrid, contact))

    def thread_contacts(self, thrid: str) -> list[str]:
        with self.lock:
            return [r["contact"] for r in self.db.execute("SELECT contact FROM threads WHERE thrid=?", (thrid,))]

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["headers"] = json.loads(d["headers"] or "{}")
        d["mine"] = bool(d["mine"])
        return d

    def conversation(self, contact: str) -> list[dict]:
        with self.lock:
            return [self._row(r) for r in self.db.execute(
                "SELECT * FROM msgs WHERE contact=? ORDER BY ts", (contact,))]

    def all_incoming(self) -> list[dict]:
        with self.lock:
            return [self._row(r) for r in self.db.execute(
                "SELECT * FROM msgs WHERE mine=0 AND contact<>'' ORDER BY ts")]

    def has_human_reply(self, contact: str, after: float = 0) -> bool:
        q = ",".join("?" * len(HUMAN))
        with self.lock:
            return bool(self.db.execute(
                f"SELECT 1 FROM msgs WHERE contact=? AND mine=0 AND ts>? AND kind IN ({q}) LIMIT 1",
                (contact, after, *HUMAN)).fetchone())

    def mark_read(self, contact: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE msgs SET unread=0 WHERE contact=?", (contact,))

    def set_handled(self, contact: str, ts: float | None = None) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO handled VALUES(?,?)", (contact, ts or time.time()))

    def set_kind(self, gmid: str, kind: str) -> None:
        with self.lock, self.db:
            self.db.execute("UPDATE msgs SET kind=? WHERE gmid=?", (kind, gmid))

    def set_reminder(self, contact: str, due: str = "", why: str = "", stop: bool = False) -> None:
        """Your own choice for a conversation. It holds until a new message arrives in it."""
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO remind VALUES(?,?,?,?,?)", (contact, due, why, time.time(), int(stop)))

    def reminders(self, today: date, workdays: Callable[[date, int], date], when_to_write: Callable) -> list[dict]:
        """Conversations where they replied, you answered, and now you are waiting on them.

        The reminder date comes from what they wrote ('on leave till 5 Jan', 'will update by Friday')
        and from out-of-office replies that arrived after your message. After two check-ins it stops.
        """
        with self.lock:
            rows = [self._row(r) for r in self.db.execute("SELECT * FROM msgs WHERE contact<>'' ORDER BY ts")]
            mine_set = {r["contact"]: dict(r) for r in self.db.execute("SELECT * FROM remind")}
        by: dict[str, list[dict]] = {}
        for m in rows:
            by.setdefault(m["contact"], []).append(m)
        out = []
        for contact, msgs in by.items():
            human = [m for m in msgs if not m["mine"] and m["kind"] in HUMAN]
            own = mine_set.get(contact)
            if own and own["set_ts"] >= msgs[-1]["ts"]:
                if not own["stop"] and own["due"]:
                    out.append({"contact": contact, "due": own["due"], "why": own["why"] or "Your reminder",
                                "msg": human[-1] if human else msgs[-1], "checkins": 0})
                continue
            if not human:
                continue
            last = human[-1]
            after = [m for m in msgs if m["mine"] and m["ts"] > last["ts"]]
            said = strip_quoted(last["body"]) or last["subject"]
            if not after or last["kind"] in ("REJECTED", "NO_OPENING", "LEFT_COMPANY") or (DEAD_END.search(said) and not WILL_COME_BACK.search(said)):
                continue  # nothing to wait for: a no, a wrong address, or 'apply on the portal'
            days = sorted({date.fromtimestamp(m["ts"]) for m in after})
            if len(days) >= 3:
                continue  # your answer and two check-ins went unanswered: let it go
            said_on = date.fromtimestamp(last["ts"])
            when, why = (when_to_write(said, said_on) if len(days) == 1 else (None, ""))
            if when is None:
                when = workdays(days[-1], 4 if len(days) == 1 else 5)
                why = "No answer to your check-in" if len(days) > 1 else (
                    "Shared your profile, ask for an update" if last["kind"] == "PROFILE_SHARED" else "No answer since your reply")
            for m in msgs:  # an out-of-office reply after your message moves the date to their return
                if not m["mine"] and m["kind"] == "AUTO_REPLY" and m["ts"] > after[-1]["ts"]:
                    back, bwhy = when_to_write(strip_quoted(m["body"]), date.fromtimestamp(m["ts"]))
                    if back and back > when:
                        when, why = back, bwhy
            when = max(when, workdays(days[-1], 2))
            out.append({"contact": contact, "due": when.isoformat(), "why": why, "msg": last, "checkins": len(days) - 1})
        return sorted(out, key=lambda r: r["due"])

    def conversations(self) -> list[dict]:
        """One row per contact that wrote back (or bounced), newest first."""
        with self.lock:
            rows = [self._row(r) for r in self.db.execute("SELECT * FROM msgs WHERE contact<>'' ORDER BY ts")]
            handled = {r["contact"]: r["ts"] for r in self.db.execute("SELECT * FROM handled")}
        out: dict[str, dict] = {}
        for m in rows:
            c = out.setdefault(m["contact"], {"contact": m["contact"], "last_mine": 0.0, "unread": 0, "msg": None})
            if m["mine"]:
                c["last_mine"] = m["ts"]
                continue
            c["unread"] += m["unread"]
            # a later auto-reply or delay notice must not hide a real reply
            if c["msg"] is None or m["kind"] in HUMAN or c["msg"]["kind"] not in HUMAN:
                c["msg"] = m
        res = []
        for c in out.values():
            m = c["msg"]
            if not m:
                continue
            c["kind"], c["ts"] = m["kind"], m["ts"]
            answered = max(c["last_mine"], handled.get(c["contact"], 0.0)) > m["ts"]
            c["needs_answer"] = m["kind"] in NEEDS_ANSWER and not answered
            res.append(c)
        return sorted(res, key=lambda c: -c["ts"])


# ---------------------------------------------------------------- watcher
_FIELDS = (
    "FROM TO CC REPLY-TO SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES AUTO-SUBMITTED PRECEDENCE "
    "X-FAILED-RECIPIENTS X-AUTOREPLY X-AUTORESPOND"
)
BODY_LIMIT = 120_000  # text comes before attachments, so a resume PDF is never downloaded in full


class AuthFailed(Exception):
    pass


class InboxWatcher(threading.Thread):
    """post(kind, payload) is called from this thread; the app must hand it to its own queue."""

    def __init__(self, cache: MailCache, email: str, get_password: Callable[[], str | None],
                 get_contacts: Callable[[], dict[str, str]], post: Callable[..., None],
                 poll_seconds: int = 30, connect: Callable[[], Any] | None = None) -> None:
        super().__init__(daemon=True, name="inbox-watcher")
        self.cache, self.email = cache, email.lower()
        self.get_password, self.get_contacts, self.post = get_password, get_contacts, post
        self.poll_seconds = max(10, int(poll_seconds))
        self._connect_fn = connect
        self.wake, self.stop_evt = threading.Event(), threading.Event()
        self.last_ok = 0.0
        self.m: Any = None

    # -- control
    def check_now(self) -> None:
        self.wake.set()

    def stop(self) -> None:
        self.stop_evt.set()
        self.wake.set()

    def healthy(self, seconds: int = 180) -> bool:
        return self.is_alive() and time.time() - self.last_ok < seconds

    # -- connection
    def _connect(self) -> None:
        if self._connect_fn:
            self.m = self._connect_fn()
        else:
            self.m = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=60)
            try:
                self.m.login(self.email, self.get_password() or "")
            except imaplib.IMAP4.error as exc:
                raise AuthFailed(str(exc)) from exc
        folder = "INBOX"
        for line in self.m.list()[1] or []:
            s = line.decode(errors="ignore") if isinstance(line, bytes) else str(line)
            if "\\All" in s:
                mm = re.search(r'"([^"]+)"\s*$', s)
                folder = mm.group(1) if mm else s.split()[-1]
        if folder == "INBOX":
            self.post("log", "Gmail hides 'All Mail' from IMAP, so only the Inbox is watched. Turn on "
                             "'Show in IMAP' for All Mail in Gmail > Settings > Labels.", "warn")
        typ, _ = self.m.select(f'"{folder}"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f"cannot open {folder}")
        validity = (self.m.response("UIDVALIDITY")[1] or [b"0"])[0]
        tag = f"{self.email}|{folder}|{validity.decode() if isinstance(validity, bytes) else validity}"
        if self.cache.get("mailbox") != tag:
            self.cache.put("mailbox", tag)
            self.cache.put("last_uid", 0)
            self.cache.put("known", [])

    def _uids(self, *criteria: str) -> list[int]:
        typ, data = self.m.uid("SEARCH", None, *criteria)
        if typ != "OK":
            raise RuntimeError("mail search failed")
        return sorted(int(x) for x in (data[0] or b"").split()) if data else []

    def _fetch(self, uids: list[int], what: str) -> list[tuple[str, bytes]]:
        typ, data = self.m.uid("FETCH", ",".join(map(str, uids)), what)
        if typ != "OK":
            raise RuntimeError("mail fetch failed")
        out: list[tuple[str, bytes]] = []
        for part in data or []:
            if isinstance(part, tuple):
                out.append((part[0].decode(errors="ignore"), part[1]))
            elif isinstance(part, bytes) and out:  # attributes that follow the literal
                out[-1] = (out[-1][0] + " " + part.decode(errors="ignore"), out[-1][1])
        return out

    # -- main loop
    def run(self) -> None:
        backoff = 5
        while not self.stop_evt.is_set():
            try:
                self._connect()
                backoff = 5
                while not self.stop_evt.is_set():
                    self.sync_once()
                    self.last_ok = time.time()
                    self.post("watch", "ok")
                    self.wake.wait(self.poll_seconds)
                    self.wake.clear()
                    self.m.noop()
            except AuthFailed as exc:
                self.post("watch", "auth", str(exc))
                return
            except Exception as exc:
                self.post("watch", "retry", f"{type(exc).__name__}: {exc}")
                self.stop_evt.wait(backoff)
                backoff = min(backoff * 2, 300)
            finally:
                try:
                    self.m.logout()
                except Exception:
                    pass

    def sync_once(self) -> None:
        contacts = self.get_contacts()
        last, known = int(self.cache.get("last_uid", 0)), set(self.cache.get("known", []))
        if not last:
            days = [d for d in contacts.values() if d]
            since = date.fromisoformat(min(days)) - timedelta(days=1) if days else date.today() - timedelta(days=30)
            months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
            uids = self._uids("SINCE", f"{since.day:02d}-{months[since.month - 1]}-{since.year}")
            for i in range(0, len(uids), 250):
                if self.stop_evt.is_set():
                    return
                self.post("watch", "backfill", f"First scan {min(i + 250, len(uids))}/{len(uids)}")
                self._process(uids[i : i + 250], contacts, fresh=False)
                self.cache.put("last_uid", uids[min(i + 249, len(uids) - 1)])
            if not uids:
                everything = self._uids("ALL")
                self.cache.put("last_uid", everything[-1] if everything else 1)
            self.cache.put("known", sorted(contacts))
            self.post("backfill_done")
            return
        # contacts added later (for example an imported log): look up just those addresses
        new = sorted(set(contacts) - known)
        for c in new:
            if self.stop_evt.is_set():
                return
            old = [u for u in self._uids("OR", "FROM", f'"{c}"', "TO", f'"{c}"') if u <= last]
            if old:
                self._process(old, contacts, fresh=False)
        if new:
            self.cache.put("known", sorted(contacts))
        uids = [u for u in self._uids("UID", f"{last + 1}:*") if u > last]
        for i in range(0, len(uids), 250):
            self._process(uids[i : i + 250], contacts, fresh=True)
            self.cache.put("last_uid", uids[min(i + 249, len(uids) - 1)])

    # -- one batch
    def _process(self, uids: list[int], contacts: dict[str, str], fresh: bool) -> None:
        events: list[dict] = []
        want: list[dict] = []
        heads = self._fetch(uids, f"(UID X-GM-MSGID X-GM-THRID BODY.PEEK[HEADER.FIELDS ({_FIELDS})])")
        for meta, raw in heads:
            h = self._headers(meta, raw)
            if not h or self.cache.has(h["gmid"]):
                continue
            h["mine"] = h["from_addr"] == self.email
            if h["mine"]:
                hit = [a for a in h["to"] + h["cc"] if a in contacts]
                for a in hit:
                    self.cache.link_thread(h["thrid"], a)
                linked = hit or self.cache.thread_contacts(h["thrid"])
                if linked:
                    h["contact"] = linked[0]
                    want.append(h)
                continue
            if h["from_addr"].endswith("linkedin.com"):
                li = linkedin_event(h["subject"])
                if li:
                    events.append({"type": li[0], "name": li[1], "ts": h["ts"], "subject": h["subject"]})
                continue
            linked = self.cache.thread_contacts(h["thrid"])
            bounce = bool(re.match(r"(mailer-daemon|postmaster)@", h["from_addr"]))
            if h["from_addr"] in contacts:
                h["contact"] = h["from_addr"]
            elif linked:
                h["contact"] = linked[0]  # a colleague answered inside the thread
            elif bounce:
                h["contact"] = ""
            else:
                continue
            want.append(h)
        want.sort(key=lambda x: x["uid"])
        for i in range(0, len(want), 15):
            chunk = {h["uid"]: h for h in want[i : i + 15]}
            for meta, raw in self._fetch(list(chunk), f"(UID BODY.PEEK[]<0.{BODY_LIMIT}>)"):
                mm = re.search(r"\bUID (\d+)", meta)
                h = chunk.get(int(mm.group(1))) if mm else None
                if h:
                    ev = self._store(h, raw, contacts, fresh)
                    if ev:
                        events.append(ev)
        if events:
            self.post("mail", events, fresh)

    @staticmethod
    def _addrs(value: Any) -> list[str]:
        return [a.lower() for _, a in getaddresses([str(value or "")]) if "@" in a]

    def _headers(self, meta: str, raw: bytes) -> dict | None:
        uid, gmid, thrid = (re.search(p, meta) for p in (r"\bUID (\d+)", r"X-GM-MSGID (\d+)", r"X-GM-THRID (\d+)"))
        if not uid:
            return None
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        pairs = getaddresses([str(msg.get("From", ""))]) or [("", "")]
        try:
            dt = parsedate_to_datetime(str(msg.get("Date")))
            ts = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
        except Exception:
            ts = time.time()
        one = lambda n: re.sub(r"\s+", " ", str(msg.get(n, "") or "")).strip()
        return {
            "uid": int(uid.group(1)),
            "gmid": gmid.group(1) if gmid else one("Message-ID") or uid.group(1),
            "thrid": thrid.group(1) if thrid else one("References").split(" ")[0] or one("Message-ID"),
            "from_name": pairs[0][0] or pairs[0][1], "from_addr": pairs[0][1].lower(),
            "to": self._addrs(msg.get("To")), "cc": self._addrs(msg.get("Cc")),
            "reply_to": self._addrs(msg.get("Reply-To")),
            "subject": one("Subject"), "date": one("Date"), "ts": ts,
            "message_id": one("Message-ID"), "in_reply_to": one("In-Reply-To"), "references": one("References"),
            "auto-submitted": one("Auto-Submitted"), "precedence": one("Precedence"),
            "x-failed-recipients": one("X-Failed-Recipients"),
            "x-autoreply": one("X-Autoreply"), "x-autorespond": one("X-Autorespond"),
        }

    def _store(self, h: dict, raw: bytes, contacts: dict[str, str], fresh: bool) -> dict | None:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        body = message_text(msg)
        try:
            files = [p.get_filename() for p in msg.iter_attachments() if p.get_filename()]
        except Exception:
            files = []
        kind = "SENT" if h["mine"] else classify_message(h, body)
        if kind in ("BOUNCE", "BOUNCE_DELAY"):
            failed = self._addrs(h["x-failed-recipients"])
            low = raw.decode("utf-8", "ignore").lower()
            hits = [a for a in failed if a in contacts] or [
                c for c in contacts if re.search(r"(?<![\w.+-])" + re.escape(c) + r"(?![\w-])", low)]
            if hits:
                h["contact"] = hits[0]
            elif failed or not h["contact"]:
                return None  # a bounce for somebody who is not one of your contacts
        m = {
            "gmid": h["gmid"], "thrid": h["thrid"], "contact": h["contact"], "mine": h["mine"], "kind": kind,
            "from_name": h["from_name"], "from_addr": h["from_addr"], "subject": h["subject"], "ts": h["ts"],
            "body": body[:40_000],
            "unread": int(fresh and not h["mine"] and kind != "BOUNCE_DELAY"),
            "headers": {
                "date": h["date"], "subject": h["subject"], "message_id": h["message_id"],
                "in_reply_to": h["in_reply_to"], "references": h["references"], "from": [h["from_addr"]],
                "reply_to": h["reply_to"], "to": h["to"], "cc": h["cc"], "attachments": files,
            },
        }
        self.cache.add(m)
        if h["mine"]:
            if h["in_reply_to"]:
                return None
            return {"type": "LINK", "contact": h["contact"], "message_id": h["message_id"], "subject": h["subject"]}
        return {"type": kind, "contact": h["contact"], "msg": m}
