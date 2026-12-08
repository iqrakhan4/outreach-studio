"""Pure-logic tests (no window needed)."""
import json
from datetime import date, datetime, timedelta, timezone

import outreach_studio as app

IST = timezone(timedelta(hours=5, minutes=30))
S = dict(app.DEFAULT_SETTINGS)


# --------------------------------------------------------------------------- pasting contacts
PASTE = '''
CONTACTS = [
    # ACME
    Contact(
        name="Jane Doe",
        email="jane@example.com",
        subject="Application | Test",
        greeting="Hi Jane,",
        paragraphs=[
            "First paragraph (with a ) paren inside).",
            "Second " "joined by implicit concatenation.",
        ],
        address_note=("Found on the careers page; " "not verified."),
    ),
    Contact(name="Bad", email="not-an-email", subject="x", paragraphs=["long enough text here ok"]),
    Contact(name="Off", email="off@example.com", subject="S", paragraphs=["Some long enough text."], enabled=False),
]
'''


def test_parse_python_contacts_reads_without_executing():
    items, errors = app.parse_contacts_text(PASTE)
    assert [i["email"] for i in items] == ["jane@example.com", "off@example.com"]
    assert items[0]["paragraphs"][1] == "Second joined by implicit concatenation."
    assert "not verified" in items[0]["address_note"]
    assert items[1]["enabled"] is False
    assert len(errors) == 1 and "invalid email" in errors[0]


def test_parse_rejects_code_it_cannot_read_safely():
    items, errors = app.parse_contacts_text(
        'Contact(name=SOME_VAR, email="a@b.co", subject="s", paragraphs=["x"])'
    )
    assert not items and errors


def test_parse_json_and_csv():
    j, e = app.parse_contacts_text(
        '[{"name":"A B","email":"a@b.co","subject":"S","body":"para one is here\\n\\npara two is here"}]'
    )
    assert len(j) == 1 and len(j[0]["paragraphs"]) == 2 and not e
    c, e = app.parse_contacts_text(
        "name,email,subject,greeting,body\nJo Q,jo@x.com,Subj,Hi Jo,Para one||Para two"
    )
    assert len(c) == 1 and c[0]["greeting"] == "Hi Jo" and len(c[0]["paragraphs"]) == 2
    bad, e = app.parse_contacts_text("hello world")
    assert not bad and e


# --------------------------------------------------------------------------- dates and follow-up rules
def test_workdays_skip_weekends():
    assert app.workdays_between(date(2026, 11, 17), date(2026, 11, 22)) == 3  # Tue -> Sun
    assert app.workdays_between(date(2026, 11, 20), date(2026, 11, 23)) == 1  # Fri -> Mon


def _entry(sent_day, **kw):
    e = {
        "email": "x@y.com",
        "name": "X Y",
        "sent_at": f"{sent_day}T10:00:00+05:30",
        "sent_date": sent_day,
        "follow_ups": [],
        "replied": False,
        "bounced": False,
    }
    e.update(kw)
    return e


def test_followup_state_machine():
    on = date(2026, 11, 22)
    assert app.followup_state(_entry("2026-11-17"), S, on)[0] == "due"
    assert app.followup_state(_entry("2026-11-20"), S, on)[0] == "waiting"
    assert app.followup_state(_entry("2026-11-17", replied=True), S, on)[0] == "replied"
    assert app.followup_state(_entry("2026-11-17", bounced=True), S, on)[0] == "bounced"
    two = [
        {"sent_at": "2026-11-18T10:00:00+05:30"},
        {"sent_at": "2026-11-19T10:00:00+05:30"},
    ]
    assert app.followup_state(_entry("2026-11-10", follow_ups=two), S, on)[0] == "done"


def test_followup_template_handles_unknown_subject():
    e = {"email": "x@y.com", "name": "Sam Lee"}
    text = app.render_followup(S, e, 1)
    assert text.startswith("Hi Sam,") and "earlier email in case" in text
    e["subject"] = "Hello | Test"
    assert '("Hello | Test")' in app.render_followup(S, e, 1)


