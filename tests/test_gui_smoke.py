"""Headless GUI smoke tests. They skip automatically when no display is available
(on Linux CI they run under xvfb-run)."""
import json
import tkinter as tk
from tkinter import ttk

import pytest

import outreach_studio as app


def _patch_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "APP_DIR", tmp_path)
    for name in ("CONTACTS_FILE", "SETTINGS_FILE", "LOG_FILE", "DRAFTS_FILE"):
        monkeypatch.setattr(app, name, tmp_path / getattr(app, name).name)
    monkeypatch.setattr(app, "PREVIEW_DIR", tmp_path / "email_previews")


class FakeMailbox:
    """Stands in for the IMAP connection so tests never touch the network."""

    def __init__(self, *a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def find_original(self, to, subject, day):
        return ("<found-%s@mail.gmail.com>" % to, subject or "Found subject", "exact")

    def reply_since(self, *a, **k):
        return None


@pytest.fixture()
def window(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    (tmp_path / "resume.pdf").write_bytes(b"%PDF-1.4 test")
    monkeypatch.setattr(app, "Mailbox", FakeMailbox)
    shown = []
    for n in ("showinfo", "showwarning", "showerror"):
        monkeypatch.setattr(app.messagebox, n, lambda *a, _n=n, **k: shown.append((_n, str(a[1]))))
    monkeypatch.setattr(app.messagebox, "askyesno", lambda *a, **k: True)
    try:
        w = app.App()
    except tk.TclError:
        pytest.skip("no display available")
    w.update()
    w.shown = shown
    w.S.update(sender_email="me@example.com", sender_name="Test Sender", delay_min=0, delay_max=0)
    w.password = "pw"
    w.start_task = lambda target, *args: target(*args)  # run background work inline
    yield w
    w.destroy()


def _wait(w, seconds=8):
    """Sending runs in the background: let it finish."""
    import time
    end = time.time() + seconds
    while time.time() < end:
        w.update()
        time.sleep(0.02)
        if not w.running:
            w.update()
            return


class FakeSMTP:
    sent: list = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def ehlo(self):
        pass

    def starttls(self, **k):
        pass

    def login(self, u, p):
        pass

    def send_message(self, m):
        FakeSMTP.sent.append(m)


@pytest.fixture()
def smtp(monkeypatch):
    FakeSMTP.sent = []
    monkeypatch.setattr(app.smtplib, "SMTP", FakeSMTP)
    return FakeSMTP


ANN = '''Contact(name="Ann One", email="ann@alpha.com", subject="Hello A", greeting="Hi Ann,",
  paragraphs=["This is a long enough first paragraph for Ann.", "Resume attached for reference."])'''
CY = '''Contact(name="Cy Three", email="cy@gamma.com", subject="Hello C", greeting="Hi Cy,",
  paragraphs=["Broken [placeholder] text here for Cy to test.", "Resume attached for reference."])'''


def test_first_run_requires_settings(tmp_path, monkeypatch):
    _patch_paths(monkeypatch, tmp_path)
    shown = []
    monkeypatch.setattr(app.messagebox, "showinfo", lambda *a, **k: shown.append(a[1]))
    try:
        w = app.App()
    except tk.TclError:
        pytest.skip("no display available")
    try:
        assert w.S["sender_email"] == app.PLACEHOLDER_EMAIL
        assert w.ensure_password() is False and shown and "Settings" in shown[0]
    finally:
        w.destroy()


def test_batch_approve_skips_broken_drafts(window):
    w = window
    w.a_text.insert("1.0", ANN + "\n" + CY)
    w.parse_clicked()
    assert [d["_status"] for d in w.parsed] == ["new", "new"]
    w.add_parsed()
    w.o_filter.set("All")
    w.refresh_outbox()
    w.select_all(w.o_tree)
    w.update()
    w.approve_selected_first()  # Cy has a [placeholder] and must be skipped
    assert [(c.name, c.approved) for c in w.store.contacts] == [("Ann One", True), ("Cy Three", False)]


def test_send_attaches_resume_logs_and_never_sends_twice(window, smtp, tmp_path):
    w = window
    w.a_text.insert("1.0", ANN)
    w.parse_clicked()
    w.add_parsed()
    w.o_filter.set("All")
    w.refresh_outbox()
    w.o_tree.selection_set("ann@alpha.com")
    w.update()
    w.show_contact()
    w.toggle_approve_first()
    w.send_approved_first()
    _wait(w)
    assert len(smtp.sent) == 1
    assert any(p.get_content_type() == "application/pdf" for p in smtp.sent[0].walk())
    entry = json.loads((tmp_path / "sent_log.json").read_text())["sent_emails"]["ann@alpha.com"]
    assert entry["subject"] == "Hello A" and entry["sent_at"]
    # duplicate protection: approving the same address again must not send again
    w.store.get("ann@alpha.com").approved = True
    w.send_approved_first()
    _wait(w)
    assert len(smtp.sent) == 1


def _sent_entry(w, email="ann@alpha.com", **extra):
    e = w.sent._defaults(
        {
            "email": email,
            "name": "Ann One",
            "subject": "Hello A",
            "sent_at": "2026-11-10T10:00:00+05:30",
            "sent_date": "2026-11-10",
            "thread_message_id": "<orig@mail.gmail.com>",
            "thread_subject": "Hello A",
        }
    )
    e.update(extra)
    w.sent.entries[email] = e
    return e


def test_followup_is_a_threaded_reply_with_signature(window, smtp):
    w = window
    e = _sent_entry(w)
    w.f_filter.set("All")
    w.refresh_follow()
    w.f_tree.selection_set("ann@alpha.com")
    w.update()
    w.show_follow()
    w.toggle_approve_follow()
    w.send_approved_follow()
    _wait(w)
    assert len(smtp.sent) == 1
    m = smtp.sent[0]
    assert m["In-Reply-To"] == "<orig@mail.gmail.com>" and m["Subject"] == "Re: Hello A"
    assert "Regards," in m.get_body(preferencelist=("plain",)).get_content()
    assert not any(p.get_content_type() == "application/pdf" for p in m.walk())
    assert len(e["follow_ups"]) == 1


def test_replied_people_get_no_followup_but_can_be_answered_in_thread(window, smtp):
    w = window
    e = _sent_entry(
        w,
        replied=True,
        reply_details={
            "message_id": "<theirs@mail.gmail.com>",
            "references": "<orig@mail.gmail.com>",
            "in_reply_to": "<orig@mail.gmail.com>",
            "subject": "Re: Hello A",
            "from": ["ann@alpha.com"],
            "reply_to": [],
            "to": ["me@example.com", "boss@alpha.com"],
            "cc": [],
        },
    )
    w.f_filter.set("All")
    w.refresh_follow()
    assert "ann@alpha.com" not in w.f_tree.get_children()  # excluded from follow-ups
    job = app.Job(
        "reply",
        "ann@alpha.com",
        "Ann One",
        "Re: Hello A",
        "Hi Ann,",
        ["Thank you for your reply. I would love to talk this week."],
        False,
        to_addrs=["ann@alpha.com"],
        cc_addrs=["boss@alpha.com"],
    )
    w._execute(job, None)
    m = smtp.sent[-1]
    assert m["To"] == "ann@alpha.com" and m["Cc"] == "boss@alpha.com"
    assert m["In-Reply-To"] == "<theirs@mail.gmail.com>"
    assert m["References"].split() == ["<orig@mail.gmail.com>", "<theirs@mail.gmail.com>"]
    assert len(e["thread_replies"]) == 1
    e["replied"] = False  # a reply can never go to someone who has not replied
    with pytest.raises(RuntimeError):
        w._execute(job, None)


def test_sorting_filtering_and_scrollbars(window):
    w = window
    for i, name in enumerate(["Zed", "amy", "Bob"]):
        _sent_entry(w, f"{name.lower()}@co{i}.com", name=name)
    w.f_filter.set("All")
    w.refresh_follow()
    w.sort_click(w.f_tree, "name")
    names = [w.f_tree.set(i, "name") for i in w.f_tree.get_children()]
    assert names == sorted(names, key=str.lower)
    w.f_company.set("co1.com")
    w.refresh_follow()
    assert len(w.f_tree.get_children()) == 1
    assert any(isinstance(c, ttk.Scrollbar) for c in w.f_tree.master.winfo_children())
