# Workflow guide

This is the end-to-end process Outreach Studio is built around. Each step can be replaced by your own tools.

## 1. Find the right people

Look for people who actually handle hiring for the role: recruiters, talent acquisition partners, or the hiring manager's team. Keep each person's name, role, company and LinkedIn link. Aim for a **few good people per company**, not dozens.

The **Jobs** tab helps you pick where to look: it reads company career pages, opens each new job and keeps only those whose description fits your filters (city, full time, years asked, skills, posted in the last 30 days). Edit the filters and the list of portals in `career_portal_monitor/config.json` or in *Jobs > Portals*.

## 2. Work email addresses

A profile link is not an email address. Rules worth keeping:

- Never guess an address from a pattern such as `first.last@company.com`.
- Treat "accept-all" and "unverified" results as uncertain.
- Check the person's **current** employer; an old address will bounce.
- Note where each address came from in `address_note`.

## 3. Draft one email per person

Write a Python `CONTACTS` list, or ask an assistant for one ([`prompts.md`](prompts.md) has a prompt). Good drafts are 4 to 6 short sentences, name the specific role and company, say one concrete thing you can bring, and do **not** ask a stranger for a referral.

## 4. Paste, review, approve, send

*Add contacts* → paste → **Parse** → check the result (new / already sent / on your exclude list) → **Add to Outbox**. In the *Outbox*, read every email, edit it and click **Approve**. Send the approved ones; the app keeps to your daily limit and pauses between messages. Sending runs in the background.

## 5. Let the inbox work

The app watches Gmail every few minutes (read-only) and sorts each answer. The *Today* tab and the *Inbox* tab show what needs you. Follow-ups are drafted after the waiting period and sent as replies in the original thread. Anyone who answered or bounced is skipped. If someone's auto-reply says they are out of office, the next follow-up waits until they are back.

## 6. Answer, then let the app remember to check in

Answer from the *Inbox*; ready replies cover the common cases. Once you have answered, the conversation moves to **Waiting on them**, and the app picks a day to check in:

- "On leave till 5th Jan" → the second working day after they are back
- "I'll update you by Friday", "next week", "by January beginning" → that day
- anything else → 4 working days later

On the day it shows in *Today* with a small pop-up, and the reply box opens with a check-in message. **Remind me in...** sets your own date, **No more reminders** stops it. A new message from them starts it again. After three check-ins without an answer it stops by itself. Conversations that end in a "no", a wrong address or "apply on the portal" get no reminder.

## 7. LinkedIn alongside email

On LinkedIn, open the conversation or profile, press **Ctrl+A**, **Ctrl+C**, then **Paste from LinkedIn** in the *LinkedIn* tab. The name, title, company, the role and job ID from your note, and who wrote last are read for you, and the next step is set (send connection note, first message, follow-up, or check in after their leave). Now and then, import LinkedIn's own data export (*Settings > Data privacy > Get a copy of your data*) to catch accepted invites and replies. If someone on the LinkedIn list answers by email, they move to *On hold* there, so you only answer them in the Inbox.

## 8. Referrals

The *Referrals* tab gathers everyone who offered, or could give, a referral, from email and LinkedIn, so you can see who you know at a company before you apply.
