# Outreach Studio

A desktop app for a job search done one person at a time: **personal, review-first emails** from your own Gmail, a live inbox that sorts the answers and reminds you when to check in, a LinkedIn tracker, a referral list, and a job board reader that keeps only the jobs that fit.

It runs on your own computer. Your contacts, sent log and inbox copy stay in plain files there; there is no server and no account.

![Today tab: everything due today](docs/images/today.png)

## Why I built this

When you are applying for jobs, the best replies usually come from a short, honest email to the right person, not from the "Easy Apply" button. But doing that at any scale turns into chaos:

- I would find recruiters on LinkedIn, but a LinkedIn profile is not an email address.
- Mass-mail tools send the same generic text to everyone, which is the quickest way to get ignored (or marked as spam).
- Within a week I could no longer remember who I had written to, who had replied, who had bounced, and who needed a nudge.
- Follow-ups sent as brand new emails look pushy. A follow-up **inside the original thread** looks like what it is: a polite reminder.

So I built a tool around one rule: **nothing is sent until a human has read and approved it.** The app does the boring parts (threading, record keeping, follow-up dates, reading replies, remembering when to check in, reading job descriptions) and leaves the judgement to me.

## How I actually use it

1. **Find the right people** for a role, and their work email addresses, with whatever tools you like.
2. **Write one short email per person** as a `Contact(...)` list (see [`docs/prompts.md`](docs/prompts.md) if you draft with an assistant) and paste it into *Add contacts*. People you have already emailed, or put on your exclude list, are blocked.
3. **Read every email** in the *Outbox*, edit it and click **Approve**. Nothing is sent without this.
4. **Send gently.** A daily limit and a random pause between messages. Sending runs in the background, so you keep working.
5. **Let the inbox work.** The app watches Gmail (read-only) and sorts every answer: call or interview, referral offer, wants your resume, shared your profile, no opening, auto-reply, bounce. Follow-ups go out as replies in the original thread, and stop by themselves when someone answers.
6. **Answer from the Inbox**, with ready replies for the common cases. After you answer, the app works out when to check in again from what they wrote ("on leave till 5th Jan", "will update by Friday", "next week") and reminds you on the day.
7. **Work LinkedIn alongside.** Copy a LinkedIn chat or profile and paste it into the *LinkedIn* tab: name, title, company, role and who wrote last are read for you, and the next step is set.
8. **Watch the job boards.** The *Jobs* tab reads company career pages, opens each new job and keeps only the ones whose description fits.

The full walk-through is in [`docs/workflow.md`](docs/workflow.md).

## Features

| Tab | What it does |
|---|---|
| **Today** | Everything due today in one list: emails to answer, check-ins, LinkedIn steps, follow-ups. |
| **Inbox** | Your outreach conversations from Gmail, sorted by what the person said. Filters for *Needs your answer* and *Waiting on them*, ready replies, **Remind me in...** and **No more reminders**. |
| **Jobs** | Reads 60+ company career pages (Workday, Oracle, page scraping). Each job's description is read: location, full time, years asked, skills, age of the post. *New* = fits, *Needs a look* = real posting that does not state the experience. Service pages, senior roles and internships are left out. |
| **LinkedIn** | Tracks each person: to invite, invited, accepted, messaged, follow-ups, replied, on hold. **Paste from LinkedIn**, your own notes, or LinkedIn's data export fill it in. Respects LinkedIn's weekly invite limit. |
| **Referrals** | Who offered or could give a referral, at which company, from email and LinkedIn. |
| **Outbox** | Review, edit and approve first emails. HTML preview, optional resume attachment. |
| **Follow-ups** | Who is due, waiting (including people on leave), replied, bounced or done. Follow-ups are sent **in the original thread**. |
| **Add contacts** | Paste `Contact(...)` code, JSON or CSV. Invalid rows are reported, not dropped. |
| **Sent log** | Everything you have sent, searchable and exportable. |
| **Settings** | Your details, signature, resume, daily limit, delays, follow-up timing and templates. |

