import sys, tempfile, time, unittest, zipfile
from datetime import date
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]
import people as ppl
import smart_dates as sd
sys.path.append(str(Path(__file__).parent.parent / "career_portal_monitor"))
import monitor as mon
from fake_gmail import ME, FakeGmail
from mail_engine import InboxWatcher, MailCache, classify_text, linkedin_event, strip_quoted

DAY = 86400
NOW = time.time()


class Sorting(unittest.TestCase):
    def test_replies(self):
        cases = {
            "INTERVIEW": ["Are you available for a quick call tomorrow?", "Can we schedule an interview on Friday?",
                          "I have shared your resume with the manager. Please share your availability for a call."],
            "REFERRAL": ["Happy to refer you, send me the job id.", "Sure, I can refer you for this role.", "I will submit a referral for you."],
            "RESUME_REQUEST": ["Please share your updated resume.", "Can you send me your CV?", "Kindly share the resume with me"],
            "PROFILE_SHARED": ["I have forwarded your profile to the concerned recruiter.", "Shared your resume with the TA team. All the best!"],
            "NO_OPENING": ["We do not have any suitable openings at the moment.", "No open positions right now, will keep your profile in our database."],
            "REJECTED": ["Unfortunately we are not moving forward with your application.", "This position has already been filled."],
            "INFO_REQUEST": ["Could you share the job ID?", "What is your notice period?", "Have you applied already?"],
            "REDIRECT": ["I'm not the right person for this. Please reach out to Neha.", "Please contact our campus team."],
            "WAIT": ["Let me check and get back to you.", "I am on leave this week, will revert on Monday."],
            "LEFT_COMPANY": ["I am no longer with Citco.", "I have left the organization."],
            "REPLY": ["Thanks, noted.", "We cannot refer candidates we have not worked with."],
        }
        for want, texts in cases.items():
            for t in texts:
                self.assertEqual(classify_text(t), want, t)

    def test_quotes(self):
        mine = "I've attached my resume. Could you direct my application to the right team?"
        gmail = f"Thanks, noted.\n\nOn Tue, 15 Dec 2026 at 10:02, Sam Rao <{ME}>\nwrote:\n\n> {mine}"
        outlook = f"Thanks, noted.\n\nRegards\nPriya\n\nFrom: Sam Rao <{ME}>\nSent: 15 December 2026 10:02\nTo: Priya\nSubject: Data Analyst\n\n{mine}"
        for t in (gmail, outlook):
            self.assertNotIn("attached", strip_quoted(t))
            self.assertEqual(classify_text(strip_quoted(t)), "REPLY")

    def test_linkedin_subjects(self):
        for s, want in (("Priya Shah accepted your invitation", ("LI_ACCEPTED", "Priya Shah")),
                        ("You are now connected to Priya Shah", ("LI_ACCEPTED", "Priya Shah")),
                        ("Priya Shah just messaged you", ("LI_MESSAGE", "Priya Shah")),
                        ("You have 1 new message from Priya Shah", ("LI_MESSAGE", "Priya Shah")),
                        ("30 new jobs for Data Analyst in Mumbai", None), ("Your weekly job alert", None)):
            self.assertEqual(linkedin_event(s), want, s)


