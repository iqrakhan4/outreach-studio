"""Drives the real window. Needs a display (on a server: xvfb-run python3 tests/test_gui.py)."""
import json, os, shutil, sys, tempfile, time, unittest
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(os.environ.get("KEEP_DIR") or tempfile.mkdtemp())
os.environ.update(OUTREACH_DIR=str(tmp), GMAIL_ADDRESS="sam@gmail.com", GMAIL_APP_PASSWORD="x")
sys.path[:0] = [str(HERE), str(HERE.parent)]
import mail_engine
import outreach_studio as S
import studio_tabs
from fake_gmail import ME, FakeGmail

for f in ("linkedin_notes.txt", "excluded_people.txt"):
    shutil.copy(HERE / "fixtures" / f, tmp)  # made-up names, not anyone's real list
shutil.copytree(HERE.parent / "career_portal_monitor", tmp / "career_portal_monitor", dirs_exist_ok=True)
now = datetime.now(S.IST)
(tmp / "resume.pdf").write_bytes(b"%PDF-1")
people = [("Priya Shah", "priya@citco.com", 6), ("Ravi Kumar", "ravi@msci.com", 6), ("Dead Box", "dead@gone.com", 7), ("Asha Out", "asha@slow.com", 8), ("Quiet One", "quiet@acme.com", 9),
          ("Vikram Jain", "vikram@quantiphi.com", 9), ("Meera Iyer", "meera@lseg.com", 12)]
log = {e: {"email": e, "name": n, "subject": f"Data Analyst Opportunity at {e.split('@')[1].split('.')[0].title()}", "sent_at": (now - timedelta(days=d)).isoformat(timespec="seconds"),
           "sent_date": (now - timedelta(days=d)).date().isoformat()} for n, e, d in people}
log["asha@slow.com"]["replied"] = True  # a false positive left by the old version
(tmp / "sent_log.json").write_text(json.dumps({"schema_version": 2, "sent_emails": log}))
body = ["I recently came across the opening for Data Analyst and wanted to reach out to you about it.", "I've attached my resume for your reference."]
(tmp / "contacts_store.json").write_text(json.dumps({"contacts": [{"name": f"New {i}", "email": f"new{i}@co{i}.com", "subject": "Data Analyst", "greeting": "Hi New,", "paragraphs": body} for i in range(5)]}))
(tmp / "settings.json").write_text(json.dumps({"claude_model": "old", "sender_email": ME, "sender_name": "Sam Rao"}))
G, sent = FakeGmail(), []
for i, (n, e, d) in enumerate(people):
    G.add(f"Sam <{ME}>", e, log[e]["subject"], "Hi " + n.split()[0] + ",\n\n" + body[0], 500 + i, (now - timedelta(days=d)).timestamp(), mid=f"<o{i}@g>")
G.add("Vikram Jain <vikram@quantiphi.com>", ME, "Re: Data Analyst", "Sure Sam, happy to refer you. Please send me the job id.", 505, (now - timedelta(days=3)).timestamp(), mid="<v@q>", In_Reply_To="<o5@g>")


def smtp(_S, _p, msg):
    sent.append(msg)
    G.add(f"Sam <{ME}>", str(msg["To"]), str(msg["Subject"]), msg.get_body(("plain",)).get_content(), 900 + len(sent), time.time(), mid=str(msg["Message-ID"]))


class NoMailbox:
    def __init__(self, *a): pass
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def find_original(self, *a): return None
    def reply_since(self, *a): return None


real = mail_engine.InboxWatcher
S.smtp_send, S.Mailbox = smtp, NoMailbox
studio_tabs.InboxWatcher = lambda *a: real(*a[:5], 10, connect=lambda: G)
boxes = []
for mod in (S.messagebox,):
    for f, r in (("showinfo", "ok"), ("showwarning", "ok"), ("showerror", "ok"), ("askyesno", True)):
        setattr(mod, f, lambda *a, _r=r, **k: boxes.append(a) or _r)
opened = []
studio_tabs.webbrowser.open = lambda u: opened.append(u)
S.App.auto_jobs = lambda self: None
app = S.App()
app.S.update(delay_min=1, delay_max=1)
errs = []
app.report_callback_exception = lambda *a: errs.append(a)


def pump(sec=1.0, until=lambda: False):
    end = time.time() + sec
    while time.time() < end and not until():
        app.update()
        time.sleep(0.02)