Safety rails, all on by default:

- Nothing is sent without your approval, per email.
- An address already in the sent log can never receive a second *first* email.
- A daily send limit and a random delay between sends.
- Gmail is opened **read-only**: the app never marks anything as read, moves or deletes mail.
- Replies, auto-replies and bounces are detected, so you never follow up with someone who already answered. Out-of-office replies hold the next follow-up until the person is back.
- Your Gmail App Password is kept in memory, or in your system's own password store if you tick *Remember*. It is never written to the app's files.
- Pasted `Contact(...)` code is parsed as data, **never executed**.
- No AI service is built in. Nothing you receive is sent to a third party.

## Screenshots

| Inbox, with a reply ready | Jobs that fit | LinkedIn |
|---|---|---|
| ![Inbox](docs/images/inbox.png) | ![Jobs](docs/images/jobs.png) | ![LinkedIn](docs/images/linkedin.png) |

| Referrals | Follow-ups | Outbox |
|---|---|---|
| ![Referrals](docs/images/referrals.png) | ![Follow-ups](docs/images/followups.png) | ![Outbox](docs/images/outbox.png) |

| Add contacts | Sent log |
|---|---|
| ![Add contacts](docs/images/add_contacts.png) | ![Sent log](docs/images/sent_log.png) |

*All screenshots use the fictional demo data from `examples/make_demo_data.py`.*

## Quick start

You need **Python 3.11 or newer** with Tk. Tk ships with Python on Windows and macOS. On Debian/Ubuntu: `sudo apt install python3-tk`.

**Windows:** download the code, double-click `setup.bat` once (it finds Python, installs the packages and checks everything), then always start the app with `start.bat`.

**macOS / Linux:**

```bash
git clone https://github.com/iqrakhan4/outreach-studio.git
cd outreach-studio
python3 -m pip install -r requirements.txt
python3 outreach_studio.py
```

### Try it without Gmail

```bash
python3 examples/make_demo_data.py demo_data
OUTREACH_DIR=demo_data python3 outreach_studio.py        # macOS / Linux
$env:OUTREACH_DIR="demo_data"; python outreach_studio.py  # Windows PowerShell
```

The demo folder fills every tab with fictional people and companies (`.example` addresses): replies in the Inbox, check-in reminders, jobs, a LinkedIn list and referrals. You can click around safely; nothing can be sent unless you enter real Gmail credentials, and the inbox stays disconnected.

### Connect your Gmail

