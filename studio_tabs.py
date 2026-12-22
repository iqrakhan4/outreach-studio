"""The new tabs: Today, Inbox, Jobs, LinkedIn, Referrals. Mixed into App in outreach_studio.py."""

from __future__ import annotations

import json
import re
import sys
import tkinter as tk
import urllib.parse
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

import people as ppl
import smart_dates as sd
from mail_engine import HUMAN, KINDS, InboxWatcher, MailCache, strip_quoted

QUICK = {
    "Thank you": "Hi {first},\n\nThank you for getting back to me. I really appreciate your help and consideration.",
    "Shared my profile": "Hi {first},\n\nThank you for sharing my profile with the relevant recruitment team. I really appreciate your help and consideration.",
    "Send resume + job link": "Hi {first},\n\nThank you for getting back to me.\n\nHere's the opportunity I was referring to:\n\nRole: [Job title]\nJob ID: [Job ID]\nJob link: [Official link]\n\nI've attached my updated resume for your reference. I really appreciate your help.",
    "Call / interview": "Hi {first},\n\nThank you for getting back to me. I'd be glad to speak with you.\n\nI'm available on [day and time]. Please let me know if that works, or share a time that suits you better.",
    "Referral offer": "Hi {first},\n\nThank you so much for offering to refer me. I really appreciate it.\n\nRole: [Job title]\nJob ID: [Job ID]\nJob link: [Official link]\n\nI've attached my resume for your reference. Please let me know if you need anything else from me.",
    "No openings now": "Hi {first},\n\nThank you for getting back to me and considering my profile. I appreciate you keeping it in mind for any suitable opportunities in the future.",
    "Asked to wait": "Hi {first},\n\nThank you for the update. I'll wait to hear from you.",
    "Check in": "Hi {first},\n\nI hope you're doing well. I wanted to check in on the update you mentioned earlier. "
                "Please let me know if you need anything else from me.\n\nThank you for your time.",
    "Back from leave": "Hi {first},\n\nWelcome back, I hope you had a good break. I wanted to check in on the update you mentioned "
                       "before your leave. Please let me know if you need anything else from me.\n\nThank you for your time.",
}
QUICK_FOR = {"INTERVIEW": "Call / interview", "REFERRAL": "Referral offer", "RESUME_REQUEST": "Send resume + job link",
             "PROFILE_SHARED": "Shared my profile", "NO_OPENING": "No openings now", "REJECTED": "No openings now",
             "WAIT": "Asked to wait", "REDIRECT": "Thank you"}
ASK = ("Hi {first},\n\nHope you're doing well. I came across the [role] opening at {company} and I'm really interested in it.\n\n"
       "Job ID: [Job ID]\nLink: [Job link]\n\nWould you be comfortable referring me, or pointing me to the recruiter handling it? "
       "I can share my updated resume and anything else you need.\n\nThank you for your time.\n\nRegards,\n{sender}")


def given_name(full: str) -> str:
    full = re.sub(r"\(.*?\)|\bvia\b.*", "", full).strip(" '\"")
    if "@" in full or not full:
        return "there"
    if "," in full:  # 'Bhadra, Dipankar'
        full = full.split(",", 1)[1].strip() or full
    return full.split()[0].title() if full.split()[0].isupper() else full.split()[0]


def when(ts: float) -> str:
    d, t = datetime.fromtimestamp(ts), datetime.now()
    return d.strftime("%H:%M") if d.date() == t.date() else d.strftime("%d %b")


