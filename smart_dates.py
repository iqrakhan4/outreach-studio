"""When should you write to someone again? Reads dates people mention in their messages.

    "I'm on leave till 5th Jan"          -> back on 6 Jan, remind on 7 Jan
    "Out of office until Monday"         -> remind the day after they are back
    "I'll update you by Friday"          -> remind the next working day after Friday
    "Let me check and get back to you"   -> remind in a few working days
No AI and no internet: plain rules, so it never sends a message anywhere.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

LEAVE = re.compile(
    r"\b(?:(?:on |my |annual |sick |casual )?(?:\w+ )?leave\b(?! (?:it|this|that|a|the|your|you))|out of (?:the )?office|\booo\b|vacation|holidays?|travel(?:l)?ing|away from|"
    r"not available|unavailable|limited access|back (?:in|at) (?:the )?office|annual leave|sick leave|wedding|festive)\b", re.I)
PROMISE = re.compile(
    r"\b(?:get back|revert|update you|keep you (?:posted|updated)|let you know|will (?:check|update|inform|share|confirm|reach out)|"
    r"come back to you|circle back|follow up with you|shared (?:your|the) (?:profile|resume|cv)|forwarded|"
    r"will be in touch|hear back|once i hear|after (?:i|we) (?:hear|check|discuss))\b", re.I)
_PHRASE = re.compile(r"\b(?:back|return\w*|until|till|til|through|thru|by|from|after|on|before|resum\w+|joining|end of|within|next|in)\b", re.I)


def add_workdays(d: date, n: int) -> date:
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def next_workday(d: date) -> date:
    return add_workdays(d, 1)


def _year_for(month: int, day: int, ref: date) -> date | None:
    try:
        d = date(ref.year, month, day)
    except ValueError:
        return None
    if (ref - d).days > 60:  # 'till 5th Jan' written in December means next year
        try:
            d = date(ref.year + 1, month, day)
        except ValueError:
            return None
    return d


_DM = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s+)?[-/ ]?\s*(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?(?:\s*'?(\d{2,4}))?\b", re.I)
_MD = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b,?(?:\s*(\d{4}))?", re.I)
_NUM = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b")
_WEEKDAY = re.compile(r"\b(?:(next|this|coming)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri)\b", re.I)
_REL = re.compile(
    r"\b(?:(tomorrow)|(day after tomorrow)|(next|coming|following) (week|month)|end of (?:this |the |next )?(week|month)|"
    r"(?:in|after|within|for|another)\s+(?:the\s+)?(?:next\s+)?(\d+|a|one|two|three|four|a few|few|a couple of|couple of)\s+(?:more\s+)?(days?|weeks?|months?)|"
    r"(early|mid|end of|late) (january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec))\b",
    re.I)
_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "a few": 3, "few": 3, "a couple of": 2, "couple of": 2}


def _dates_in(text: str, ref: date) -> list[tuple[int, date, bool]]:
    """Every date in the text: (position, date, carries its own cue such as 'next week'). ref = day it was written."""
    out: list[tuple[int, date, bool]] = []
    for m in _DM.finditer(text):
        d = _year_for(MONTHS[m.group(2)[:3].lower()], int(m.group(1)), ref)
        if d and m.group(3) and len(m.group(3)) == 4:
            d = d.replace(year=int(m.group(3)))
        if d:
            out.append((m.start(), d, False))
    for m in _MD.finditer(text):
        d = _year_for(MONTHS[m.group(1)[:3].lower()], int(m.group(2)), ref)
        if d:
            out.append((m.start(), d, False))
    for m in _NUM.finditer(text):
        a, b = int(m.group(1)), int(m.group(2))
        if re.match(r"\s*(?:years?|yrs?|%|am|pm|lpa)", text[m.end():m.end() + 6], re.I):
            continue
        if 1 <= b <= 12 and 1 <= a <= 31:  # Indian style: day first
            d = _year_for(b, a, ref)
            if d:
                out.append((m.start(), d, False))
    for m in _WEEKDAY.finditer(text):
        name = next(x for x in DAYS if x.startswith(m.group(2).lower()[:3]))
        ahead = (DAYS.index(name) - ref.weekday()) % 7 or 7
        if (m.group(1) or "").lower() == "next" and ahead < 7 and ref.weekday() < DAYS.index(name):
            ahead += 7  # 'next Friday' written on a Tuesday
        out.append((m.start(), ref + timedelta(days=ahead), bool(m.group(1))))
    for m in _REL.finditer(text):
        if m.group(1):
            d = ref + timedelta(days=1)
        elif m.group(2):
            d = ref + timedelta(days=2)
        elif m.group(4):
            if m.group(4).lower() == "week":
                d = ref + timedelta(days=7 - ref.weekday())  # Monday of next week
            else:
                d = (ref.replace(day=28) + timedelta(days=4)).replace(day=1)
        elif m.group(5):
            if m.group(5).lower() == "week":
                d = ref + timedelta(days=(4 - ref.weekday()) % 7)
            else:
                d = (ref.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        elif m.group(7):
            g = m.group(6).lower()
            n = int(g) if g.isdigit() else _WORDS.get(g, 2)
            unit = m.group(7).lower()
            d = ref + timedelta(days=n * (1 if unit.startswith("day") else 7 if unit.startswith("week") else 30))
        else:
            month = MONTHS[m.group(9)[:3].lower()]
            day = {"early": 5, "mid": 15, "end of": 28, "late": 25}[m.group(8).lower()]
            d = _year_for(month, day, ref)
            if not d:
                continue
        out.append((m.start(), d, True))
    return out


_M = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_MONTH_ONLY = re.compile(
    rf"\b(?:(by|in|early|beginning of|start of|first week of|mid|middle of|end of|after)\s+(?:the\s+)?{_M}(?!\s*\d)(?:\s+(beginning|start|first week|end))?"
    rf"|\b{_M}\s+(beginning|start|first week|end)\b)", re.I)


def _month_only(text: str, written: date) -> date | None:
    """'by January beginning', 'mid-Feb', 'end of March' -> a day in that month."""
    m = _MONTH_ONLY.search(text.replace("-", " "))
    if not m:
        return None
    cue = (m.group(1) or "") + " " + (m.group(3) or m.group(5) or "")
    month = MONTHS[(m.group(2) or m.group(4))[:3].lower()]
    day = 15 if re.search(r"mid|middle", cue) else 28 if "end" in cue else 5
    d = _year_for(month, day, written)
    return d if d and d > written else None


def when_to_write(text: str, written: date, default_days: int = 4) -> tuple[date | None, str]:
    """-> (day to write again, why). None when the message gives no reason to come back."""
    clean = re.sub(r"\s+", " ", text.replace("\u2019", "'"))
    leave = LEAVE.search(clean)
    promise = PROMISE.search(clean)
    best: tuple[date, str] | None = None
    for pos, d, cued in _dates_in(clean, written):
        if d <= written or (d - written).days > 120:
            continue
        before = clean[max(0, pos - 45):pos].lower()
        if not cued and not _PHRASE.search(before) and not leave:
            continue  # a date with no 'till/back/by' near it is usually something else
        is_until = re.search(r"\b(?:until|till|til|through|thru)\s*\W*\s*$|\b(?:until|till|til)\b[^.]{0,25}$", before)
        returning = re.search(r"(?<!get )(?<!come )\bback\b|return|resum|joining|leave ends", before)
        if (leave and not re.search(r"get back|come back|revert|update", before[-30:])) or returning:
            back = next_workday(d) if is_until else d
            if back.weekday() >= 5:
                back = next_workday(back)
            when, why = next_workday(back), f"Back from leave on {back:%d %b}"
        else:
            when, why = next_workday(d), f"Said they would update by {d:%d %b}"
        if best is None or when > best[0]:
            best = (when, why)
    if best:
        return best
    month = _month_only(clean, written)
    if month and (month - written).days <= 120:
        when = next_workday(month)
        return (next_workday(when) if leave else when), (f"Back from leave around {month:%d %b}" if leave else f"Said they would update in {month:%B}")
    if leave:
        return add_workdays(written, 5), "On leave, no return date given"
    if promise:
        return add_workdays(written, default_days), "Said they would get back to you"
    return None, ""