1. In your Google account, turn on **2-Step Verification**.
2. Create an **App Password** (Google Account → Security → App passwords).
3. Open the **Settings** tab and fill in your name, email, phone, LinkedIn link and resume path.
4. Type the App Password when the app asks (tick *Remember* to keep it in your system's password store), or set it beforehand:

```bash
export GMAIL_APP_PASSWORD="xxxx xxxx xxxx xxxx"            # macOS / Linux
$env:GMAIL_APP_PASSWORD = "xxxx xxxx xxxx xxxx"            # Windows PowerShell
```

Optional environment variables: `GMAIL_ADDRESS` (overrides the sender address) and `OUTREACH_DIR` (where the app keeps its files; defaults to the folder containing the script).

## Adding contacts

The *Add contacts* tab accepts three formats.

**1. Python `Contact(...)` code** (what an AI assistant produces easily)

```python
CONTACTS = [
    Contact(
        name="Jane Doe",
        email="jane.doe@example.com",
        subject="Application | Data Analyst",
        greeting="Hi Jane,",
        paragraphs=[
            "I came across the Data Analyst opening at Example Co and wanted to introduce myself.",
            "I have built dashboards in Power BI and SQL reporting for a KYC analytics team.",
            "Would you be open to considering my application?",
        ],
        address_note="From the company careers page; not verified.",
    ),
]
```

**2. JSON**: a list of objects with the same field names.

**3. CSV or TSV** with a header row: `name,email,subject,greeting,body`. Separate paragraphs in `body` with a blank line or `||`.

`address_note` is for you: record where the address came from and how sure you are.

## Where your data lives

Everything is stored next to the script (or in `OUTREACH_DIR`):

| File | Contents |
|---|---|
| `settings.json` | Your settings (no password) |
| `contacts_store.json` | Contacts and their drafts |
| `sent_log.json` | The record of every email sent, with thread IDs |
| `followup_drafts.json` | Follow-ups you have edited but not sent |
| `mail_cache.db` | A local copy of your outreach conversations from Gmail, and your reminders |
| `people.json` | Your LinkedIn list |
| `jobs_store.json` | Jobs found and what you did with them |
| `excluded_people.txt` | People never to suggest again (one per line: `Name - Company`) |
| `linkedin_notes.txt` | Optional: your own notes, read into the LinkedIn list |
| `career_portal_monitor/config.json` | The career portals to read and the job filters (locations, years, skills) |

All personal files are in `.gitignore`. **Do not commit them**, they contain other people's names and email addresses.

## Use it responsibly

This is a tool for **personal, one-to-one outreach**, not bulk marketing.

- Write each email for the person you are writing to. Mention the actual role and a real reason for contacting them.
- Keep volumes low. The defaults (15 a day, with pauses) are deliberately gentle, and Gmail applies its own sending limits.
- Do not email people who have asked you to stop. If someone replies "no thanks", thank them and leave it there.
- Only use addresses you obtained legitimately, and respect the privacy laws that apply to you.
- Treat addresses a lookup tool marks as unverified or "accept-all" as uncertain. Send one and watch for a bounce before sending more.
- Keep LinkedIn invites within LinkedIn's limits; the app counts them for you.

## Development

```bash
python3 -m pip install -r requirements-dev.txt
ruff check .
xvfb-run -a python3 -m pytest -q                         # logic + window smoke tests (Linux; drop xvfb-run on a desktop)
python3 tests/test_engine.py                             # inbox, reminders, LinkedIn, job reading
xvfb-run -a python3 tests/test_gui.py                    # the whole window against a fake Gmail
python3 -m pytest -q career_portal_monitor/test_monitor.py
```

The tests never touch the network or send email. Test data in `tests/fixtures/` is made up.

Project layout:

```
outreach_studio.py       main window: Outbox, Follow-ups, Add contacts, Sent log, Settings, send engine
studio_tabs.py           Today, Inbox, Jobs, LinkedIn and Referrals tabs
mail_engine.py           Gmail watcher (read-only IMAP), local mail cache, reply sorting, check-in reminders
smart_dates.py           reads dates people mention ("on leave till 5th Jan", "by Friday")
people.py                LinkedIn list: steps, notes, data export, "Paste from LinkedIn"
vault.py                 optional saving of the App Password in the system password store
career_portal_monitor/   career page reader and job description checks (also runs on its own)
setup.bat, start.bat     Windows setup and start (check_python.py, install_pip.py help them)
examples/                demo data generator
tests/                   tests and made-up fixtures
docs/                    workflow guide, drafting prompt, screenshots
```

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## FAQ

**Does it work with Outlook or other providers?** Not yet. It uses Gmail's SMTP and IMAP servers. Other providers would need small changes to the connection settings.

**Why an App Password and not "Sign in with Google"?** It keeps the app fully local, with no Google Cloud project to set up. The trade-off is that you create the password yourself. The app keeps it in memory, or in your system's password store if you ask it to, never in its own files.

**Will it get my account blocked?** Sending to a small number of real people, with personal text and sensible pauses, is normal use. Bulk sending of identical text is not what this is for, and Gmail may restrict accounts that do it.

## License

[MIT](LICENSE)