# --------------------------------------------------------------------------- finding the original thread
def test_pick_original_matches_despite_dashes_and_missing_subject():
    cands = [
        (
            datetime(2026, 11, 19, 13, 56, tzinfo=IST),
            "Application for Data Ops - Mumbai | Test",
            "<a@mail.gmail.com>",
        ),
        (datetime(2026, 11, 21, 9, 0, tzinfo=IST), "Something else", "<b@mail.gmail.com>"),
    ]
    mid, _, how = app.pick_original(
        cands, "Application for Data Ops \u2013 Mumbai | Test", date(2026, 11, 19)
    )
    assert (mid, how) == ("<a@mail.gmail.com>", "exact")
    mid, _, how = app.pick_original(cands, None, date(2026, 11, 19))
    assert (mid, how) == ("<a@mail.gmail.com>", "by_date")
    assert app.pick_original(cands, "Totally different", date(2026, 1, 1)) is None


# --------------------------------------------------------------------------- building emails
def test_message_has_signature_and_threading_headers():
    msg = app.build_message(
        S,
        "x@y.com",
        "Re: Hello",
        "Hi X,",
        ["A long enough paragraph for this test."],
        attach=False,
        thread_id="<orig@mail.gmail.com>",
        in_reply_to="<theirs@mail.gmail.com>",
        references="<orig@mail.gmail.com> <theirs@mail.gmail.com>",
        cc="boss@y.com",
    )
    assert msg["In-Reply-To"] == "<theirs@mail.gmail.com>"
    assert msg["References"] == "<orig@mail.gmail.com> <theirs@mail.gmail.com>"
    assert msg["Cc"] == "boss@y.com"
    plain = msg.get_body(preferencelist=("plain",)).get_content()
    html_part = msg.get_body(preferencelist=("html",)).get_content()
    for token in ("Regards,", S["sender_name"], S["mobile"], S["sender_email"]):
        assert token in plain and token in html_part


def test_preflight_catches_placeholders_and_attachment_mismatch():
    errs, warns = app.preflight(
        S, "Subj", "Hi A,", ["Hello [Name], this is a long enough paragraph."], False
    )
    assert any("Placeholder" in e for e in errs)
    errs, warns = app.preflight(
        S, "Subj", "Hi A,", ["I have attached my resume for your review, and this paragraph is long enough."], False
    )
    assert not errs and any("attachment" in w for w in warns)
    errs, _ = app.preflight(S, "", "Hi", ["x"], False)
    assert len(errs) >= 2


def test_parse_recipients_dedupes_and_flags_invalid():
    good, bad = app.parse_recipients("A <a@x.com>, a@x.com, b@y.org, nonsense")
    assert good == ["a@x.com", "b@y.org"] and bad == ["nonsense"]


# --------------------------------------------------------------------------- the sent log
def test_sent_log_merges_json_and_legacy_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "APP_DIR", tmp_path)
    monkeypatch.setattr(app, "LOG_FILE", tmp_path / "sent_log.json")
    (tmp_path / "sent_log.json").write_text(
        json.dumps(
            {
                "sent_emails": {
                    "a@x.com": {
                        "email": "a@x.com",
                        "name": "A",
                        "subject": "S",
                        "sent_at": "2026-11-17T10:00:00+05:30",
                        "sent_date": "2026-11-17",
                    }
                }
            }
        )
    )
    (tmp_path / "sent_log.csv").write_text(
        "email,name,company,sent_at\nb@x.com,B,Co,2026-11-16 11:00:00\na@x.com,A,Co,2026-11-16 11:00:00\n"
    )
    log = app.SentLog()
    assert set(log.entries) == {"a@x.com", "b@x.com"}  # a@ is not duplicated
    assert log.entries["a@x.com"]["subject"] == "S"  # JSON wins over CSV
    assert log.entries["b@x.com"]["subject"] is None  # legacy rows have no subject
    log.save()
    assert json.loads((tmp_path / "sent_log.json").read_text())["schema_version"] == 2


def test_sent_today_counts_first_followups_and_thread_replies(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "APP_DIR", tmp_path)
    monkeypatch.setattr(app, "LOG_FILE", tmp_path / "sent_log.json")
    log = app.SentLog()
    now = app.now().isoformat(timespec="seconds")
    log.entries["a@x.com"] = log._defaults(
        {
            "email": "a@x.com",
            "sent_at": now,
            "follow_ups": [{"sent_at": now}],
            "thread_replies": [{"sent_at": now}],
        }
    )
    assert log.sent_today() == 3
