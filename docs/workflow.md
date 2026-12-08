# Workflow guide

This is the end-to-end process Outreach Studio was designed around. Each step can be replaced by your own tools.

## 1. Find the right people

Ask an AI assistant (or search LinkedIn yourself) for people who actually handle hiring for the role: recruiters, talent acquisition partners, or the hiring manager's team. Keep each person's name, role, company and LinkedIn link.

Tip: aim for a **few good people per company**, not dozens. Quality beats volume.

## 2. Turn LinkedIn profiles into email addresses

A profile link is not an email address. Use an email-finding service. With an AI assistant that has connectors for tools such as Hunter, Apify or Firecrawl, give it the names and profile links and ask for:

- the work email
- whether the tool **verified** it
- the person's **current** employer (people change jobs; an old address will bounce)

Rules worth keeping:

- Never guess an address from a pattern such as `first.last@company.com`.
- Treat "accept-all" and "unverified" results as uncertain.
- Note where each address came from in `address_note`.

## 3. Draft one email per person

Give your assistant the list and ask for a Python `CONTACTS` list. [`prompts.md`](prompts.md) has a prompt you can copy. Good drafts:

- are 4 to 6 short sentences
- name the specific role and company
- say one concrete thing you can bring
- do **not** attach a resume in the first message if you are writing to a stranger (you can still switch it on per email)
- do **not** say "please refer me" to someone you have never spoken to

## 4. Paste into the app

Open **Add contacts**, paste the list, click **Parse**, check the result (new / already sent / duplicate), then click **Add to Outbox**.

## 5. Review and approve

In the **Outbox**, read every email. Edit anything that does not sound like you. Click **Approve** only on emails you are happy to send. Nothing leaves the app without this.

## 6. Send

Send the approved emails. The app respects your daily limit and waits a random time between messages. Stop at any point; the rest stays in the Outbox.

## 7. Follow up in the thread

Open **Follow-ups** and click **Sync threads**, then **Check replies & bounces**. After the waiting period (default 3 working days) the app marks people as *due* and drafts a short follow-up. Follow-ups are sent as replies in the original Gmail thread. Anyone who has replied or bounced is skipped. Default maximum: 2 follow-ups per person.

## 8. Handle replies and bounces

Use **Check replies & bounces** in the Follow-ups tab to pull status from Gmail. For anyone who has written back, use **Reply in thread** in the Sent log to answer in the same conversation. For bounces, find a corrected address (re-check their current employer first) and add them again.
