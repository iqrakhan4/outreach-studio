# Prompt for drafting the contact list

Paste this into your AI assistant, followed by your list of people. Edit the bracketed parts.

```
I am applying for [ROLE] positions in [CITIES]. Below is a list of people with their
company, role, email address and how sure we are about the email.

For each person write ONE short, specific email as a Python Contact(...) entry,
inside a list called CONTACTS. Use exactly this shape:

Contact(
    name="Full Name",
    email="address@company.com",
    subject="Application | [ROLE] | [Company]",
    greeting="Hi [First name],",
    paragraphs=[
        "paragraph 1",
        "paragraph 2",
        "paragraph 3",
    ],
    address_note="where the email came from / how verified",
),

Rules:
- 4 to 6 short sentences in total, no long paragraphs.
- Do not send the same text to everyone. Mention the person's company and role.
- Mention one concrete skill or project of mine that fits the role: [YOUR 1-2 STRONGEST POINTS].
- Do not say "please refer me". Ask them to consider my application, or point me to the right person.
- Do not invent facts about me or the company.
- Do not include a signature; the app adds it.
- If the email is marked unverified, keep it in the list but say so in address_note.

My details:
[2-3 lines about your background]

People:
[PASTE THE LIST]
```

Then read every draft before pasting it into **Add contacts**. The assistant writes the first version; you decide what is sent.