class SmartTabs:
    # ================================================================== start-up
    @property
    def core(self):
        return sys.modules[type(self).__module__]

    def init_smart(self) -> None:
        d = self.core.APP_DIR
        self.cache = MailCache(d / "mail_cache.db")
        self.people_file, self.jobs_file = d / "people.json", d / "jobs_store.json"
        self.pp = ppl.People(self.core.read_json(self.people_file, {}))
        self.jobs: dict[str, dict] = self.core.read_json(self.jobs_file, {}).get("jobs", {})
        self.jobs_meta: dict = self.core.read_json(self.jobs_file, {}).get("meta", {})
        self.portal_dir = d / "career_portal_monitor"
        self.watcher: InboxWatcher | None = None
        self.refs: list[dict] = []
        self.refs_stale = True
        self.pinged: set[str] = set()
        # jobs saved by the old check were never read properly (many were company service pages): drop them
        self.jobs = {k: j for k, j in self.jobs.items() if j.get("verdict") or (
            j["status"] == "applied" and re.search(r"job|career|requisition|opening|vacanc", j["url"], re.I))}
        self.i_open: tuple | None = None
        self.i_drafts: dict[str, str] = {}
        self.toast_win: tk.Toplevel | None = None
        self.jobs_new = 0

    def first_run(self) -> None:
        """Bring in linkedin_notes.txt once, when the tracker is still empty."""
        notes = self.core.APP_DIR / "linkedin_notes.txt"
        if not self.people_file.exists() and notes.exists():
            self._take_notes(notes.read_text(encoding="utf-8"))

    def excluded_names(self) -> list[str]:
        f = self.core.APP_DIR / "excluded_people.txt"
        lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
        return [ln.split(" - ")[0].strip() for ln in lines if ln.strip() and not ln.startswith("#")]

    def save_people(self) -> None:
        self.core.write_json_atomic(self.people_file, self.pp.to_dict())
        self.refs_stale = True

    def save_jobs(self) -> None:
        self.core.write_json_atomic(self.jobs_file, {"meta": self.jobs_meta, "jobs": self.jobs})

    # ================================================================== watcher
    def watch_contacts(self) -> dict[str, str]:
        out = {c.email.lower(): "" for c in list(self.store.contacts)}
        for em, e in list(self.sent.entries.items()):
            d = self.core.parse_day(e.get("sent_at") or e.get("sent_date"))
            out[em] = d.isoformat() if d else ""
        return out

    def start_watcher(self) -> None:
        if self.watcher and self.watcher.is_alive():
            self.watcher.check_now()
            return
        if not self.ensure_password():
            self.watch_lbl.config(text="Inbox not connected. Click to connect", fg="#FCA5A5")
            return
        self.watch_lbl.config(text="Inbox: connecting...", fg="#FCD34D")
        self.watcher = InboxWatcher(self.cache, self.S["sender_email"], lambda: self.password, self.watch_contacts,
                                    self.post, int(self.S["poll_seconds"]))
        self.watcher.start()

    def restart_watcher(self) -> None:
        if self.watcher:
            self.watcher.stop()
            self.watcher = None
        self.start_watcher()

    def watcher_fresh(self) -> bool:
        return bool(self.watcher and self.watcher.healthy())

    def smart_message(self, kind: str, rest: list) -> None:
        if kind == "watch":
            state = rest[0]
            if state == "ok":
                self.watch_lbl.config(text=f"Inbox live, checked {datetime.now():%H:%M}", fg="#86EFAC")
            elif state == "backfill":
                self.watch_lbl.config(text=rest[1], fg="#FCD34D")
            elif state == "auth":
                self.password = None
                self.watch_lbl.config(text="Gmail login refused. Click to retry", fg="#FCA5A5")
                self.log_line(f"Gmail login refused: {rest[1]}. Use an App Password and turn IMAP on in Gmail settings.", "bad")
            else:
                self.watch_lbl.config(text="Inbox offline, retrying", fg="#FCA5A5")
                self.log_line(f"Inbox connection lost, retrying by itself: {rest[1]}", "warn")
        elif kind == "mail":
            self.apply_mail(*rest)
        elif kind == "backfill_done":
            convs = self.cache.conversations()
            real = sum(1 for c in convs if c["kind"] in HUMAN)
            self.log_line(f"First inbox scan finished: {real} people replied, "
                          f"{sum(1 for c in convs if c['needs_answer'])} waiting for your answer.", "ok")
            wrong = sum(1 for c in convs if self.false_reply(c))
            if wrong:
                self.log_line(f"{wrong} people are marked replied but only sent an automatic answer. Inbox > 'Wrongly marked replied' > "
                              "select them > 'Not a real reply' puts them back into follow-ups.", "warn")
            self.refresh_all()
        elif kind == "jobs_part":
            self._jobs_take(*rest)
        elif kind == "jobs":
            self._jobs_done()

    def apply_mail(self, events: list[dict], fresh: bool) -> None:
        alerts: list[tuple[str, str, str]] = []
        log_dirty = people_dirty = False
        with self.sent.lock:  # a send may be saving the log at this moment
            for ev in events:
                t = ev["type"]
                if t in ("LI_ACCEPTED", "LI_MESSAGE"):
                    p, changed = self.pp.linkedin_event(t, ev["name"], date.fromtimestamp(ev["ts"]))
                    people_dirty |= changed
                    if changed and fresh:
                        alerts.append((p["name"], KINDS[t][0], "li:" + ppl.person_key(p)))
                    continue
                e = self.sent.entries.get(ev["contact"])
                if t == "LINK":
                    if e is not None and not e.get("thread_message_id") and ev["message_id"]:
                        same = self.core.norm_subject(ev["subject"]) == self.core.norm_subject(e.get("subject"))
                        if same or not e.get("subject"):
                            e.update(thread_message_id=ev["message_id"], thread_subject=ev["subject"], thread_status="exact")
                            log_dirty = True
                    continue
                m = ev["msg"]
                if e is not None and t == "AUTO_REPLY":  # 'on leave till 5 Jan': hold the follow-up until they are back
                    back, why = sd.when_to_write(strip_quoted(m["body"]), date.fromtimestamp(m["ts"]))
                    if back and why.startswith("Back") and back.isoformat() > (e.get("back_on") or ""):
                        e["back_on"], log_dirty = back.isoformat(), True
                if e is not None and t in HUMAN:  # they answered by email: stop chasing them on LinkedIn
                    p = self.pp.find(e.get("name", "")) if e.get("name") else None
                    if p and p["stage"] in ("to_invite", "invited", "accepted", "messaged"):
                        p.update(stage="on_hold", next_date="", note=f"Replied by email on {date.fromtimestamp(m['ts']):%d %b}. Answer in the Inbox.")
                        self.pp.log(p, "replied by email", date.fromtimestamp(m["ts"]))
                        people_dirty = True
                if e is not None:
                    if t == "BOUNCE" and not e.get("bounced"):
                        e["bounced"] = log_dirty = True
                    elif t == "LEFT_COMPANY":
                        e["stop_reason"], log_dirty = "left the company", True
                    elif t in HUMAN:
                        e.update(replied=True, replied_at=m["headers"]["date"], reply_details=m["headers"], reply_kind=t)
                        log_dirty = True
                if fresh and t not in ("AUTO_REPLY", "BOUNCE_DELAY"):
                    who = m["from_name"] if t in HUMAN else (e or {}).get("name", m["contact"])
                    alerts.append((who, KINDS[t][0], m["contact"]))
        if log_dirty:
            self.sent.save()
        if people_dirty:
            self.save_people()
        self.refs_stale = True
        if fresh or log_dirty or people_dirty:
            self.refresh_all()
        for name, label, _ in alerts:
            self.log_line(f"{name}: {label}", "ok")
        if alerts:
            self.toast(alerts)

    def toast(self, alerts: list[tuple[str, str, str]]) -> None:
        """Small corner notice. Click it to open the conversation."""
        if self.toast_win is not None and self.toast_win.winfo_exists():
            self.toast_win.destroy()
        w = self.toast_win = tk.Toplevel(self)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        text = "\n".join(f"{n}:  {k}" for n, k, _ in alerts[:4]) + (f"\nand {len(alerts) - 4} more" if len(alerts) > 4 else "")
        box = tk.Label(w, text=text, bg=self.core.P["header"], fg="white", font=self.fb, justify="left", padx=18, pady=14)
        box.pack()
        target = alerts[0][2]

        def go(_e=None) -> None:
            w.destroy()
            self.deiconify()
            self.lift()
            self.open_li(target[3:]) if target.startswith("li:") else self.open_conversation(target)

        box.bind("<Button-1>", go)
        w.update_idletasks()
        w.geometry(f"+{w.winfo_screenwidth() - w.winfo_reqwidth() - 24}+{w.winfo_screenheight() - w.winfo_reqheight() - 70}")
        w.after(9000, lambda: w.winfo_exists() and w.destroy())
        self.bell()

    def refresh_smart(self) -> None:
        self.refresh_inbox()
        self.refresh_li()
        self.refresh_refs()
        self.refresh_jobs()
        self.refresh_today()

    def copy(self, text: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)
        self.update_idletasks()

    def _split(self, tab: ttk.Frame, key: str, frac: float) -> tuple[ttk.Frame, ttk.Frame]:
        pan = ttk.PanedWindow(tab, orient="horizontal")
        pan.pack(fill="both", expand=True, pady=8)
        left, right = ttk.Frame(pan), ttk.Frame(pan)
        pan.add(left, weight=3)
        pan.add(right, weight=2)
        self.panes.append((key, pan, frac))
        return left, self.card(right, fill="both", expand=True, padx=(10, 0))

    def _bar(self, parent, items, side: str = "top", pady=(6, 0), card: bool = False) -> ttk.Frame:
        f = ttk.Frame(parent, style="Card.TFrame" if card else "TFrame")
        for text, cmd, sty in items:
            ttk.Button(f, text=text, command=cmd, style=sty or "TButton").pack(side="left", padx=(0, 4))
        f.pack(side=side, fill="x", pady=pady)
        return f

    def _combo(self, parent, values: list[str], cb, width: int = 16) -> tk.StringVar:
        v = tk.StringVar(value=values[0])
        c = ttk.Combobox(parent, textvariable=v, values=values, state="readonly", width=width)
        c.pack(side="left", padx=(0, 4))
        c.bind("<<ComboboxSelected>>", lambda e: cb())
        return v

    def _search(self, parent, cb, width: int = 18) -> tk.StringVar:
        v = tk.StringVar()
        v.trace_add("write", lambda *a: cb())
        ttk.Label(parent, text="Search").pack(side="left", padx=(6, 2))
        ttk.Entry(parent, textvariable=v, width=width).pack(side="left", padx=2)
        return v

    # ================================================================== TODAY
    def _build_today(self) -> None:
        c = self.card(self.t_today, fill="both", expand=True, pady=8)
        self.d_head = ttk.Label(c, text="", style="H.TLabel")
        self.d_head.pack(anchor="w")
        ttk.Label(c, text="Everything that needs you today, most urgent first. Double-click a row to open it.",
                  style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
        self.d_tree = self.tree(c, [("do", "What to do", 210), ("name", "Who", 190), ("dom", "Company", 150),
                                    ("subject", "Details", 430), ("at", "When", 80)], height=18)
        self.d_tree.refresh_cb = self.refresh_today
        self.d_tree.bind("<Double-1>", lambda e: self.open_today())
        self.d_tree.bind("<Return>", lambda e: self.open_today())
        self.d_tree.pack(fill="both", expand=True)

    def refresh_today(self) -> None:
        today = self.core.today()
        rows: list[tuple[str, tuple, Any]] = []
        answers = [c for c in self.cache.conversations() if c["needs_answer"]]
        hot = {"hot": "due", "good": "ok"}
        for c in sorted(answers, key=lambda c: (KINDS[c["kind"]][1] != "hot", -c["ts"])):
            m = c["msg"]
            rows.append(("mail:" + c["contact"], ("Answer: " + KINDS[c["kind"]][0], m["from_name"], ppl.company_from_email(c["contact"]),
                         self.snippet(m), when(c["ts"])), hot.get(KINDS[c["kind"]][1], "muted")))
        waits = [r for r in self.mail_reminders() if r["due"] <= today.isoformat()]
        for r in waits:
            e = self.sent.entries.get(r["contact"], {})
            rows.append(("mail:" + r["contact"], ("Email: check in" + (" (final)" if r["checkins"] else ""), e.get("name") or r["msg"]["from_name"],
                         ppl.company_from_email(r["contact"]), r["why"], self.core.parse_day(r["due"]).strftime("%d %b")), "due"))
        due = self.pp.due(today)
        order = {"replied": 0, "accepted": 1, "on_hold": 2, "messaged": 3, "invited": 4}
        for p in sorted(due, key=lambda p: (order.get(p["stage"], 9), p["next_date"])):
            rows.append(("li:" + ppl.person_key(p), (f"{p['channel']}: {self.pp.next_step(p)}", p["name"] or "(name missing)", p["company"],
                         p["note"] or p["role"], self.core.parse_day(p["next_date"]).strftime("%d %b")),
                         "due" if p["stage"] in ("replied", "accepted") else "approved"))
        n_inv = sum(1 for p in self.pp.items.values() if p["stage"] == "to_invite")
        if n_inv:
            rows.append(("tab:li", (f"Send {n_inv} connection note(s)", "", "", "LinkedIn tab, To invite", ""), "approved"))
        n_fu = sum(1 for e in list(self.sent.entries.values()) if self.core.followup_state(e, self.S)[0] == "due")
        if n_fu:
            rows.append(("tab:fu", (f"{n_fu} email follow-up(s) due", "", "", "Review and approve on the Follow-ups tab", ""), "approved"))
        new = [(k, j) for k, j in self.jobs.items() if j["status"] == "new"]
        for k, j in sorted(new, key=lambda kj: (not self._warm(kj[1]["company"]), kj[1]["company"])):
            warm = self._warm(j["company"])
            rows.append(("job:" + k, ("New job" + (": you know people here" if warm else ""), ", ".join(w["name"] for w in warm[:2] if w["name"]),
                         j["company"], f"{j['title']} ({j['location']})", j["first_seen"][5:]), "ok" if warm else "muted"))
        self.fill_tree(self.d_tree, rows)
        self.d_head.config(text=f"{len(answers)} email(s) to answer    {len(waits)} email check-in(s)    {len(due)} LinkedIn due    "
                                f"{n_fu} email follow-up(s) due    {len(new)} new job(s)")

    def mail_reminders(self) -> list[dict]:
        return self.cache.reminders(self.core.today(), sd.add_workdays, sd.when_to_write)

    def ping_due(self) -> None:
        """Runs every 10 minutes: one corner notice for people who became due today and were not announced yet."""
        today = self.core.today().isoformat()
        new = []
        for r in self.mail_reminders():
            key = f"{today}|m|{r['contact']}"
            if r["due"] <= today and key not in self.pinged:
                self.pinged.add(key)
                e = self.sent.entries.get(r["contact"], {})
                new.append((e.get("name") or r["msg"]["from_name"], "check in today", r["contact"]))
        for p in self.pp.due(self.core.today()):
            key = f"{today}|l|{ppl.person_key(p)}"
            if key not in self.pinged and p["stage"] in ("replied", "accepted", "on_hold"):
                self.pinged.add(key)
                new.append((p["name"] or p["company"], self.pp.next_step(p).lower(), "li:" + ppl.person_key(p)))
        if new:
            self.refresh_today()
            self.toast(new)
        self.after(10 * 60 * 1000, self.ping_due)

    def open_today(self) -> None:
        ids = self.sel_ids(self.d_tree)
        if not ids:
            return
        kind, _, key = ids[0].partition(":")
        if kind == "mail":
            self.open_conversation(key)
        elif kind == "li":
            self.open_li(key)
        elif kind == "tab":
            self.nb.select(self.t_li if key == "li" else self.t_fu)
            if key == "li":
                self.p_filter.set("To invite")
                self.refresh_li()
        elif kind == "job":
            self.nb.select(self.t_jobs)
            self.j_filter.set("New")
            self.refresh_jobs()
            if self.j_tree.exists(key):
                self.j_tree.selection_set(key)
                self.j_tree.see(key)

    # ================================================================== INBOX
    @staticmethod
    def snippet(m: dict, n: int = 150) -> str:
        return re.sub(r"\s+", " ", strip_quoted(m["body"]) or m["subject"])[:n]

    def _build_inbox(self) -> None:
        left, c = self._split(self.t_inbox, "i", 0.47)
        top = ttk.Frame(left)
        top.pack(fill="x", pady=(0, 4))
        self.i_filter = self._combo(top, ["Real replies", "Needs your answer", "Waiting on them", "Unread", "Auto-replies", "Wrongly marked replied", "Bounced / left", "All"], self.refresh_inbox, 21)
        self.i_search = self._search(top, self.refresh_inbox)
        self.i_count = ttk.Label(top, text="")
        self.i_count.pack(side="right")
        self._bar(left, [("Check now", self.check_replies_clicked, ""), ("Mark as dealt with", self.inbox_handled, ""),
                         ("Not a real reply", self.inbox_not_reply, "")], side="bottom")
        self.i_tree = self.tree(left, [("name", "From", 125), ("kind", "What it is", 140), ("dom", "Company", 85),
                                       ("subject", "Message", 190), ("at", "When", 58)], height=18)
        self.i_tree.tag_configure("unread", font=self.fb)
        self.i_tree.refresh_cb = self.refresh_inbox
        self.i_tree.bind("<<TreeviewSelect>>", lambda e: self.show_inbox())
        self.i_tree.pack(fill="both", expand=True)

        self.i_title = ttk.Label(c, text="Select a conversation", style="H.TLabel")
        self.i_title.pack(anchor="w")
        self.i_hint = ttk.Label(c, text="", style="Card.TLabel", font=self.fb, foreground=self.core.P["accent"])
        self.i_hint.pack(anchor="w", pady=(0, 6))
        self.i_cc, self.i_to = tk.StringVar(), tk.StringVar()
        bar = self._bar(c, [("Send reply", self.inbox_send, "Accent.TButton"), ("Remind me in...", self.inbox_remind, ""),
                            ("No more reminders", self.inbox_stop, "")], side="bottom", card=True)
        self.i_attach = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Attach resume", variable=self.i_attach).pack(side="left", padx=8)
        self.i_text = self.text_widget(c, 7)
        self.i_text.pack(side="bottom", fill="x", pady=(4, 0))
        quick = ttk.Frame(c, style="Card.TFrame")
        quick.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Label(quick, text="Start from", style="Card.TLabel").pack(side="left", padx=(0, 4))
        self.i_quick = self._combo(quick, ["(choose)"] + list(QUICK), self.inbox_quick, 24)
        ttk.Label(quick, text="Signature is added for you", style="Muted.TLabel").pack(side="left", padx=6)
        for label, var in (("Cc", self.i_cc), ("To", self.i_to)):
            r = ttk.Frame(c, style="Card.TFrame")
            r.pack(side="bottom", fill="x", pady=1)
            ttk.Label(r, text=label, style="Card.TLabel", width=4).pack(side="left")
            ttk.Entry(r, textvariable=var).pack(side="left", fill="x", expand=True)
        self.i_view = self.text_widget(c, 10)
        self.i_view.pack(fill="both", expand=True)
        for tag, bg in (("me", "#E0E7FF"), ("them", "#DCFCE7"), ("auto", "#F3F4F6")):
            self.i_view.tag_configure(tag, background=bg, font=self.fb, spacing1=10, lmargin1=4)
        self.i_view.tag_configure("body", spacing1=5, spacing3=5, lmargin1=4, lmargin2=4)
        self.i_view.config(state="disabled")

    def refresh_inbox(self) -> None:
        convs = self.cache.conversations()
        waits = {r["contact"]: r for r in self.mail_reminders()}
        f, q, rows = self.i_filter.get(), self.i_search.get().lower().strip(), []
        for c in convs:
            k, m = c["kind"], c["msg"]
            keep = {"Real replies": k in HUMAN, "Needs your answer": c["needs_answer"], "Unread": c["unread"] > 0,
                    "Waiting on them": c["contact"] in waits,
                    "Wrongly marked replied": self.false_reply(c),
                    "Auto-replies": k in ("AUTO_REPLY", "BOUNCE_DELAY"), "Bounced / left": k in ("BOUNCE", "LEFT_COMPANY")}.get(f, True)
            snip = self.snippet(m)
            e = self.sent.entries.get(c["contact"], {})
            if not keep or (q and q not in f"{m['from_name']} {c['contact']} {e.get('name', '')} {m['subject']} {m['body']}".lower()):
                continue
            who = m["from_name"] if k in HUMAN else e.get("name", c["contact"])
            colour = {"hot": "due", "good": "ok", "bad": "bad"}.get(KINDS[k][1], "muted")
            label, w = KINDS[k][0], waits.get(c["contact"])
            if w and not c["needs_answer"]:
                label = f"Check in {self.core.parse_day(w['due']):%d %b}"
                colour = "due" if w["due"] <= self.core.today().isoformat() else "approved"
            rows.append((c["contact"], (who, label, ppl.company_from_email(c["contact"]), snip, when(c["ts"])),
                         (colour, "unread") if c["unread"] else colour))
        self.fill_tree(self.i_tree, rows)
        unread = sum(1 for c in convs if c["unread"] and c["kind"] in HUMAN)
        self.nb.tab(self.t_inbox, text=f"  Inbox ({unread})  " if unread else "  Inbox  ")
        self.i_count.config(text=f"{len(rows)} shown | {sum(1 for c in convs if c['needs_answer'])} to answer")

    def false_reply(self, conv: dict) -> bool:
        """Marked as replied in the log, but Gmail only holds an automatic answer."""
        return conv["kind"] in ("AUTO_REPLY", "BOUNCE_DELAY") and bool(self.sent.entries.get(conv["contact"], {}).get("replied"))

    def open_conversation(self, contact: str) -> None:
        self.nb.select(self.t_inbox)
        if not self.i_tree.exists(contact):
            self.i_search.set("")
            self.i_filter.set("All")
            self.refresh_inbox()
        if self.i_tree.exists(contact):
            self.i_tree.selection_set(contact)
            self.i_tree.see(contact)
            self.show_inbox()

    def show_inbox(self) -> None:
        ids = self.sel_ids(self.i_tree)
        if not ids:
            return
        contact = ids[0]
        msgs = self.cache.conversation(contact)
        if self.i_open == (contact, len(msgs)):
            return
        switched = not self.i_open or self.i_open[0] != contact
        if switched and self.i_open:
            self.i_drafts[self.i_open[0]] = self.i_text.get("1.0", "end-1c")
        self.i_open = (contact, len(msgs))
        conv = next((c for c in self.cache.conversations() if c["contact"] == contact), None)
        if not conv:
            return
        m, e = conv["msg"], self.sent.entries.get(contact, {})
        self.i_title.config(text=f"{e.get('name') or m['from_name']}   <{contact}>")
        wait = next((r for r in self.mail_reminders() if r["contact"] == contact), None)
        if wait and not conv["needs_answer"]:
            self.i_hint.config(text=f"Waiting on them. {wait['why']}. Check in on {self.core.parse_day(wait['due']):%a %d %b}.")
        else:
            self.i_hint.config(text=f"{KINDS[conv['kind']][0]}. {KINDS[conv['kind']][2]}")
        v = self.i_view
        v.config(state="normal")
        v.delete("1.0", "end")
        for x in msgs:
            tag = "me" if x["mine"] else ("them" if x["kind"] in HUMAN else "auto")
            kind = "" if x["mine"] else f"   [{KINDS[x['kind']][0]}]"
            v.insert("end", f" {'You' if x['mine'] else x['from_name']}   {datetime.fromtimestamp(x['ts']):%d %b %Y, %H:%M}{kind}\n", tag)
            files = x["headers"].get("attachments") or []
            v.insert("end", (strip_quoted(x["body"]) or "(no text)") + (f"\nAttached: {', '.join(files)}" if files else "") + "\n", "body")
        v.config(state="disabled")
        v.see("end")
        if switched:
            h, me = m["headers"], self.S["sender_email"].lower()
            to = list(dict.fromkeys(h["reply_to"] or h["from"])) if conv["kind"] in HUMAN else [contact]
            self.i_to.set(", ".join(to))
            self.i_cc.set(", ".join(a for a in dict.fromkeys(h["to"] + h["cc"]) if a not in to and a != me))
            self.i_text.delete("1.0", "end")
            self.i_text.insert("1.0", self.i_drafts.get(contact, ""))
            due_now = wait and not conv["needs_answer"] and wait["due"] <= self.core.today().isoformat()
            self.i_quick.set(("Back from leave" if wait["why"].startswith("Back") else "Check in") if due_now else QUICK_FOR.get(conv["kind"], "(choose)"))
            self.i_attach.set(conv["kind"] in ("RESUME_REQUEST", "REFERRAL"))
            if not self.i_drafts.get(contact, "").strip() and (conv["needs_answer"] or due_now):
                self.inbox_quick()
        if conv["unread"]:
            self.cache.mark_read(contact)
            self.after(50, self.refresh_inbox)

    def _open_msg(self) -> dict | None:
        conv = next((c for c in self.cache.conversations() if self.i_open and c["contact"] == self.i_open[0]), None)
        return conv["msg"] if conv else None

    def inbox_quick(self) -> None:
        m, tpl = self._open_msg(), QUICK.get(self.i_quick.get())
        if m and tpl:
            self.i_text.delete("1.0", "end")
            self.i_text.insert("1.0", tpl.replace("{first}", given_name(m["from_name"])))

    def inbox_handled(self) -> None:
        for c in self.sel_ids(self.i_tree):
            self.cache.set_handled(c)
        self.refresh_smart()

    def inbox_not_reply(self) -> None:
        for c in self.sel_ids(self.i_tree):
            for m in self.cache.conversation(c):
                if not m["mine"] and m["kind"] in HUMAN:
                    self.cache.set_kind(m["gmid"], "AUTO_REPLY")
            if c in self.sent.entries:
                self.sent.entries[c]["replied"] = False
                self.log_line(f"{self.sent.entries[c].get('name', c)}: marked as not a real reply. Follow-ups can continue.", "info")
        self.i_open = None
        self.refs_stale = True
        self.sent.save()
        self.refresh_all()

    def inbox_remind(self) -> None:
        """Your own date for this conversation. It holds until a new message arrives in it."""
        contacts = self.sel_ids(self.i_tree)
        days = contacts and simpledialog.askinteger("Remind me", "Remind me to check in after how many days?", minvalue=1, maxvalue=120,
                                                    initialvalue=5, parent=self)
        if not days:
            return
        due = (self.core.today() + timedelta(days=days)).isoformat()
        for c in contacts:
            self.cache.set_reminder(c, due, "Your reminder")
        self.log_line(f"Reminder set for {len(contacts)} conversation(s) on {self.core.parse_day(due):%a %d %b}.", "ok")
        self.i_open = None
        self.refresh_smart()

    def inbox_stop(self) -> None:
        for c in self.sel_ids(self.i_tree):
            self.cache.set_reminder(c, stop=True)
        self.log_line("No more reminders for the selected conversation(s), until they write again.", "info")
        self.i_open = None
        self.refresh_smart()

    def inbox_send(self) -> None:
        m = self._open_msg()
        if not m:
            return
        C, contact = self.core, m["contact"]
        e, body = self.sent.entries.get(contact), self.i_text.get("1.0", "end-1c").strip()
        to, bad1 = C.parse_recipients(self.i_to.get())
        cc, bad2 = C.parse_recipients(self.i_cc.get())
        cc = [a for a in cc if a.casefold() not in {t.casefold() for t in to}]
        attach = self.i_attach.get()
        problem = (
            "This person is not in your Sent log, so there is no thread to reply to." if e is None
            else "This address bounced." if e.get("bounced")
            else "Write a message first." if not body
            else "Fill in the [brackets] first." if re.search(r"\[[^\[\]\n]*\]|\{[^{}\n]*\}", body)
            else "Check these addresses: " + ", ".join(bad1 + bad2) if bad1 or bad2
            else "Add a To address." if not to
            else f"Resume not found: {C.resume_file(self.S)}" if attach and not C.resume_file(self.S).is_file()
            else "")
        if problem:
            messagebox.showinfo("Not sent", problem)
            return
        warn = "\n\nNote: the text mentions an attachment but 'Attach resume' is off." if not attach and re.search(r"\battach", body, re.I) else ""
        subj = m["subject"] if re.match(r"\s*re\s*:", m["subject"], re.I) else "Re: " + m["subject"]
        if not messagebox.askyesno("Send this reply?", f"To: {', '.join(to)}\nCc: {', '.join(cc) or '(none)'}\nSubject: {subj}\n"
                                                       f"Resume: {'attached' if attach else 'not attached'}{warn}\n\n{body[:500]}"):
            return
        e.update(replied=True, reply_details=m["headers"])
        g, paras = C.split_message(body)
        self.run_jobs([C.Job("reply", contact, e.get("name", contact), subj, g, paras, attach, to_addrs=to, cc_addrs=cc)])

    def reply_sent(self, contact: str) -> None:
        """Called after a reply really went out."""
        self.cache.set_handled(contact)
        self.i_drafts.pop(contact, None)
        if self.i_open and self.i_open[0] == contact:
            self.i_text.delete("1.0", "end")

    # ================================================================== JOBS
    def _build_jobs(self) -> None:
        c = self.card(self.t_jobs, fill="both", expand=True, pady=8)
        top = ttk.Frame(c, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 6))
        ttk.Button(top, text="Check portals now", style="Accent.TButton", command=self.scan_jobs).pack(side="left", padx=(0, 6))
        ttk.Button(top, text="Portals...", command=self.portals_window).pack(side="left", padx=(0, 10))
        self.j_filter = self._combo(top, ["New", "Needs a look", "Applied", "Ignored", "All"], self.refresh_jobs, 12)
        self.j_search = tk.StringVar()
        self.j_search.trace_add("write", lambda *a: self.refresh_jobs())
        ttk.Entry(top, textvariable=self.j_search, width=20).pack(side="left", padx=4)
        self.j_info = ttk.Label(top, text="", style="Muted.TLabel")
        self.j_info.pack(side="right")
        ttk.Label(c, text="New = the job description was read and fits: Mumbai or Pune, full time, asks for at most 1 year, uses your skills. "
                          "Needs a look = a real posting that does not say the experience or barely has a description.",
                  style="Muted.TLabel", wraplength=1200).pack(anchor="w", pady=(0, 4))
        self._bar(c, [("Open job page", self.job_open, "Accent.TButton"),
                      ("Mark applied", lambda: self.job_status("applied"), ""), ("Ignore", lambda: self.job_status("ignored"), ""),
                      ("Back to new", lambda: self.job_status("new"), "")], side="bottom", card=True)
        self.j_tree = self.tree(c, [("st", "Status", 80), ("dom", "Company", 160), ("name", "Role", 250), ("loc", "Location", 150),
                                    ("posted", "Posted", 85), ("know", "People you know there", 170), ("why", "What the description says", 330)], mode="extended", height=18)
        self.j_tree.refresh_cb = self.refresh_jobs
        self.j_tree.bind("<Double-1>", lambda e: self.job_open())
        self.j_tree.pack(fill="both", expand=True)

    def _warm(self, company: str) -> list[dict]:
        self._ensure_refs()
        return ppl.warm_at(company, self.refs, self.pp)

    def refresh_jobs(self) -> None:
        f, q, rows = {"needs a look": "check"}.get(self.j_filter.get().lower(), self.j_filter.get().lower()), self.j_search.get().lower().strip(), []
        for k, j in sorted(self.jobs.items(), key=lambda kj: kj[1]["first_seen"], reverse=True):
            if (f != "all" and j["status"] != f) or (q and q not in f"{j['company']} {j['title']} {j['location']}".lower()):
                continue
            warm = self._warm(j["company"])
            names = ", ".join(w["name"] for w in warm[:3] if w["name"]) + (f" +{len(warm) - 3}" if len(warm) > 3 else "")
            rows.append((k, ("maybe closed" if j.get("gone") else {"check": "look"}.get(j["status"], j["status"]), j["company"], j["title"], j["location"], j.get("posted", ""),
                             names, "; ".join(j["reasons"])), "muted" if j.get("gone") or j["status"] == "ignored" else "ok" if warm else "approved"))
        self.fill_tree(self.j_tree, rows)
        n = sum(1 for j in self.jobs.values() if j["status"] == "new")
        self.nb.tab(self.t_jobs, text=f"  Jobs ({n})  " if n else "  Jobs  ")
        fails = self.jobs_meta.get("failures", {})
        last = self.jobs_meta.get("last", "")
        self.j_info.config(text=(f"Last check {last[:16].replace('T', ' ')}. " if last else "Never checked. ")
                           + (f"{len(fails)} portal(s) failed, see Portals" if fails else ""))

    def _monitor(self):
        if str(self.portal_dir) not in sys.path:
            sys.path.append(str(self.portal_dir))
        import monitor

        return monitor

    def jobs_due(self) -> bool:
        hours, last = int(self.S["job_check_hours"]), self.core.parse_dt(self.jobs_meta.get("last"))
        return hours > 0 and (not last or self.core.now() - last >= timedelta(hours=hours))

    def auto_jobs(self) -> None:
        """Runs by itself while the app is open."""
        if self.jobs_due() and not self.is_busy("jobs"):
            self.scan_jobs(quiet=True)
        self.after(15 * 60 * 1000, self.auto_jobs)

    def scan_jobs(self, quiet: bool = False) -> None:
        try:
            mon = self._monitor()
            config = mon.load_config(self.portal_dir / "config.json")
        except ImportError as exc:
            self.log_line(f"Job check needs one more package ({exc.name}). Run setup.bat once.", "warn")
            if not quiet:
                messagebox.showinfo("One-time setup", "Run setup.bat in the app folder once, then try again.")
            return
        except (OSError, ValueError) as exc:
            self.log_line(f"Cannot read the portal list: {exc}", "bad")
            return

        known = frozenset(self.jobs)  # already read: no need to open them again

        def work() -> None:
            try:
                mon.scan(config, "auto", lambda n, t, name: self.post("busy", f"Portals {n}/{t}"),
                         lambda name, r: self.post("jobs_part", name, r), known)
                self.post("jobs")
            except Exception as exc:
                self.post("done", f"Job check failed: {exc}", "bad")

        if self.start_task(work, lane="jobs", need_password=False):
            self.jobs_new = 0
            names = {x["name"] for x in config["sources"]}
            for part in ("failures", "counts"):  # forget portals that are no longer on the list
                self.jobs_meta[part] = {k: v for k, v in self.jobs_meta.get(part, {}).items() if k in names}
            self.log_line(f"Checking {len(names)} career portals in the background. This takes several minutes; keep working.", "info")

    def _jobs_take(self, portal: str, r: dict) -> None:
        """One portal is finished: save its jobs at once, so closing the app early loses nothing."""
        bad, counts = self.jobs_meta.setdefault("failures", {}), self.jobs_meta.setdefault("counts", {})
        bad.pop(portal, None)
        counts.pop(portal, None)
        if "error" in r:
            bad[portal] = r["error"]
            self.save_jobs()
            return
        counts[portal] = r["count"]
        self.jobs_meta.setdefault("methods", {})[portal] = r.get("method", "")
        today, found, new = self.core.today().isoformat(), set(), 0
        for job, reasons, verdict in r["hits"]:
            found.add(job.job_id)
            old = self.jobs.get(job.job_id)
            if old:
                old.update(last_seen=today, gone=False, posted=job.posted or old.get("posted", ""))
                continue
            if verdict == "known":
                continue
            new += verdict == "match"
            self.jobs[job.job_id] = {"company": job.company, "title": job.title, "location": job.location, "url": job.url,
                                     "text": job.text, "posted": job.posted, "first_seen": today, "last_seen": today,
                                     "reasons": reasons, "verdict": verdict, "status": "new" if verdict == "match" else "check", "gone": False}
        if r["count"]:
            for k, j in self.jobs.items():
                if j["company"] == portal and k not in found:
                    j["gone"] = True
        self.jobs_new += new
        self.save_jobs()
        if new:
            self.refresh_jobs()
            self.refresh_today()

    def _jobs_done(self) -> None:
        self.jobs_meta["last"] = self.core.now().isoformat(timespec="seconds")
        self.save_jobs()
        self.busy_lbl.config(text="")
        bad, empty = len(self.jobs_meta.get("failures", {})), sum(1 for n in self.jobs_meta.get("counts", {}).values() if not n)
        note = (f" {bad} portal(s) failed." if bad else "") + (f" {empty} had nothing readable." if empty else "")
        look = sum(1 for j in self.jobs.values() if j["status"] == "check")
        self.log_line(f"Job check finished: {self.jobs_new} new job(s) that fit, {look} to look at.{note}" + (" See Jobs > Portals." if note else ""), "warn" if note else "ok")
        self.refresh_jobs()
        self.refresh_today()

    def _sel_job(self) -> dict | None:
        ids = self.sel_ids(self.j_tree)
        return self.jobs.get(ids[0]) if ids else None

    def job_open(self) -> None:
        j = self._sel_job()
        if j:
            webbrowser.open(j["url"])

    def job_status(self, st: str) -> None:
        for k in self.sel_ids(self.j_tree):
            self.jobs[k]["status"] = st
        self.save_jobs()
        self.refresh_jobs()
        self.refresh_today()

    def portals_window(self) -> None:
        f = self.portal_dir / "config.json"
        try:
            cfg = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Portal list", str(exc))
            return
        w = tk.Toplevel(self)
        w.title("Career portals")
        w.geometry("900x520")
        c = self.card(w, fill="both", expand=True)
        add = ttk.Frame(c, style="Card.TFrame")
        add.pack(side="bottom", fill="x", pady=(8, 0))
        vs = [tk.StringVar() for _ in range(3)]
        for label, v, wd in zip(("Company", "Careers page link", "City if page never says"), vs, (16, 38, 10)):
            ttk.Label(add, text=label, style="Card.TLabel").pack(side="left", padx=(0, 3))
            ttk.Entry(add, textvariable=v, width=wd).pack(side="left", padx=(0, 8))
        t = self.tree(c, [("name", "Company", 190), ("res", "Last result", 330), ("subject", "Link", 330)], height=14)

        def fill() -> None:
            bad, cnt, how = (self.jobs_meta.get(k, {}) for k in ("failures", "counts", "methods"))
            rows = []
            for i, s in enumerate(cfg["sources"]):
                n = s["name"]
                res = "Failed: " + bad[n] if n in bad else ((f"Full job list, {cnt[n]} read" if "feed" in how.get(n, "") else f"First page only, {cnt[n]} links read") if cnt.get(n) else "Nothing readable, open it yourself" if n in cnt else "Not checked yet")
                rows.append((str(i), (n, res, s["url"]), "bad" if n in bad or cnt.get(n) == 0 else "ok"))
            self.fill_tree(t, rows)

        def save() -> None:
            self.core.write_json_atomic(f, cfg)
            fill()

        def add_one() -> None:
            name, url, city = (v.get().strip() for v in vs)
            if not name or not re.match(r"https?://", url):
                messagebox.showinfo("Portal", "Enter a company and a link that starts with https://", parent=w)
                return
            cfg["sources"].append({"name": name, "url": url, **({"default_location": city} if city else {})})
            save()
            for v in vs:
                v.set("")

        def remove() -> None:
            for i in sorted((int(x) for x in self.sel_ids(t)), reverse=True):
                cfg["sources"].pop(i)
            save()

        ttk.Button(add, text="Add", style="Accent.TButton", command=add_one).pack(side="left")
        ttk.Button(add, text="Remove selected", command=remove).pack(side="right")
        t.refresh_cb = fill
        t.pack(fill="both", expand=True)
        fill()

    # ================================================================== shared helpers
    def name_block(self, name: str, company: str) -> str:
        """The same checks by name, so a second address for the same person is caught too. A bounced address does not count."""
        pool = {ppl.norm_name(e.get("name", "")): em for em, e in list(self.sent.entries.items()) if not e.get("bounced")
                and company and ppl.same_company(company, ppl.company_from_email(em))}
        if ppl.match_name(name, pool):
            return "emailed before"
        if ppl.match_name(name, {ppl.norm_name(n): n for n in self.excluded_names()}):
            return "on your exclude list"
        return ""

    def _paste_box(self, title: str, hint: str, cb) -> None:
        w = tk.Toplevel(self)
        w.title(title)
        w.geometry("760x480")
        w.transient(self)
        c = self.card(w, fill="both", expand=True)
        ttk.Label(c, text=hint, style="Muted.TLabel", wraplength=700).pack(anchor="w", pady=(0, 6))

        def ok() -> None:
            text = t.get("1.0", "end-1c")
            w.destroy()
            cb(text)

        self._bar(c, [("Use this", ok, "Accent.TButton"), ("Cancel", w.destroy, "")], side="bottom", card=True)
        t = self.text_widget(c, 16)
        t.pack(fill="both", expand=True)
        try:
            t.insert("1.0", self.clipboard_get())
        except tk.TclError:
            pass

    def form(self, title: str, data: dict, spec: list[tuple[str, str]], cb) -> None:
        w = tk.Toplevel(self)
        w.title(title)
        w.transient(self)
        c = self.card(w, fill="both", expand=True)
        vs = {}
        for k, label in spec:
            r = ttk.Frame(c, style="Card.TFrame")
            r.pack(fill="x", pady=3)
            ttk.Label(r, text=label, style="Card.TLabel", width=20).pack(side="left")
            vs[k] = tk.StringVar(value=str(data.get(k, "")))
            ttk.Entry(r, textvariable=vs[k], width=52).pack(side="left", fill="x", expand=True)

        def ok() -> None:
            v = {k: x.get().strip() for k, x in vs.items()}
            w.destroy()
            cb(v)

        self._bar(c, [("Save", ok, "Accent.TButton"), ("Cancel", w.destroy, "")], card=True)

    # ================================================================== LINKEDIN
    def _build_li(self) -> None:
        left, c = self._split(self.t_li, "l", 0.60)
        top = ttk.Frame(left)
        top.pack(fill="x", pady=(0, 4))
        self.p_filter = self._combo(top, ["Due now", "To invite", "Invite sent", "Accepted", "Messaged", "Replied", "On hold", "Closed", "All"], self.refresh_li, 13)
        self.p_search = self._search(top, self.refresh_li)
        self.p_count = ttk.Label(top, text="")
        self.p_count.pack(side="right")
        self._bar(left, [("Paste from LinkedIn", self.li_paste, "Accent.TButton"), ("Add by hand", self.li_add, ""),
                         ("Paste my notes...", self.li_notes, ""), ("Import LinkedIn data file...", self.li_export, "")], side="bottom")
        self.p_tree = self.tree(left, [("do", "Next step", 175), ("name", "Name", 150), ("dom", "Company", 110), ("st", "Stage", 80),
                                       ("at", "Due", 92), ("note", "Note", 160)], mode="extended", height=18)
        self.p_tree.refresh_cb = self.refresh_li
        self.p_tree.bind("<<TreeviewSelect>>", lambda e: self.show_li())
        self.p_tree.pack(fill="both", expand=True)
        self.p_title = ttk.Label(c, text="Select a person", style="H.TLabel")
        self.p_title.pack(anchor="w")
        self.p_info = ttk.Label(c, text="", style="Muted.TLabel", wraplength=470, justify="left")
        self.p_info.pack(anchor="w", pady=(0, 6))
        self._bar(c, [("Edit", self.li_edit, ""), ("Can refer me", self.li_referral, ""), ("Close", self.li_close, "Danger.TButton")], side="bottom", card=True)
        self._bar(c, [("They accepted", lambda: self.li_set("accepted"), ""), ("They replied", lambda: self.li_set("replied"), ""),
                      ("Remind me in...", self.li_remind, "")], side="bottom", card=True)
        self._bar(c, [("Copy text + open profile", self.li_copy_open, "Accent.TButton"), ("I sent it, next person", self.li_done, "Accent.TButton")], side="bottom", card=True)
        self.p_len = ttk.Label(c, text="", style="Muted.TLabel")
        self.p_len.pack(side="bottom", anchor="w")
        self.p_text = self.text_widget(c, 12)
        self.p_text.pack(fill="both", expand=True)
        self.p_open: tuple | None = None
        self.p_text.bind("<KeyRelease>", lambda e: self._li_len())

    def refresh_li(self) -> None:
        today = self.core.today().isoformat()
        f, q, rows = self.p_filter.get(), self.p_search.get().lower().strip(), []
        stage = {v: k for k, v in ppl.STAGES.items()}.get(f)
        due = {ppl.person_key(p) for p in self.pp.due(self.core.today())}
        for k, p in sorted(self.pp.items.items(), key=lambda kp: (kp[1]["next_date"] or "9999", kp[1]["name"])):
            if (f == "Due now" and k not in due) or (stage and p["stage"] != stage) or (q and q not in f"{p['name']} {p['company']} {p['role']} {p['note']}".lower()):
                continue
            late = bool(p["next_date"]) and p["next_date"] <= today and p["stage"] != "closed"
            d = self.core.parse_day(p["next_date"])
            rows.append((k, (self.pp.next_step(p), p["name"] or "(name missing)", p["company"], ppl.STAGES[p["stage"]], d.strftime("%a %d %b") if d else "", p["note"]),
                         "ok" if p["stage"] in ("replied", "accepted") else "due" if late else "approved" if p["stage"] == "to_invite" else "muted"))
        self.fill_tree(self.p_tree, rows)
        self.nb.tab(self.t_li, text=f"  LinkedIn ({len(due)})  " if due else "  LinkedIn  ")
        self.p_count.config(text=f"{len(rows)} shown | invites in 7 days: {self.pp.invites_last_7_days(self.core.today())}/{self.S['weekly_invites']}")
        self.show_li()

    def cur_li(self) -> dict | None:
        ids = self.sel_ids(self.p_tree)
        return self.pp.items.get(ids[0]) if len(ids) == 1 else None

    def open_li(self, key: str) -> None:
        self.nb.select(self.t_li)
        if not self.p_tree.exists(key):
            self.p_search.set("")
            self.p_filter.set("All")
            self.refresh_li()
        if self.p_tree.exists(key):
            self.p_tree.selection_set(key)
            self.p_tree.see(key)

    def _li_len(self) -> None:
        p, n = self.cur_li(), len(self.p_text.get("1.0", "end-1c"))
        self.p_len.config(text=f"{n}/300 characters" if p and p["stage"] == "to_invite" else "")

    def _keep_note(self) -> None:
        """Save the connection note typed or pasted for the person who was open."""
        old = self.pp.items.get(self.p_open[0]) if self.p_open else None
        if old and old["stage"] == "to_invite":
            text = self.p_text.get("1.0", "end-1c").strip()
            if text != old["connection_note"]:
                old["connection_note"] = text
                self.save_people()

    def show_li(self) -> None:
        self._keep_note()
        p = self.cur_li()
        state = (ppl.person_key(p), p["stage"], p["followups"], p["role"], p["company"]) if p else None
        if state == self.p_open and state is not None:
            return
        self.p_open = state
        self.p_text.delete("1.0", "end")
        if not p:
            n = len(self.sel_ids(self.p_tree))
            self.p_title.config(text=f"{n} people selected" if n else "Select a person")
            self.p_info.config(text="")
            self.p_len.config(text="")
            return
        self.p_title.config(text=f"{p['name'] or '(name missing)'}  {'at ' + p['company'] if p['company'] else ''}")
        hist = "; ".join(f"{h['on'][5:]} {h['what']}" for h in p["history"][-4:])
        hint = "Paste the connection note below. It is saved for this person." if p["stage"] == "to_invite" else ""
        self.p_info.config(text="\n".join(filter(None, [p["position"], f"Next: {self.pp.next_step(p)}", hint, p["note"], hist and "History: " + hist,
                                                        p["li_quote"] and f"They said: {p['li_quote']}"])))
        self.p_text.insert("1.0", ppl.message_for(p, self.S))
        self._li_len()

    def li_url(self, p: dict) -> str:
        return p["url"] if p["url"].startswith("http") else (
            "https://www.linkedin.com/search/results/people/?keywords=" + urllib.parse.quote(f"{p['name']} {p['company']}".strip()))

    def li_copy_open(self) -> None:
        p = self.cur_li()
        if not p:
            return
        text = self.p_text.get("1.0", "end-1c").strip()
        if re.search(r"\[[^\]\n]*\]", text):
            messagebox.showinfo("Fill the gaps", "Replace the [brackets] first. 'Edit' lets you save the role and company for this person.")
            return
        if p["stage"] == "to_invite":
            if len(text) > 300:
                messagebox.showinfo("Too long", f"The note is {len(text)} characters. LinkedIn allows 300.")
                return
            n = self.pp.invites_last_7_days(self.core.today())
            if n >= int(self.S["weekly_invites"]) and not messagebox.askyesno("Weekly limit", f"{n} invites in the last 7 days. Open anyway?"):
                return
            p["connection_note"] = text
            self.save_people()
        if text:
            self.copy(text)
        webbrowser.open(self.li_url(p))
        self.log_line("Text copied. Paste it on LinkedIn, then click 'I sent it, next person'." if text else "Profile opened.", "info")

    def li_done(self) -> None:
        ids = self.sel_ids(self.p_tree)
        if len(ids) > 1:  # tick off a batch that was already sent outside the app
            if messagebox.askyesno("Mark as sent", f"Record the next step as done today for {len(ids)} people?"):
                self._li_each(lambda p: self.pp.advance(p, self.core.today(), int(self.S["followup_wait_workdays"])))
                self.log_line(f"Recorded {len(ids)} people as done.", "ok")
            return
        p = self.cur_li()
        if not p:
            return
        self._keep_note()
        kids = list(self.p_tree.get_children())
        i = kids.index(ppl.person_key(p))
        follow = kids[i + 1 : i + 2] or kids[max(i - 1, 0) : i]
        what = self.pp.advance(p, self.core.today(), int(self.S["followup_wait_workdays"]))
        self.save_people()
        self.log_line(f"{p['name']}: {what}." + (f" Next on {p['next_date']}." if p["next_date"] else ""), "ok")
        self.refresh_smart()
        if follow and self.p_tree.exists(follow[0]):
            self.p_tree.selection_set(follow[0])
            self.p_tree.see(follow[0])

    def _li_each(self, fn) -> None:
        for k in self.sel_ids(self.p_tree):
            if k in self.pp.items:
                fn(self.pp.items[k])
        self.save_people()
        self.refresh_smart()

    def li_set(self, stage: str) -> None:
        def fn(p: dict) -> None:
            p["stage"], p["next_date"] = stage, self.core.today().isoformat()
            self.pp.log(p, "accepted" if stage == "accepted" else "replied", self.core.today())

        self._li_each(fn)

    def li_close(self) -> None:
        def fn(p: dict) -> None:
            p["stage"], p["next_date"] = "closed", ""
            self.pp.log(p, "closed", self.core.today())

        self._li_each(fn)

    def li_remind(self) -> None:
        days = self.sel_ids(self.p_tree) and simpledialog.askinteger("Remind me", "In how many days?", minvalue=0, maxvalue=120, initialvalue=3, parent=self)
        if days is not None and days != []:
            self._li_each(lambda p: p.update(next_date=(self.core.today() + timedelta(days=days)).isoformat()))

    def li_referral(self) -> None:
        self._li_each(lambda p: p.update(referral=p["referral"] if p["referral"] not in ("", "no") else "marked by you"))
        self.log_line("Added to the Referrals tab.", "ok")

    _PERSON_FORM = [("name", "Name"), ("company", "Company"), ("position", "Their title"), ("role", "Role you want"), ("url", "LinkedIn link"),
                    ("email", "Email"), ("next_date", "Due (YYYY-MM-DD)"), ("note", "Note")]

    def edit_person(self, p: dict, is_new: bool = False) -> None:
        def done(v: dict) -> None:
            if v["next_date"] and not self.core.parse_day(v["next_date"]):
                messagebox.showinfo("Date", "Use the form 2026-12-31.")
                v["next_date"] = p["next_date"]
            if not v["name"] and not v["company"]:
                return
            old_key = ppl.person_key(p)
            if is_new:
                self.pp.add({**p, **v})
            else:
                new_key = ppl.person_key({**p, **v})
                if new_key != old_key and new_key in self.pp.items:
                    other = self.pp.items[new_key]
                    self.pp.items.pop(old_key, None)
                    other.update({k: x for k, x in v.items() if x})
                    other["referral"] = other["referral"] or p["referral"]
                else:
                    self.pp.items.pop(old_key, None)
                    p.update(v)
                    self.pp.items[new_key] = p
            self.save_people()
            self.refresh_smart()

        self.form("Person", p, self._PERSON_FORM, done)

    def li_edit(self) -> None:
        p = self.cur_li()
        if p:
            self.edit_person(p)

    def li_add(self) -> None:
        self.edit_person(ppl.new_person("", stage="messaged", next_date=ppl.add_workdays(self.core.today(), 3).isoformat()), True)

    def li_paste(self) -> None:
        """Copy the chat (or profile) on LinkedIn with Ctrl+A, Ctrl+C, then paste it here. Name, company, role and stage are read for you."""
        w = tk.Toplevel(self)
        w.title("Paste from LinkedIn")
        w.geometry("820x560")
        w.transient(self)
        c = self.card(w, fill="both", expand=True)
        ttk.Label(c, text="Open the conversation (or profile) on LinkedIn, press Ctrl+A then Ctrl+C, and paste it here with Ctrl+V. "
                          "The app reads the name, title, company, the role and job ID from your note, and who wrote last.",
                  style="Muted.TLabel", wraplength=760).pack(anchor="w", pady=(0, 6))
        look = ttk.Label(c, text="", style="Card.TLabel", font=self.fb, wraplength=760, justify="left")
        wait = int(self.S["followup_wait_workdays"])

        def read() -> dict | None:
            return ppl.parse_linkedin_paste(t.get("1.0", "end-1c"), self.core.today(), self.S["sender_name"])

        def preview(_e=None) -> None:
            info = read()
            if not info or not info["name"]:
                look.config(text="No name found yet. Copy the whole page, including the person's name at the top.", foreground=self.core.P["bad"])
                return
            trial = ppl.People(json.loads(json.dumps(self.pp.to_dict())))
            p, new, summary = ppl.apply_paste(trial, info, self.core.today(), wait)
            look.config(text=("New person: " if new else "Already in your list, will update: ") + summary, foreground=self.core.P["accent"])

        def save() -> None:
            info = read()
            if not info or not info["name"]:
                messagebox.showinfo("Paste from LinkedIn", "No name found. Copy the whole conversation or profile page.", parent=w)
                return
            p, new, summary = ppl.apply_paste(self.pp, info, self.core.today(), wait)
            self.save_people()
            w.destroy()
            self.log_line(("Added " if new else "Updated ") + summary.replace("\n", ". "), "ok")
            self.refresh_smart()
            self.open_li(ppl.person_key(p))

        self._bar(c, [("Save person", save, "Accent.TButton"), ("Cancel", w.destroy, "")], side="bottom", card=True)
        look.pack(side="bottom", anchor="w", pady=(6, 0))
        t = self.text_widget(c, 16)
        t.pack(fill="both", expand=True)
        t.bind("<KeyRelease>", lambda e: w.after(150, preview))
        t.bind("<<Paste>>", lambda e: w.after(150, preview))
        try:
            t.insert("1.0", self.clipboard_get())
        except tk.TclError:
            pass
        preview()
        t.focus_set()

    def _take_notes(self, text: str) -> None:
        found, remarks = ppl.parse_notes(text, self.core.today())
        new = 0
        for p in found:
            old, was_new = self.pp.add(p)
            new += was_new
            if not was_new and p["referral"]:
                old["referral"] = old["referral"] or p["referral"]
        self.save_people()
        for r in remarks:
            self.log_line(r, "warn")
        self.log_line(f"Notes read: {new} new people, {len(found) - new} already there.", "ok")

    def li_notes(self) -> None:
        def take(t: str) -> None:
            self._take_notes(t)
            self.refresh_smart()

        self._paste_box("Paste your notes", "Same format as your notes tab: 'Monday - Name, Name', 'Name - linkedin - 17th', and a 'Referrals:' list.", take)

    def li_export(self) -> None:
        f = filedialog.askopenfilename(title="File from LinkedIn (Settings > Data privacy > Get a copy of your data)",
                                       filetypes=[("LinkedIn data", "*.zip *.csv")])
        if not f:
            return
        try:
            s = ppl.merge_export(self.pp, ppl.load_export(Path(f)), self.S["sender_name"], self.core.today(),
                                 int(self.S["followup_wait_workdays"]))
        except Exception as exc:
            self.log_line(f"Could not read that file: {exc}", "bad")
            return
        self.save_people()
        self.log_line(f"LinkedIn file: {s['connections']} connections, {s['conversations']} chats, {s['replied']} people wrote back, "
                      f"{s['referral']} referral or profile-share messages, {s['accepted']} waiting for a first message, "
                      f"{s['due']} follow-ups due.",
                      "ok" if s["connections"] or s["conversations"] or s["invites"] else "warn")
        self.refresh_smart()

    # ================================================================== REFERRALS
    def _build_refs(self) -> None:
        left, c = self._split(self.t_ref, "r", 0.60)
        top = ttk.Frame(left)
        top.pack(fill="x", pady=(0, 4))
        self.r_filter = self._combo(top, ["Can help (2+)", "Strong (4+)", "Everyone"], self.refresh_refs, 14)
        self.r_search = self._search(top, self.refresh_refs, 22)
        self.r_count = ttk.Label(top, text="")
        self.r_count.pack(side="right")
        self._bar(left, [("Add someone", self.ref_add, ""), ("Not a referral", self.ref_drop, "")], side="bottom")
        self.r_tree = self.tree(left, [("dom", "Company", 110), ("name", "Name", 145), ("sc", "Strength", 140), ("subject", "Why", 200),
                                       ("last", "Last", 88), ("ch", "Where", 85)], height=18)
        self.r_tree.refresh_cb = self.refresh_refs
        self.r_tree.bind("<<TreeviewSelect>>", lambda e: self.show_ref())
        self.r_tree.pack(fill="both", expand=True)
        self.r_title = ttk.Label(c, text="Select a person", style="H.TLabel")
        self.r_title.pack(anchor="w")
        self.r_info = ttk.Label(c, text="", style="Muted.TLabel", wraplength=470, justify="left")
        self.r_info.pack(anchor="w", pady=(0, 8))
        self._bar(c, [("Copy request", lambda: self.copy(self.r_text.get("1.0", "end-1c")), "Accent.TButton"), ("Open email chat", self.ref_mail, ""),
                      ("Open LinkedIn", self.ref_li, "")], side="bottom", card=True)
        self.r_text = self.text_widget(c, 12)
        self.r_text.pack(fill="both", expand=True)
        self.r_open = None

    def _ensure_refs(self) -> None:
        if self.refs_stale:
            inc = self.cache.all_incoming()
            for m in inc:
                m["fresh"] = strip_quoted(m["body"])
            self.refs = ppl.build_referrals(self.pp, inc, lambda em: self.sent.entries.get(em, {}).get("name") or em)
            self.refs_stale = False

    def refresh_refs(self) -> None:
        self._ensure_refs()
        low = {"Can help (2+)": 2, "Strong (4+)": 4}.get(self.r_filter.get(), 1)
        q, rows = self.r_search.get().lower().strip(), []
        for r in self.refs:
            if r["score"] >= low and (not q or q in f"{r['name']} {r['company']} {r['why']} {r['quote']}".lower()):
                rows.append((self.ref_key(r), (r["company"], r["name"] or "(name missing)", ppl.STRENGTH_LABEL[r["score"]], r["why"], r["last"], r["channel"]),
                             "ok" if r["score"] >= 4 else "approved" if r["score"] == 3 else "muted"))
        self.fill_tree(self.r_tree, rows)
        self.r_count.config(text=f"{len(rows)} people")

    def cur_ref(self) -> dict | None:
        ids = self.sel_ids(self.r_tree)
        return next((r for r in self.refs if ids and self.ref_key(r) == ids[0]), None)

    @staticmethod
    def ref_key(r: dict) -> str:
        return f"{r['name']}|{r['company']}"

    def show_ref(self) -> None:
        r = self.cur_ref()
        if not r or self.r_open == (r["name"], r["company"], r["quote"]):
            return
        self.r_open = (r["name"], r["company"], r["quote"])
        self.r_title.config(text=f"{r['name'] or 'Who was it?'}  {'at ' + r['company'] if r['company'] else ''}")
        lines = [r["why"], r["quote"] and f"They wrote: {r['quote']}"]
        if not r["name"]:
            near = [n["name"] for n in ppl.warm_at(r["company"], self.refs, self.pp) if n["name"]]
            near += [e.get("name", em) for em, e in list(self.sent.entries.items()) if ppl.same_company(r["company"], ppl.company_from_email(em))]
            near = list(dict.fromkeys(near))
            lines.append(f"Likely people at {r['company']}: {', '.join(near[:12])}" if near else
                         f"Nobody at {r['company']} found yet. Import the LinkedIn data file to search your connections.")
        jobs = [j["title"] for j in self.jobs.values() if j["status"] == "new" and ppl.same_company(j["company"], r["company"])]
        if jobs:
            lines.append("Open now: " + "; ".join(jobs[:4]))
        self.r_info.config(text="\n\n".join(filter(None, lines)))
        self.r_text.delete("1.0", "end")
        self.r_text.insert("1.0", ASK.format(first=given_name(r["name"]), company=r["company"] or "[company]", sender=self.S["sender_name"]))

    def ref_mail(self) -> None:
        r = self.cur_ref()
        if r and r["email"] and self.cache.conversation(r["email"]):
            self.open_conversation(r["email"])
        elif r:
            messagebox.showinfo("No email chat", "There is no saved email conversation with this person.")

    def ref_li(self) -> None:
        r = self.cur_ref()
        if r:
            webbrowser.open(self.li_url(r))

    def ref_add(self) -> None:
        self.edit_person(ppl.new_person("", stage="on_hold", referral="marked by you"), True)

    def ref_drop(self) -> None:
        r = self.cur_ref()
        if not r:
            return
        p = self.pp.find(r["name"]) if r["name"] else self.pp.items.get(ppl.person_key(r))
        if p is None:
            p, _ = self.pp.add(ppl.new_person(r["name"], company=r["company"], stage="closed"))
        p["referral"] = "no"
        self.save_people()
        self.refresh_smart()