class Gui(unittest.TestCase):
    def test_1_first_scan(self):
        pump(6, lambda: "vikram@quantiphi.com" in {c["contact"] for c in app.cache.conversations()} and app.sent.entries["vikram@quantiphi.com"]["replied"])
        e = app.sent.entries["vikram@quantiphi.com"]
        self.assertTrue(e["replied"])
        self.assertEqual(app.sent.entries["quiet@acme.com"]["thread_message_id"], "<o4@g>")
        self.assertEqual(len(app.pp.items), 34)  # names in tests/fixtures/linkedin_notes.txt

    def test_2_typing_survives_incoming_mail(self):
        app.nb.select(app.t_out)
        app.o_tree.selection_set("new4@co4.com")
        pump(0.3)
        app.o_text.insert("end", "\n\nhalf typed thought")
        G.add("Ravi Kumar <ravi@msci.com>", ME, "Re: Data Analyst", "Can we schedule a quick call tomorrow?", 501, time.time(), mid="<r@m>")
        G.add("Asha Out <asha@slow.com>", ME, "Automatic reply: Data", "I am out of office.", 503, time.time(), Auto_Submitted="auto-replied")
        G.add("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", ME, "Delivery Status Notification (Failure)", "dead@gone.com not found", 502, time.time())
        G.add("LinkedIn <messages-noreply@linkedin.com>", ME, "Karan Malhotra just messaged you", "x", 8800, time.time())
        app.watcher.check_now()
        pump(4, lambda: app.sent.entries["ravi@msci.com"]["replied"])
        pump(0.5)
        self.assertIn("half typed thought", app.o_text.get("1.0", "end"))
        self.assertTrue(app.sent.entries["dead@gone.com"]["bounced"])
        app.i_filter.set("Wrongly marked replied")
        app.refresh_inbox()
        self.assertEqual(app.i_tree.get_children(), ("asha@slow.com",))
        app.i_tree.selection_set("asha@slow.com")
        app.inbox_not_reply()
        self.assertFalse(app.sent.entries["asha@slow.com"]["replied"])
        app.i_filter.set("Real replies")
        app.refresh_inbox()
        self.assertEqual(app.pp.find("Karan Malhotra")["stage"], "replied")
        self.assertTrue(app.toast_win.winfo_exists())
        self.assertIn("(1)", app.nb.tab(app.t_inbox, "text"))

    def test_3_reply_while_sending(self):
        for i in range(3):
            app.store.get(f"new{i}@co{i}.com").approved = True
        app.send_approved_first()
        app.send_approved_first()  # pressing twice must not send twice
        app.open_conversation("ravi@msci.com")
        pump(0.3)
        self.assertIn("Hi Ravi,", app.i_text.get("1.0", "end"))
        app.inbox_send()
        self.assertFalse([m for m in sent if "ravi" in str(m["To"])], "brackets must block sending")
        app.i_text.delete("1.0", "end")
        app.i_text.insert("1.0", "Hi Ravi,\n\nTomorrow at 11 AM works for me.")
        app.inbox_send()
        pump(8, lambda: len(sent) >= 4 and not app.running)
        pump(0.5)
        to = [str(m["To"]) for m in sent]
        self.assertEqual(sorted(to), ["new0@co0.com", "new1@co1.com", "new2@co2.com", "ravi@msci.com"])
        self.assertLess(to.index("ravi@msci.com"), 3, "the reply must not wait behind the bulk emails")
        r = next(m for m in sent if "ravi" in str(m["To"]))
        self.assertEqual((str(r["In-Reply-To"]), "<o1@g>" in str(r["References"])), ("<r@m>", True))
        self.assertFalse(next(c for c in app.cache.conversations() if c["contact"] == "ravi@msci.com")["needs_answer"])

    def test_4_followup_is_cancelled_when_they_answer(self):
        e = app.sent.entries["quiet@acme.com"]
        job = app._follow_job("quiet@acme.com", e, app.get_draft("quiet@acme.com", e, 1), 1)
        e2 = app.sent.entries["meera@lseg.com"]
        job2 = app._follow_job("meera@lseg.com", e2, app.get_draft("meera@lseg.com", e2, 1), 1)
        app.cache.add({"gmid": "zz", "thrid": "504", "contact": "quiet@acme.com", "mine": False, "kind": "REPLY", "from_name": "Quiet", "from_addr": "quiet@acme.com",
                       "subject": "Re", "ts": time.time(), "body": "ok", "headers": {"to": [], "cc": [], "from": [], "reply_to": []}})
        n = len(sent)
        app.run_jobs([job, job2])
        pump(5, lambda: not app.running)
        pump(0.4)
        self.assertEqual([str(m["To"]) for m in sent[n:]], ["meera@lseg.com"])
        self.assertEqual(len(app.sent.entries["meera@lseg.com"]["follow_ups"]), 1)
        app.run_jobs([job2])  # stale copy of the same follow-up
        pump(3, lambda: not app.running)
        self.assertEqual(len(sent), n + 1)

    def test_5_jobs_and_contacts(self):
        mon = app._monitor()
        J = lambda c, t, u, v="match": (mon.Job(c, t, "Mumbai", u, "SQL", "2026-12-16", "2026-12-14"), ["Experience: 0-2 years", "Skills: SQL, Power BI"], v)
        app.jobs_new = 0
        for portal, r in (("Citco", {"count": 9, "hits": [J("Citco", "Data Analyst", "https://x/job/1")], "method": "r"}),
                          ("Kotak Mahindra Bank", {"count": 40, "hits": [J("Kotak Mahindra Bank", "Reporting Analyst", "https://x/job/2"),
                                                                         J("Kotak Mahindra Bank", "MIS Analyst", "https://x/job/3", "check")], "method": "r"}),
                          ("ICRA", {"error": "403"}), ("CDSL", {"count": 0, "hits": [], "method": "r"}),
                          ("Citco", {"count": 9, "hits": [J("Citco", "Data Analyst", "https://x/job/1", "known")], "method": "r"})):
            app._jobs_take(portal, r)
        self.assertEqual(len(json.loads((tmp / "jobs_store.json").read_text())["jobs"]), 3, "saved before the whole check is over")
        app._jobs_done()
        self.assertIn("2 new job(s) that fit, 1 to look at. 1 portal(s) failed. 1 had nothing readable.", app.act.get("1.0", "end"))
        app.j_filter.set("Needs a look")
        app.refresh_jobs()
        self.assertEqual(len(app.j_tree.get_children()), 1)
        app.j_filter.set("New")
        app.refresh_jobs()
        k = next(k for k, j in app.jobs.items() if j["company"] == "Citco")
        self.assertIn("Neha Joshi", str(app.j_tree.item(k)["values"]))
        self.assertFalse(hasattr(app, "t_find") or hasattr(app, "job_people"))
        code = "".join(f'Contact(name="{n}", email="{e}", subject="Data Analyst", greeting="Hi,", paragraphs={body!r}),' for n, e in (
            ("Nina Roy", "nina@citco.com"), ("Priya Shah", "p.shah@citco.com"), ("Tara Das", "tara@gehealthcare.com"), ("Dead Box", "dead.box@gone.com")))
        app.a_text.insert("1.0", code)
        app.parse_clicked()
        self.assertEqual([d["_status"] for d in app.parsed], ["new", "emailed before", "on your exclude list", "new"])
        app.add_parsed()
        self.assertFalse(app.store.get("nina@citco.com").approved)
        self.assertIsNone(app.store.get("p.shah@citco.com"))

    def test_5a_paste_from_linkedin(self):
        app.clipboard_clear()
        app.clipboard_append("[Nina Roy](https://www.linkedin.com/in/nina)\n2nd degree connection\nTalent Acquisition at Citco\nMumbai, Maharashtra, India")
        app.li_paste()
        pump(0.4)
        w = next(x for x in app.winfo_children() if isinstance(x, studio_tabs.tk.Toplevel) and x.title() == "Paste from LinkedIn")
        def walk(x):
            yield x
            for y in x.winfo_children():
                yield from walk(y)
        labels = " ".join(str(x.cget("text")) for x in walk(w) if isinstance(x, studio_tabs.ttk.Label))
        self.assertIn("New person", labels)
        next(x for x in walk(w) if isinstance(x, studio_tabs.ttk.Button) and x.cget("text") == "Save person").invoke()
        pump(0.3)
        p = app.pp.find("Nina Roy")
        self.assertEqual((p["company"], p["stage"], p["url"]), ("Citco", "to_invite", "https://www.linkedin.com/in/nina"))

    def test_5b_whole_scan_in_background(self):
        mon = app._monitor()
        real_check = mon.check_source
        mon.check_source = lambda src, f, mode, day, *rest: (_ for _ in ()).throw(ValueError("no")) if src["name"] == "Wipro" else (3, [], "r")
        try:
            app.scan_jobs()
            pump(6, lambda: len(app.jobs_meta.get("counts", {})) == 65 and not app.is_busy("jobs"))
            pump(0.5)
        finally:
            mon.check_source = real_check
        app.portals_window()
        pump(0.3)
        self.assertEqual((len(app.jobs_meta["counts"]), app.jobs_meta["failures"]), (65, {"Wipro": "no"}))

    def test_6_linkedin_flow(self):
        app.pp.add(studio_tabs.ppl.new_person("Second One", stage="to_invite", company="Acme"))
        app.refresh_li()
        app.open_li("nina roy")
        pump(0.3)
        app.p_text.insert("1.0", "Hi Nina, your hiring work at Citco caught my attention.")
        app.open_li("second one")  # look at somebody else, then come back
        pump(0.3)
        self.assertEqual(app.p_text.get("1.0", "end").strip(), "")
        app.open_li("nina roy")
        pump(0.3)
        app.li_copy_open()
        self.assertEqual(opened[-1], "https://www.linkedin.com/in/nina")
        self.assertIn("caught my attention", app.clipboard_get())
        app.li_done()
        self.assertEqual(app.pp.find("Nina Roy")["stage"], "invited")
        self.assertEqual(app.pp.invites_last_7_days(app.core.today()), 1)

    def test_7_referrals(self):
        app.refresh_refs()
        names = {(r["name"], r["company"], r["score"]) for r in app.refs}
        self.assertIn(("Vikram Jain", "Quantiphi", 5), names)
        r = next(r for r in app.refs if not r["name"])
        app.nb.select(app.t_ref)
        app.r_tree.selection_set(app.ref_key(r))
        pump(0.3)
        self.assertIn("Vikram Jain", app.r_info.cget("text"))

    def test_8_check_in_reminders(self):
        today = app.core.today().isoformat()
        app.watcher.check_now()  # your reply reaches the cache from Gmail's sent mail
        pump(4, lambda: any(r["contact"] == "ravi@msci.com" for r in app.mail_reminders()))
        waits = {r["contact"]: r for r in app.mail_reminders()}
        self.assertIn("ravi@msci.com", waits, "Ravi asked for a call and got an answer: now we wait on him")
        app.i_filter.set("Waiting on them")
        app.refresh_inbox()
        self.assertIn("ravi@msci.com", app.i_tree.get_children())
        app.i_tree.selection_set("ravi@msci.com")
        studio_tabs.simpledialog.askinteger = lambda *a, **k: 3
        app.inbox_remind()
        self.assertEqual({r["contact"]: r for r in app.mail_reminders()}["ravi@msci.com"]["why"], "Your reminder")
        app.cache.set_reminder("ravi@msci.com", today, "Your reminder")
        app.refresh_today()
        self.assertIn("mail:ravi@msci.com", app.d_tree.get_children())
        app.ping_due()
        self.assertIn("check in today", app.toast_win.winfo_children()[0].cget("text"))
        app.i_tree.selection_set("ravi@msci.com")
        app.inbox_stop()
        self.assertNotIn("ravi@msci.com", {r["contact"] for r in app.mail_reminders()})
        # out of office: the next follow-up waits until she is back
        G.add("Meera Iyer <meera@lseg.com>", ME, "Automatic reply: Data Analyst", "I am out of office until 5th January with limited access to email.",
              506, time.time(), Auto_Submitted="auto-replied")
        app.watcher.check_now()
        pump(4, lambda: app.sent.entries["meera@lseg.com"].get("back_on"))
        self.assertGreater(app.sent.entries["meera@lseg.com"]["back_on"], today)
        self.assertEqual(S.followup_state(app.sent.entries["meera@lseg.com"], app.S)[0], "waiting")

    def test_9_settings_and_no_errors(self):
        app.set_vars["weekly_invites"].set("80")
        app.save_settings()
        self.assertEqual(json.loads((tmp / "settings.json").read_text())["weekly_invites"], 80)
        self.assertNotIn("claude_model", (tmp / "settings.json").read_text())
        pump(0.5)
        self.assertEqual(errs, [])
        self.assertNotIn("Screen update problem", app.act.get("1.0", "end"))


if __name__ == "__main__":
    r = unittest.main(exit=False).result
    if os.environ.get("SHOTS"):
        import subprocess
        out = Path(os.environ["SHOTS"]); out.mkdir(exist_ok=True)
        if app.toast_win and app.toast_win.winfo_exists(): app.toast_win.destroy()
        app.geometry("1360x830+0+0")
        app.j_filter.set("All"); app.refresh_jobs()
        for name, tab in (("today", app.t_today), ("inbox", app.t_inbox), ("jobs", app.t_jobs), ("linkedin", app.t_li), ("referrals", app.t_ref), ("outbox", app.t_out), ("follow", app.t_fu), ("settings", app.t_set)):
            app.nb.select(tab); pump(0.8)
            subprocess.run(["import", "-window", "root", str(out / f"{name}.png")])
    print(app.act.get("1.0", "end"))
    app.watcher.stop()
    os._exit(0 if r.wasSuccessful() else 1)
