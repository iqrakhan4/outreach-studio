# Outreach Studio

A small desktop app for sending **personal, review-first job-search emails** from your own Gmail, and for keeping track of every one of them afterwards: who you wrote to, who replied, who bounced, and who is due a follow-up.

It is a single Python file. No third-party packages, no accounts, no server. Your contacts and your sent log stay in plain files on your own computer.

![Outbox](docs/images/outbox.png)

## Why I built this

When you are applying for jobs, the best replies usually come from a short, honest email to the right person, not from the "Easy Apply" button. But doing that at any scale turns into chaos:

- I would find recruiters on LinkedIn, but a LinkedIn profile is not an email address.
- Mass-mail tools send the same generic text to everyone, which is the quickest way to get ignored (or marked as spam).
- Within a week I could no longer remember who I had written to, who had replied, who had bounced, and who needed a nudge.
- Follow-ups sent as brand new emails look pushy. A follow-up **inside the original thread** looks like what it is: a polite reminder.

So I built a tool around one rule: **nothing is sent until a human has read and approved it.** The app does the boring parts (threading, record keeping, follow-up dates, bounce detection) and leaves the judgement to me.

## How I actually use it

This is the workflow the app was built for. You can swap any step for your own tools.

1. **Find people.** I ask an AI assistant for the recruiters or team members at companies hiring for the role I want, with their LinkedIn profile links.
2. **Find work email addresses.** I hand those names and profile links to Claude with email-finding connectors (Hunter, Apify, Firecrawl and similar). It returns an address for each person, and tells me which ones are verified and which are only guesses by the provider.
3. **Draft the emails.** I give the list to an AI assistant and ask it to write one short, specific email per person as a Python `CONTACTS` list (see [`docs/prompts.md`](docs/prompts.md) for the prompt).
4. **Paste into the app.** *Add contacts* tab, paste, click **Parse**, then **Add to Outbox**. Each person is marked new, already in the Outbox, already sent, or duplicate, and bad rows are reported.
5. **Read every email.** In the *Outbox* tab I read each draft, edit it, and click **Approve**. This is the step that matters.
6. **Send gently.** The app sends approved emails with a daily limit and a random pause between messages.
7. **Follow up in the thread.** The *Follow-ups* tab shows who is due. Follow-ups are sent as replies inside the original Gmail thread. Use **Sync threads** and **Check replies & bounces** first; people who have replied or bounced are skipped automatically.
8. **Answer replies.** From the *Sent log*, *Reply in thread* lets me answer anyone who has written back, in the same conversation.

The full walk-through is in [`docs/workflow.md`](docs/workflow.md).

## Features

| Tab | What it does |
|---|---|
| **Outbox** | Review, edit and approve first emails. HTML preview, optional resume attachment, send selected or all approved. |
| **Follow-ups** | Shows who is due, waiting, replied, bounced or done, with **Sync threads** and **Check replies & bounces** buttons. Sends follow-ups **in the original thread** (`In-Reply-To` / `References`), up to a limit you choose. |
| **Add contacts** | Paste `Contact(...)` code, a JSON list or a CSV. Invalid rows are reported, not silently dropped. |
| **Sent log** | Everything you have sent, searchable and exportable. **Reply in thread** answers people who have replied. |
| **Settings** | Your name, signature, resume, daily limit, delay between sends, follow-up timing and follow-up templates. |
| **Help** | In-app guide. |

Safety rails, all on by default:

- Nothing is sent without your approval, per email.
- An address already in the sent log can never receive a second *first* email.
- A daily send limit (default 15) and a random delay between sends (default 45 to 90 seconds).
- Replies and bounces are detected over IMAP, so you never follow up with someone who already answered.
- Your Gmail App Password is kept **in memory only**. It is never written to disk.
- Pasted `Contact(...)` code is parsed as data, **never executed**.
- If a follow-up cannot be placed in the original thread, it is not sent as a loose email unless you turn that on.

## Screenshots

| Follow-ups | Add contacts | Sent log |
|---|---|---|
| ![Follow-ups](docs/images/followups.png) | ![Add contacts](docs/images/add_contacts.png) | ![Sent log](docs/images/sent_log.png) |

*All screenshots use fictional demo data.*

## Quick start

You need **Python 3.11 or newer** with Tk. Tk ships with Python on Windows and macOS. On Debian/Ubuntu: `sudo apt install python3-tk`.

```bash
git clone https://github.com/iqrakhan4/outreach-studio.git
cd outreach-studio
python3 outreach_studio.py
```

### Try it without Gmail

```bash
python3 examples/make_demo_data.py demo_data
OUTREACH_DIR=demo_data python3 outreach_studio.py        # macOS / Linux
$env:OUTREACH_DIR="demo_data"; python outreach_studio.py  # Windows PowerShell
```

The demo folder contains fictional people at `example.com`. You can click around safely; nothing can be sent unless you enter real Gmail credentials.

### Connect your Gmail

1. In your Google account, turn on **2-Step Verification**.
2. Create an **App Password** (Google Account → Security → App passwords).
3. Open the **Settings** tab and fill in your name, email, phone, LinkedIn link and resume path.
4. Either type the App Password when the app asks, or set it beforehand:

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
| `email_previews/` | HTML previews |

All of these are in `.gitignore`. **Do not commit them**, they contain other people's email addresses.

## Use it responsibly

This is a tool for **personal, one-to-one outreach**, not bulk marketing.

- Write each email for the person you are writing to. Mention the actual role and a real reason for contacting them.
- Keep volumes low. The defaults (15 a day, with pauses) are deliberately gentle, and Gmail applies its own sending limits.
- Do not email people who have asked you to stop. If someone replies "no thanks", thank them and leave it there.
- Only use addresses you obtained legitimately, and respect the privacy laws that apply to you.
- Treat addresses a lookup tool marks as unverified or "accept-all" as uncertain. Send one and watch for a bounce before sending more.

## Development

```bash
python3 -m pip install -r requirements-dev.txt
xvfb-run -a python3 -m pytest -q     # Linux; the window tests need a display
python3 -m pytest -q                 # elsewhere with a desktop
ruff check .
```

Without a display, the window tests are skipped and the pure-logic tests still run. CI runs everything under a virtual display on Python 3.11 to 3.13.

Project layout:

```
outreach_studio.py     the whole app (logic first, then the Tk interface)
examples/              demo data generator
tests/                 logic tests and window smoke tests
docs/                  workflow guide, prompt for drafting emails, screenshots
```

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).

## FAQ

**Does it work with Outlook or other providers?** Not yet. It uses Gmail's SMTP and IMAP servers. Other providers would need small changes to the connection settings.

**Why an App Password and not "Sign in with Google"?** It keeps the app dependency-free and fully local. The trade-off is that you create the password yourself, and the app never stores it.

**Will it get my account blocked?** Sending to a small number of real people, with personal text and sensible pauses, is normal use. Bulk sending of identical text is not what this is for, and Gmail may restrict accounts that do it.

## License

[MIT](LICENSE)