class Watching(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = MailCache(Path(self.tmp.name) / "c.db")
        self.g, self.posts = FakeGmail(), []
        d = date.fromtimestamp(NOW - 5 * DAY).isoformat()
        self.contacts = {k: d for k in ("priya@acme.com", "ravi@beta.com", "dead@gone.com", "ooo@slow.com", "slow@late.com")}
        g = self.g
        for i, c in enumerate(self.contacts):
            g.add(f"Sam <{ME}>", c, f"Data Analyst {i}", "Hi", 500 + i, NOW - 5 * DAY + i, mid=f"<orig{i}@gmail.com>", pdf=900_000)
        for i in range(60):
            g.add("Job alerts <alerts@naukri.com>", ME, "Jobs", "x", 7000 + i, NOW - 4 * DAY)

    def tearDown(self):
        self.cache.close()
        self.tmp.cleanup()

    def watcher(self):
        return InboxWatcher(self.cache, ME, lambda: "pw", lambda: dict(self.contacts), lambda *a: self.posts.append(a), 30, connect=lambda: self.g)

    def once(self):
        w = self.watcher()
        w._connect()
        self.posts.clear()
        w.sync_once()
        return w

    def kinds(self):
        return {e["contact"]: e["type"] for p in self.posts if p[0] == "mail" for e in p[1] if "contact" in e and e["type"] != "LINK"}

    def test_everything(self):
        self.once()
        links = [e for p in self.posts if p[0] == "mail" for e in p[1] if e["type"] == "LINK"]
        self.assertEqual(len(links), 5)
        self.assertLess(self.g.fetched_bytes, 5 * 130_000, "resume attachments must not be downloaded")
        g = self.g
        g.add("Neha <neha@acme.com>", ME, "Re: Data Analyst 0", "I have shared your profile with the hiring team.", 500, NOW, In_Reply_To="<orig0@gmail.com>")
        g.add("Ravi K <ravi@beta.com>", ME, "Re: Data Analyst 1", "Please share your updated resume.", 501, NOW)
        g.add("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", ME, "Delivery Status Notification (Failure)",
              "Your message wasn't delivered to dead@gone.com because the address couldn't be found.", 502, NOW, X_Failed_Recipients="dead@gone.com")
        g.add("Slow <ooo@slow.com>", ME, "Automatic reply: Data Analyst 3", "I am out of office. Please contact hr@slow.com", 503, NOW, Auto_Submitted="auto-replied")
        g.add("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", ME, "Delivery Status Notification (Delay)", "There was a temporary problem. slow@late.com", 504, NOW)
        g.add("Priya via LinkedIn <invitations@linkedin.com>", ME, "Karan Malhotra accepted your invitation", "x", 8001, NOW)
        g.add("Stranger <s@other.com>", ME, "Hello", "unrelated", 8002, NOW)
        self.once()
        self.assertEqual(self.kinds(), {"priya@acme.com": "PROFILE_SHARED", "ravi@beta.com": "RESUME_REQUEST", "dead@gone.com": "BOUNCE",
                                        "ooo@slow.com": "AUTO_REPLY", "slow@late.com": "BOUNCE_DELAY"})
        self.assertTrue(any(e["type"] == "LI_ACCEPTED" and e["name"] == "Karan Malhotra" for p in self.posts if p[0] == "mail" for e in p[1]))
        conv = {c["contact"]: c for c in self.cache.conversations()}
        self.assertTrue(conv["ravi@beta.com"]["needs_answer"])
        self.assertEqual(conv["priya@acme.com"]["msg"]["from_name"], "Neha")
        self.assertFalse(self.cache.has_human_reply("ooo@slow.com"))
        self.assertTrue(self.cache.has_human_reply("ravi@beta.com"))
        # nothing new: one search, no downloads, no duplicate events
        before = len(g.calls)
        self.once()
        self.assertEqual([c[0] for c in g.calls[before:]], ["SEARCH"])
        self.assertEqual(self.kinds(), {})
        # you answer from your phone: it stops asking for an answer
        g.add(f"Sam <{ME}>", "ravi@beta.com", "Re: Data Analyst 1", "Attached.", 501, NOW + 60, In_Reply_To="<x>")
        self.once()
        self.assertFalse({c["contact"]: c for c in self.cache.conversations()}["ravi@beta.com"]["needs_answer"])

    def test_contact_imported_later(self):
        self.g.add("Old <old@past.com>", ME, "Re: hi", "Let me check and get back to you.", 900, NOW - 3 * DAY)
        self.once()
        self.assertEqual(self.kinds(), {})
        self.contacts["old@past.com"] = date.fromtimestamp(NOW - 9 * DAY).isoformat()
        self.once()
        self.assertEqual(self.kinds(), {"old@past.com": "WAIT"})

    def test_reconnects(self):
        w = self.watcher()
        w.poll_seconds = 0.05
        w.stop_evt.wait = lambda s=0: time.sleep(0.01)
        w.start()
        time.sleep(0.4)
        self.g.broken = True
        time.sleep(0.3)
        self.g.add("Ravi K <ravi@beta.com>", ME, "Re: Data Analyst 1", "Thanks, noted.", 501, NOW)
        time.sleep(0.5)
        del w.stop_evt.wait
        w.stop()
        w.join(3)
        self.assertTrue(any(p[:2] == ("watch", "retry") for p in self.posts))
        self.assertEqual(self.kinds(), {"ravi@beta.com": "REPLY"})


class LinkedIn(unittest.TestCase):
    today = date(2026, 12, 16)  # a Wednesday

    def load(self):
        pp = ppl.People()
        text = (Path(__file__).parent / "fixtures" / "linkedin_notes.txt").read_text(encoding="utf-8")
        found, remarks = ppl.parse_notes(text, self.today)
        for p in found:
            old, new = pp.add(p)
            if not new and p["referral"]:
                old["referral"] = p["referral"]
        return pp, remarks

    def test_notes(self):
        pp, remarks = self.load()
        day = lambda n: pp.find(n)["next_date"]
        self.assertEqual((day("Pooja Verma"), day("Ira Chopra"), day("Simran Gill"), day("Aarav Mehta"), day("Meher Bansal")),
                         ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"))
        self.assertEqual(pp.find("Farhan Ali")["next_date"], "2026-12-17")
        self.assertEqual((pp.find("Ellie")["channel"], pp.find("Ellie")["next_date"]), ("Email", "2026-12-17"))
        self.assertEqual(pp.find("Leela Thomas")["stage"], "on_hold")
        refs = {p["company"] for p in pp.items.values() if p["referral"]}
        self.assertEqual(refs, {"Citi", "Northwind", "ISS STOXX", "MSCI", "Citco", "Quantiphi", "HMH"})
        self.assertEqual(pp.find("Raj Patil")["company"], "Citi")
        self.assertTrue(any("Arjun Nair" in r for r in remarks))
        self.assertFalse([r for r in remarks if "Could not read" in r])
        self.assertEqual(len([p for p in pp.items.values() if p["note"].startswith("From your notes")]), 26)

    def test_steps(self):
        pp = ppl.People()
        p, _ = pp.add(ppl.new_person("A B", stage="to_invite"))
        seen = []
        d = self.today
        for _ in range(7):
            seen.append(pp.next_step(p))
            if p["stage"] == "invited":
                pp.linkedin_event("LI_ACCEPTED", "A B", d)
                seen.append(pp.next_step(p))
            pp.advance(p, d)
            if p["stage"] == "closed":
                break
            d = date.fromisoformat(p["next_date"])
        self.assertEqual(seen, ["Send connection note", "Check if they accepted", "Send first message", "Send follow-up 1", "Send follow-up 2 (final)", "Close, no reply"])
        self.assertEqual(pp.invites_last_7_days(self.today), 1)

    def test_export_and_referrals(self):
        pp, _ = self.load()
        with tempfile.TemporaryDirectory() as t:
            z = Path(t) / "e.zip"
            with zipfile.ZipFile(z, "w") as f:
                f.writestr("Connections.csv", 'Notes:\n"When exporting your connection data, you may notice, some emails are missing"\n\n'
                           "First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
                           "Kunal,Desai,https://www.linkedin.com/in/kunal,,MSCI Inc.,Talent Acquisition,01 Dec 2026\n"
                           "Kiran,Rao,https://www.linkedin.com/in/kiran,,Quantiphi,HR Manager,02 Dec 2026\n")
                f.writestr("messages.csv", "CONVERSATION ID,CONVERSATION TITLE,FROM,SENDER PROFILE URL,TO,RECIPIENT PROFILE URLS,DATE,SUBJECT,CONTENT,FOLDER\n"
                           "1,,Sam Rao,u,Karan Malhotra,k,2026-12-08 10:00:00 UTC,,Hi Karan,INBOX\n"
                           "1,,Sam Rao,u,Karan Malhotra,k,2026-12-11 10:00:00 UTC,,Following up,INBOX\n"
                           '2,,Sam Rao,u,Zoya Ali,z,2026-11-01 10:00:00 UTC,,Hi Zoya,INBOX\n'
                           '2,,Zoya Ali,z,Sam Rao,u,2026-11-02 10:00:00 UTC,,"Sure, I can refer you. Send the job link",INBOX\n'
                           '2,,Sam Rao,u,Zoya Ali,z,2026-11-02 11:00:00 UTC,,Thank you,INBOX\n')
                f.writestr("Invitations.csv", "From,To,Sent At,Message,Direction,inviterProfileUrl,inviteeProfileUrl\n"
                           'Sam Rao,New Person,"12/14/26, 9:10 AM",hi,OUTGOING,u,https://www.linkedin.com/in/newp\n')
            s = ppl.merge_export(pp, ppl.load_export(z), "Sam Rao", self.today)
        self.assertEqual((s["connections"], s["conversations"], s["referral"]), (2, 2, 1))
        self.assertEqual(pp.find("Kunal Desai")["url"], "https://www.linkedin.com/in/kunal")
        self.assertEqual((pp.find("Karan Malhotra")["stage"], pp.find("Karan Malhotra")["followups"]), ("messaged", 1))
        self.assertEqual(pp.find("New Person")["stage"], "invited")
        refs = ppl.build_referrals(pp, [], str)
        z = next(r for r in refs if r["name"] == "Zoya Ali")
        self.assertEqual(z["score"], 5)
        self.assertEqual({r["name"] for r in ppl.warm_at("Quantiphi Analytics", refs, pp) if r["name"]}, {"Kiran Rao"})

    def test_real_export_shapes(self):
        """Shapes seen in the real file: notes repeated as messages, commas in names, two chats with one person."""
        U = "https://www.linkedin.com/in/"
        def m(c, frm, to, url, d, text):
            return {"conversation id": c, "from": frm, "sender profile url": U + "sam" if frm == "Sam Rao" else url, "to": to,
                    "recipient profile urls": url if frm == "Sam Rao" else U + "sam", "date": d + " 09:00:00 UTC", "content": text}
        def inv(name, url, note):
            return {"direction": "OUTGOING", "to": name, "sent at": "12/10/26, 8:00 PM", "message": note, "inviteeprofileurl": url}
        I = "Sam Rao"
        data = {"connections": [], "invitations": [inv("Asha Rao, MBA", U + "asha", "Hi Asha, note"), inv("Dev Nair", U + "dev", "Hi Dev, note"), inv("Never Came", U + "nc", "x")],
                "messages": [m("1", I, "Asha Rao, MBA", U + "asha", "2026-12-10", "Hi Asha,  note"), m("1", I, "Asha Rao, MBA", U + "asha", "2026-12-10", "I'm interested in the Data Analyst opportunity (12) at X"),
                             m("2", I, "Dev Nair", U + "dev", "2026-12-16", "Hi Dev, note"),
                             m("3", I, "Two Chats", U + "two", "2026-12-01", "Hello"), m("4", I, "Two Chats", U + "two", "2026-12-08", "Follow up"), m("4", I, "Two Chats", U + "two", "2026-12-15", "Last")]}
        pp = ppl.People()
        ppl.merge_export(pp, data, I, date(2026, 12, 18), 5)
        a = pp.find("Asha Rao")
        self.assertEqual((a["name"], a["stage"], a["followups"], a["next_date"], a["role"]), ("Asha Rao", "messaged", 0, "2026-12-17", "Data Analyst"))
        self.assertEqual(pp.find("Dev Nair")["stage"], "accepted")
        self.assertEqual(pp.find("Two Chats")["stage"], "closed")
        self.assertEqual((pp.find("Never Came")["stage"], pp.find("Never Came")["next_date"]), ("invited", ""))
        self.assertEqual(pp.invites_last_7_days(date(2026, 12, 14)), 3)

    def test_names_and_companies(self):
        pool = {ppl.norm_name(n): n for n in ("Siddiq Akbar", "Neha Yadav", "Neha Yelve", "Shubham Patil")}
        self.assertEqual(ppl.match_name("Siddiq A", pool), "Siddiq Akbar")
        self.assertIsNone(ppl.match_name("Neha Y", pool))
        self.assertIsNone(ppl.match_name("Shubham Kaisare", pool))
        self.assertTrue(ppl.same_company("Kotak Mahindra Bank Ltd", "Kotak"))
        self.assertFalse(ppl.same_company("Citi", "Citco"))


class Dates(unittest.TestCase):
    def test_when_to_write(self):
        fri = date(2026, 12, 18)
        for text, want in (("I am on leave till 5th Jan, will check once back.", "2027-01-07"),
                           ("Out of office until Monday, 21 December", "2026-12-23"),
                           ("Let me check and get back to you.", "2026-12-24"),
                           ("I am on leave this week, will revert on Monday.", "2026-12-22"),
                           ("I'll update you by next week", "2026-12-22"),
                           ("My leave ends on 28th December", "2026-12-29"),
                           ("Thanks, noted.", None), ("Posted on 10 Dec", None), ("25 years of experience", None)):
            got = sd.when_to_write(text, fri)[0]
            self.assertEqual(got and got.isoformat(), want, text)


class Reminders(Watching):
    def test_check_in_dates(self):
        g, day = self.g, lambda n: NOW - n * DAY
        g.add("Priya <priya@acme.com>", ME, "Re: Data Analyst 0", "I have shared your resume with the manager, will update you.", 500, day(4))
        g.add(f"Sam <{ME}>", "priya@acme.com", "Re: Data Analyst 0", "Thank you!", 500, day(4) + 60)
        g.add("Ravi <ravi@beta.com>", ME, "Re: Data Analyst 1", "I am on leave till 5th Jan, will check when I am back.", 501, day(3))
        g.add(f"Sam <{ME}>", "ravi@beta.com", "Re: Data Analyst 1", "Sure, thanks.", 501, day(3) + 60)
        g.add("Dead <dead@gone.com>", ME, "Re: Data Analyst 2", "Please share your resume.", 502, day(1))  # you have not answered yet
        self.once()
        got = {r["contact"]: r for r in self.cache.reminders(date.fromtimestamp(NOW), sd.add_workdays, sd.when_to_write)}
        self.assertEqual(set(got), {"priya@acme.com", "ravi@beta.com"})
        back = sd.when_to_write("I am on leave till 5th Jan", date.fromtimestamp(day(3)))[0]
        self.assertEqual((got["ravi@beta.com"]["due"], got["ravi@beta.com"]["why"][:4]), (back.isoformat(), "Back"))
        self.assertLessEqual(got["priya@acme.com"]["due"], sd.add_workdays(date.fromtimestamp(day(4)), 4).isoformat())
        self.cache.set_reminder("priya@acme.com", "2030-01-01", "Your reminder")
        self.cache.set_reminder("ravi@beta.com", stop=True)
        got = {r["contact"]: r for r in self.cache.reminders(date.fromtimestamp(NOW), sd.add_workdays, sd.when_to_write)}
        self.assertEqual(list(got), ["priya@acme.com"])
        self.assertEqual(got["priya@acme.com"]["due"], "2030-01-01")


class Pasting(unittest.TestCase):
    CHAT = """[Riya Sen ](https://www.linkedin.com/in/riya-sen-example)(She/Her)
1st degree connection· 1st
Talent Sourcing Partner at Northwind, Today
[Sam Rao](https://www.linkedin.com/in/sam-rao-example) sent the following messages at 2:09 PM
Hi Riya, I'd appreciate connecting regarding Northwind's Data Engineer opening in Pune (123456). I'd be grateful for your guidance."""

    def test_linkedin_chat(self):
        today = date(2026, 12, 18)
        info = ppl.parse_linkedin_paste(self.CHAT, today, "Sam Rao")
        self.assertEqual((info["name"], info["company"], info["job_ref"], info["job_location"]), ("Riya Sen", "Northwind", "123456", "Pune"))
        pp = ppl.People()
        p, new, _ = ppl.apply_paste(pp, info, today)
        self.assertTrue(new)
        self.assertEqual((p["stage"], pp.next_step(p)), ("accepted", "Send first message"))
        later = self.CHAT + "\nRiya Sen sent the following message at 4:10 PM\nI am on leave till 5th Jan, will check after that."
        later += "\nSam Rao sent the following message at 4:15 PM\nSure, thank you!"
        p, new, _ = ppl.apply_paste(pp, ppl.parse_linkedin_paste(later, today, "Sam Rao"), today)
        self.assertFalse(new)
        self.assertEqual((p["stage"], p["next_date"]), ("on_hold", "2027-01-07"))


class Jobs(unittest.TestCase):
    F = mon.load_config(Path(__file__).parent.parent / "career_portal_monitor" / "config.json")["filters"]

    def job(self, title, url, posted="2026-12-10"):
        return mon.Job("Acme", title, "Mumbai", url, "", "2026-12-18", posted)

    def test_reads_the_description(self):
        good = ("Responsibilities: build Power BI dashboards and write SQL queries; clean data in Python and Excel. "
                "Qualifications: 0-2 years of experience in data analysis. Apply now. ") * 3
        senior = good.replace("0-2 years", "Min Exp: 5 years")
        j = self.job("Data Analyst", "https://acme.wd3.myworkdayjobs.com/x/job/Mumbai/Data-Analyst_R1")
        today = date.today().isoformat()
        j = mon.replace(j, posted=today)
        self.assertEqual(mon.assess(j, good, {"official": True}, self.F)[0], "match")
        self.assertEqual(mon.assess(j, senior, {"official": True}, self.F)[0], "reject")
        self.assertEqual(mon.assess(j, good.replace("0-2 years of experience", "experience"), {"official": True}, self.F)[0], "check")
        self.assertEqual(mon.assess(j, good, {"official": True, "type": "Internship"}, self.F)[0], "reject")
        page = self.job("Data Quality Management", "https://www.acme.com/services/data-quality-management/", today)
        self.assertEqual(mon.assess(page, good, {"official": False}, self.F)[0], "reject")
        self.assertFalse(mon.title_ok(page, self.F))
        self.assertTrue(mon.title_ok(self.job("MIS Executive", ""), self.F))
        self.assertFalse(mon.title_ok(self.job("AVP - Data Analytics", ""), self.F))


if __name__ == "__main__":
    unittest.main()
