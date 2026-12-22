"""A pretend Gmail mailbox with the same answers imaplib gives, so the watcher can be tested offline."""
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime

ME = "sam@gmail.com"


class FakeGmail:
    def __init__(self):
        self.msgs, self.fetched_bytes, self.calls = [], 0, []
        self.broken = False

    def add(self, frm, to, subject, body, thr, ts, mid=None, html=None, pdf=0, **headers):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = frm, to, subject
        m["Date"] = format_datetime(datetime.fromtimestamp(ts, timezone.utc))
        m["Message-ID"] = mid or f"<m{len(self.msgs)}@x>"
        for k, v in headers.items():
            m[k.replace("_", "-")] = v
        m.set_content(body)
        if html:
            m.add_alternative(html, subtype="html")
        if pdf:
            m.add_attachment(b"%PDF" + b"0" * pdf, maintype="application", subtype="pdf", filename="Resume.pdf")
        self.msgs.append({"uid": len(self.msgs) + 101, "thr": thr, "raw": m.as_bytes(), "from": frm.lower(), "to": to.lower()})
        return m["Message-ID"]

    # imaplib surface
    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/All Mail"']

    def select(self, folder, readonly=False):
        assert readonly, "the mailbox must be opened read-only"
        assert folder == '"[Gmail]/All Mail"'
        return "OK", [b"1"]

    def response(self, _):
        return "UIDVALIDITY", [b"7"]

    def noop(self):
        if self.broken:
            self.broken = False
            raise ConnectionError("dropped")

    def logout(self):
        pass

    def uid(self, cmd, *a):
        self.calls.append((cmd, *a))
        if cmd == "SEARCH":
            c = a[1:]
            if c[0] == "UID":
                lo = int(c[1].split(":")[0])
                hit = [m["uid"] for m in self.msgs if m["uid"] >= lo] or [self.msgs[-1]["uid"]]  # Gmail quirk: * matches the last one
            elif c[0] == "OR":
                who = c[2].strip('"')
                hit = [m["uid"] for m in self.msgs if who in m["from"] or who in m["to"]]
            else:
                hit = [m["uid"] for m in self.msgs]
            return "OK", [" ".join(map(str, hit)).encode()]
        want, what, out = {int(x) for x in a[0].split(",")}, a[1], []
        for i, m in enumerate(self.msgs, 1):
            if m["uid"] not in want:
                continue
            if "HEADER.FIELDS" in what:
                head = m["raw"].split(b"\n\n", 1)[0] + b"\n\n"
                out += [(f"{i} (X-GM-THRID {m['thr']} X-GM-MSGID {9000 + m['uid']} UID {m['uid']} BODY[HEADER.FIELDS (X)] {{{len(head)}}}".encode(), head), b")"]
            else:
                n = int(re.search(r"<0\.(\d+)>", what).group(1))
                raw = m["raw"][:n]
                self.fetched_bytes += len(raw)
                out += [(f"{i} (UID {m['uid']} BODY[]<0> {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", out
