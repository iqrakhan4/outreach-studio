#!/usr/bin/env python3
"""Monitor company career portals and report newly discovered matching jobs."""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import os
import re
import smtplib
import sys
import queue
import threading
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

try:
    from dotenv import load_dotenv
except ImportError:  # only needed for the command-line email alert
    def load_dotenv(*_args, **_kwargs) -> bool:
        return False


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
REPORT_DIR = ROOT / "reports"
STATE_FILE = DATA_DIR / "seen_jobs.json"
USER_AGENT = "CareerPortalMonitor/1.0 (+personal job-search monitor)"


@dataclass(frozen=True)
class Job:
    company: str
    title: str
    location: str
    url: str
    text: str
    first_seen: str
    posted: str = ""

    @property
    def job_id(self) -> str:
        stable = f"{self.company}|{self.title}|{self.location}|{self.url}".lower()
        return hashlib.sha256(stable.encode("utf-8")).hexdigest()[:20]


def normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def load_config(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def fetch_with_requests(url: str, timeout_seconds: int = 35) -> str:
    response = requests.get(
        url,
        timeout=timeout_seconds,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9"},
    )
    response.raise_for_status()
    return response.text


def fetch_with_browser(url: str) -> str:
    from playwright.sync_api import sync_playwright

    timeout = int(os.getenv("PAGE_TIMEOUT_MS", "45000"))
    headless = os.getenv("HEADLESS", "true").lower() not in {"0", "false", "no"}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        page = browser.new_page(user_agent=USER_AGENT, locale="en-IN")
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        try:
            page.wait_for_load_state("networkidle", timeout=min(timeout, 15000))
        except Exception:
            pass
        page.wait_for_timeout(2500)
        content = page.content()
        browser.close()
        return content


def fetch_page(url: str, browser_mode: str) -> tuple[str, str]:
    errors: list[str] = []
    if browser_mode in {"auto", "requests"}:
        try:
            body = fetch_with_requests(url)
            visible = normalize(BeautifulSoup(body, "html.parser").get_text(" "))
            if browser_mode == "requests" or len(visible) >= 800:
                return body, "requests"
            errors.append("static page contained little visible content")
        except Exception as exc:
            errors.append(f"requests: {exc}")
    if browser_mode in {"auto", "browser"}:
        try:
            return fetch_with_browser(url), "browser"
        except Exception as exc:
            errors.append(f"browser: {exc}")
    raise RuntimeError("; ".join(errors) or "no fetch method enabled")


def likely_job_href(href: str) -> bool:
    value = href.lower()
    bad = ("javascript:", "mailto:", "tel:", "#", "/privacy", "/terms", "/login", "/about")
    if not href or value.startswith(bad):
        return False
    positive = ("job", "career", "opening", "vacanc", "position", "apply", "requisition")
    return any(token in value for token in positive)


_LINK_WORDS = re.compile(
    r"^(?:(?:apply(?: now| online)?|read more|learn more|view(?: job| details| more)?|see details|save(?: job)?|share|go to|"
    r"more details|details|know more|read full job description|opens in new window)(?:\s+(?:about|for|to))?\s*[:\-–]?\s*)+", re.I)


def clean_title(text: str) -> str:
    """'Apply Now : Data Analyst' and 'Read More about Data Analyst 3321' are both the job 'Data Analyst'."""
    text = re.sub(r"\s*\(opens in (?:a )?new (?:window|tab)\)", "", normalize(text), flags=re.I)
    return re.sub(r"\s+#?\d{5,}$", "", _LINK_WORDS.sub("", text)).strip()


def link_title(anchor) -> str:
    heading = anchor.find(["h1", "h2", "h3", "h4", "h5"])
    return clean_title(heading.get_text(" ") if heading else anchor.get("aria-label") or anchor.get("title") or anchor.get_text(" "))


def extract_jobs(company: str, source_url: str, page_html: str, today: str, default_location: str = "Not specified") -> list[Job]:
    soup = BeautifulSoup(page_html, "html.parser")
    jobs: dict[str, Job] = {}
    seen: set[tuple[str, str, str]] = set()

    for unwanted in soup(["script", "style", "noscript", "svg"]):
        unwanted.decompose()

    for anchor in soup.find_all("a", href=True):
        href = normalize(anchor.get("href", ""))
        title = link_title(anchor)
        if not title or len(title) < 3:
            continue

        # Walk up to the block that describes this one job. Stop before a block that holds other jobs too,
        # otherwise a neighbour's location or experience gets attached to this job.
        context = title
        parent = anchor
        for _ in range(4):
            parent = parent.parent
            if parent is None or parent.name in {"body", "html", "[document]"}:
                break
            others = {link_title(a).lower() for a in parent.find_all("a", href=True) if a["href"] != href and likely_job_href(a["href"])}
            if others - {"", title.lower()}:
                break
            candidate = normalize(parent.get_text(" "))
            if len(candidate) > 1800:
                break
            if len(candidate) > len(context):
                context = candidate

        if not likely_job_href(href) and not re.search(
            r"\b(analyst|analytics|intelligence|data|research|reporting|mis)\b",
            title,
            flags=re.I,
        ):
            continue

        absolute_url = urljoin(source_url, href)
        if urlparse(absolute_url).scheme not in {"http", "https"}:
            continue

        places = r"\b(Navi Mumbai|Mumbai|Pune|Thane|Airoli|Remote|Maharashtra)\b"
        address = re.sub(r"[^a-z]+", " ", unquote(urlparse(absolute_url).path), flags=re.I)  # .../job/Mumbai/Data-Analyst
        location_match = re.search(places, context, flags=re.I) or re.search(places, address, flags=re.I)
        location = location_match.group(0) if location_match else default_location
        job = Job(company, title[:220], location, absolute_url, context[:2500], today)
        same = (title.lower(), location.lower(), context)  # the title link and its 'Apply' link are one job
        if same not in seen:
            seen.add(same)
            jobs[job.job_id] = job

    return list(jobs.values())


ORACLE = re.compile(r"^(https://[^/]+\.oraclecloud\.com)/hcmUI/CandidateExperience/([\w-]+)/sites/([\w-]+)", re.I)
FEED_KEYWORDS = ("analyst", "analytics", "data", "MIS")


def get_json(url: str) -> dict:
    response = requests.get(url, timeout=35, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    response.raise_for_status()
    return response.json()


def fetch_oracle(company: str, url: str, today: str, fetch: Callable[[str], dict] = get_json) -> list[Job]:
    """Oracle career sites publish their job list as JSON, with true locations and posting dates."""
    match = ORACLE.match(url)
    if not match:
        raise ValueError("not an Oracle career site")
    host, lang, site = match.groups()
    base = (f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
            f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},facetsList=LOCATIONS,")
    jobs: dict[str, Job] = {}
    for keyword in FEED_KEYWORDS:
        query = f"limit=100,keyword={quote(keyword)},sortBy=POSTING_DATES_DESC"
        page = (fetch(base + query).get("items") or [{}])[0]
        if (page.get("TotalJobsCount") or 0) > len(page.get("requisitionList") or []):
            # a worldwide employer: ask again for India only, otherwise Mumbai jobs drown in the list
            india = next((x["Id"] for x in page.get("locationsFacet") or [] if x.get("Name") == "India"), None)
            if india:
                page = (fetch(f"{base}selectedLocationsFacet={india},{query}").get("items") or [{}])[0]
        for item in page.get("requisitionList") or []:
            places = [item.get("PrimaryLocation") or ""]
            places += [x.get("Name") or "" for x in item.get("secondaryLocations") or []]
            title = normalize((item.get("Title") or "").split("_")[0])
            number = str(item.get("Id"))
            jobs[number] = Job(
                company, title[:220], "; ".join(filter(None, places)) or "Not specified",
                f"{host}/hcmUI/CandidateExperience/{lang}/sites/{site}/job/{number}",
                normalize(item.get("ShortDescriptionStr") or "")[:2500], today, item.get("PostedDate") or "",
            )
    return list(jobs.values())


WORKDAY = re.compile(r"^https://(([\w-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)")


def post_json(url: str, body: dict) -> dict:
    response = requests.post(url, json=body, timeout=35, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    response.raise_for_status()
    return response.json()


def workday_places(facets: list, parameter: str = "") -> list[tuple[str, str, str]]:
    """Flatten Workday's nested filter list into (filter name, label, id)."""
    found: list[tuple[str, str, str]] = []
    for item in facets or []:
        name = item.get("facetParameter") or parameter
        if item.get("id") and "location" in name.lower():
            found.append((name, item.get("descriptor") or "", item["id"]))
        found += workday_places(item.get("values") or [], name)
    return found


def workday_posted(text: str, today: date) -> str:
    """'Posted Today', 'Posted Yesterday', 'Posted 5 Days Ago', 'Posted 30+ Days Ago' -> a date."""
    low = (text or "").lower()
    days = re.search(r"(\d+)(\+?) day", low)
    if days:
        return (today - timedelta(days=int(days.group(1)) + (1 if days.group(2) else 0))).isoformat()
    return today.isoformat() if "today" in low else (today - timedelta(days=1)).isoformat() if "yesterday" in low else ""


def fetch_workday(company: str, url: str, today: str, places: list[str], send: Callable[[str, dict], dict] = post_json,
                  fetch: Callable[[str], dict] = get_json) -> list[Job]:
    """Workday career sites: the same public job list that the page's own search box uses."""
    match = WORKDAY.match(url)
    if not match:
        raise ValueError("not a Workday career site")
    host, tenant, site = match.groups()
    api, day = f"https://{host}/wday/cxs/{tenant}/{site}", date.fromisoformat(today)
    applied: dict[str, list[str]] = {}
    options = workday_places(send(f"{api}/jobs", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}).get("facets") or [])
    cities = [o for o in options if any(p.lower() in o[1].lower() for p in places)]
    wanted = cities or [o for o in options if o[1].strip().lower() == "india"]
    for name, _label, key in wanted:
        if name == wanted[0][0]:  # values of one filter widen the search; a second filter would narrow it
            applied.setdefault(name, []).append(key)
    jobs: dict[str, Job] = {}
    details = 0
    for keyword in FEED_KEYWORDS:
        for offset in range(0, 100, 20):  # Workday returns nothing at all when asked for more than 20 at once
            page = send(f"{api}/jobs", {"appliedFacets": applied, "limit": 20, "offset": offset, "searchText": keyword}).get("jobPostings") or []
            for item in page:
                path, title = item.get("externalPath") or "", normalize(item.get("title") or "")
                if not path or not title or path in jobs:
                    continue
                where, text = item.get("locationsText") or "", " ".join(map(str, item.get("bulletFields") or []))
                if re.match(r"\d+ locations", where, re.I) and re.search(r"analy|data|intelligence|report|mis\b", title, re.I) and details < 25:
                    details += 1
                    try:
                        info = fetch(api + path).get("jobPostingInfo") or {}
                        where = "; ".join(filter(None, [info.get("location") or "", *(info.get("additionalLocations") or [])])) or where
                        text = BeautifulSoup(info.get("jobDescription") or "", "html.parser").get_text(" ")
                    except Exception:
                        pass  # keep the short version
                jobs[path] = Job(company, title[:220], where or "Not specified", f"https://{host}/{site}{path}",
                                 normalize(text)[:2500], today, workday_posted(item.get("postedOn") or "", day))
            if len(page) < 20:
                break
    return list(jobs.values())


_browser_slots = threading.Semaphore(2)  # two hidden Chromium windows at most, so the PC stays usable

# ---------------------------------------------------------------- reading the job description itself
ATS_HOSTS = ("oraclecloud.com", "myworkdayjobs.com", "greenhouse.io", "lever.co", "smartrecruiters.com", "darwinbox", "zohorecruit",
             "keka.com", "successfactors", "icims.com", "taleo.net", "ashbyhq.com", "freshteam.com", "jobvite.com", "recruitee.com",
             "workable.com", "phenompeople.com", "eightfold.ai", "avature.net", "brassring.com", "skillate", "turbohire", "naukri.com",
             "hirist", "instahyre", "superset", "talentrecruit", "kenexa")
NOT_A_JOB = re.compile(r"/(?:services?|solutions?|blogs?|insights?|case-stud\w*|news|press|resources?|industr\w+|about(?:-us)?|"
                       r"white-?papers?|podcasts?|events?|webinars?|products?|platform|what-we-do|our-work|enterprise-ai|"
                       r"capabilit\w+|expertise|offerings?|partners?|clients?|contact(?:-us)?|investors?|research-reports?)(?:/|$|-)", re.I)
JOB_SIGNS = ("responsibilit", "qualification", "requirement", "job description", "what you'll do", "what you will do",
             "who you are", "eligibility", "about the role", "role overview", "key result", "job type", "employment type",
             "years of experience", "must have", "good to have", "job id", "requisition")
SKILLS = {"SQL": r"\bsql\b", "Python": r"\bpython\b", "Power BI": r"\bpower ?bi\b", "Tableau": r"\btableau\b",
          "Excel": r"\b(?:ms |advanced )?excel\b", "Pandas": r"\bpandas\b", "ETL": r"\betl\b", "Dashboards": r"\bdashboard",
          "Data visualisation": r"\bdata visuali[sz]", "Statistics": r"\bstatistic", "KPIs": r"\bkpis?\b", "Reporting": r"\breporting\b",
          "Looker": r"\blooker\b", "Qlik": r"\bqlik", "MIS": r"\bmis\b", "Data analysis": r"\bdata analy[sz]", "NumPy": r"\bnumpy\b",
          "Snowflake": r"\bsnowflake\b", "Data modelling": r"\bdata model"}
FRESHER = re.compile(r"\bfreshers?\b|\bentry[- ]level\b|\b0\s*(?:-|–|to)\s*[1-3]\s*\+?\s*(?:years?|yrs?)|\bno (?:prior )?(?:work )?experience\b|"
                     r"\brecent(?:ly)? graduat|\bgraduate trainee\b|\bcampus hir|\bmanagement trainee\b|\b20(?:25|26) (?:pass|batch|graduat)", re.I)
_EXP_WORDS = re.compile(r"experience|\bexp\b|exp\s*[:.]|work(?:ing)? in|background in|track record", re.I)
_EXP_PATTERNS = (
    re.compile(r"\b(\d{1,2})(?:\.\d)?\s*\+?\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I),
    re.compile(r"\b(?:minimum|min\.?|at ?least|atleast|over|more than)\s*(?:of\s*)?(?:exp\w*\s*(?:of\s*)?[:\-]?\s*)?(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I),
    re.compile(r"\b(\d{1,2})\s*\+\s*(?:years?|yrs?)", re.I),
    re.compile(r"\b(\d{1,2})\s*(?:years?|yrs?)\s*(?:of\s*)?(?:\w+\s+){0,4}?(?:experience|exp\b)", re.I),
)
BAD_TYPE = re.compile(r"\b(?:internship|intern\b|contractual|contract (?:role|position|basis|employee|staff)|on contract|temporary|"
                      r"part[- ]time|fixed[- ]term|freelanc\w*|apprentice\w*)\b", re.I)
SENIOR_TITLE = re.compile(r"\b(?:senior|sr\.?|lead|manager|director|principal|head|architect|avp|vp|vice president|"
                          r"specialist (?:ii|iii)|analyst (?:ii|iii)|staff|expert|chief)\b", re.I)
ROLE_TITLE = re.compile(r"\b(?:analyst|data engineer|analytics engineer|management trainee|graduate trainee|"
                        r"(?:data|analytics|mis|reporting|bi|insights?|research|business intelligence) (?:associate|executive|specialist|officer|engineer|trainee))\b", re.I)


def experience_needed(text: str) -> tuple[int | None, bool, str]:
    """-> (smallest number of years the job asks for, says fresher/entry level, the words it used)."""
    low = text.replace("–", "-").replace("—", "-")
    lows: list[tuple[int, str]] = []
    for pattern in _EXP_PATTERNS:
        for m in pattern.finditer(low):
            years = int(m.group(1))
            window = low[max(0, m.start() - 70): m.end() + 70]
            if years > 20 or not _EXP_WORDS.search(window) or re.search(r"(?:company|we|our|firm|history|founded|legacy) .{0,30}$", low[max(0, m.start() - 40):m.start()], re.I):
                continue
            lows.append((years, normalize(m.group(0))))
    fresher = FRESHER.search(low)
    if not lows:
        return None, bool(fresher), fresher.group(0) if fresher else ""
    years, said = max(lows)  # 'two years of SQL and five years overall' asks for five
    return years, bool(fresher), said


def json_ld_job(soup: BeautifulSoup) -> dict:
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
            if isinstance(item, dict) and "JobPosting" in str(item.get("@type")):
                return item
    return {}


def detail_oracle(job: Job, fetch: Callable[[str], dict] = get_json) -> tuple[str, dict]:
    m = re.match(r"^(https://[^/]+)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)/job/(\w+)", job.url)
    if not m:
        return "", {}
    host, site, number = m.groups()
    item = (fetch(f'{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all&onlyData=true'
                  f'&finder=ById;Id=%22{number}%22,siteNumber={site}').get("items") or [{}])[0]
    parts = [item.get(k) or "" for k in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr", "CorporateDescriptionStr")]
    text = normalize(BeautifulSoup(" ".join(parts), "html.parser").get_text(" "))
    return text, {"type": item.get("JobSchedule") or "", "posted": (item.get("ExternalPostedStartDate") or "")[:10], "official": True}


def detail_workday(job: Job, fetch: Callable[[str], dict] = get_json) -> tuple[str, dict]:
    m = WORKDAY.match(job.url)
    if not m:
        return "", {}
    host, tenant, site = m.groups()
    path = job.url.split(f"/{site}", 1)[1]
    info = fetch(f"https://{host}/wday/cxs/{tenant}/{site}{path}").get("jobPostingInfo") or {}
    text = normalize(BeautifulSoup(info.get("jobDescription") or "", "html.parser").get_text(" "))
    where = "; ".join(filter(None, [info.get("location") or "", *(info.get("additionalLocations") or [])]))
    return text, {"type": info.get("timeType") or "", "where": where, "official": True}


def detail_page(job: Job, browser_ok: bool) -> tuple[str, dict]:
    html_text = fetch_with_requests(job.url)
    soup = BeautifulSoup(html_text, "html.parser")
    posting = json_ld_job(soup)
    for junk in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        junk.decompose()
    text = normalize(soup.get_text(" "))
    if len(text) < 600 and browser_ok and not posting:  # the page fills itself in with JavaScript
        with _browser_slots:
            soup = BeautifulSoup(fetch_with_browser(job.url), "html.parser")
        posting = json_ld_job(soup)
        for junk in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
            junk.decompose()
        text = normalize(soup.get_text(" "))
    extra: dict = {"official": bool(posting) or any(h in urlparse(job.url).netloc.lower() for h in ATS_HOSTS)}
    when = re.search(r"(?:posted|date posted|posting date|published)\s*(?:on)?\s*:?\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text, re.I)
    if when:
        try:
            extra["posted"] = date(int(when.group(3)), int(when.group(2)), int(when.group(1))).isoformat()
        except ValueError:
            pass
    if posting:
        desc = normalize(BeautifulSoup(str(posting.get("description") or ""), "html.parser").get_text(" "))
        text = desc + " " + text if desc and desc[:200] not in text else text
        extra["posted"] = str(posting.get("datePosted") or "")[:10]
        extra["type"] = " ".join(posting.get("employmentType")) if isinstance(posting.get("employmentType"), list) else str(posting.get("employmentType") or "")
        places = posting.get("jobLocation") or []
        places = places if isinstance(places, list) else [places]
        extra["where"] = "; ".join(normalize(json.dumps(p.get("address", p) if isinstance(p, dict) else p)) for p in places)[:300]
    return text, extra


def assess(job: Job, text: str, extra: dict, filters: dict) -> tuple[str, list[str]]:
    """'match' (fits a 0-2 year profile), 'check' (a real job, but something is unclear) or 'reject'."""
    title, full = job.title, f"{job.title} {text}"
    if not extra.get("official"):
        signs = sum(1 for w in JOB_SIGNS if w in full.lower())
        jobby = re.search(r"job|career|opening|position|vacanc|requisition|apply|recruit|hiring", job.url, re.I)
        if NOT_A_JOB.search(urlparse(job.url).path) or not jobby or signs < 3 or "apply" not in full.lower():
            return "reject", ["not a job posting"]
    if len(text) < 250:
        return "check", ["the posting has almost no description; open it"]
    if BAD_TYPE.search(f"{title} {extra.get('type', '')}") or BAD_TYPE.search(text[:1500]):
        return "reject", ["internship, contract or part-time"]
    where = f"{job.location} {extra.get('where', '')}".lower()
    if any(x in where for x in filters["excluded_locations"]) and not any(
            re.search(rf"(?<!navi ){re.escape(x)}", where) for x in filters["locations"]):
        return "reject", ["excluded location"]
    if not any(x in where for x in filters["locations"]) and not any(x in text.lower()[:3000] for x in filters["locations"]):
        return "reject", ["not in Mumbai or Pune"]
    posted = extra.get("posted") or job.posted
    if posted:
        try:
            age = (date.today() - date.fromisoformat(posted[:10])).days
            if age > int(filters.get("max_age_days", 30)):
                return "reject", [f"posted {age} days ago"]
        except ValueError:
            pass
    skills = [name for name, rx in SKILLS.items() if re.search(rx, text, re.I)]
    years, fresher, said = experience_needed(text)
    limit = int(filters.get("max_required_years", 1))
    reasons = []
    if years is not None and years > limit and not (fresher and years <= 2):
        return "reject", [f"asks for {said}"]
    if years is not None:
        reasons.append(f"Experience: {said}")
    elif fresher:
        reasons.append(f"Experience: {said}")
    else:
        reasons.append("Experience not stated")
    reasons.append("Skills: " + (", ".join(skills[:6]) if skills else "none of yours named"))
    if not skills:
        return "reject", ["none of your skills in the description"]
    if (years is None and not fresher) or len(skills) < 2:
        return "check", reasons
    return "match", reasons


def title_ok(job: Job, filters: dict) -> bool:
    title = job.title
    if SENIOR_TITLE.search(title) or any(w.strip().lower() in f" {title.lower()} " for w in filters["reject_title_keywords"]):
        return False
    return bool(ROLE_TITLE.search(title))  # a job title names a person ('analyst'), not a service ('Data Quality Management')


def check_source(source: dict, filters: dict, browser_mode: str, today: str,
                 known: set[str] | frozenset = frozenset()) -> tuple[int, list[tuple[Job, list[str], str]], str]:
    """-> (links looked at, [(job, reasons, 'match' | 'check' | 'known')], method used). Rejected jobs are left out."""
    name, url = source["name"], source["url"]
    candidates: list[Job] | None = None
    method = ""
    try:
        if ORACLE.match(url):
            candidates, method = fetch_oracle(name, url, today), "oracle feed"
        elif WORKDAY.match(url):
            candidates, method = fetch_workday(name, url, today, filters["locations"]), "workday feed"
    except Exception:
        candidates = None  # fall back to reading the page
    if candidates is None:
        mode = "browser" if source.get("force_browser") and browser_mode == "auto" else browser_mode
        if mode == "browser":
            with _browser_slots:
                page, method = fetch_page(url, mode)
        else:
            page, method = fetch_page(url, mode)
        candidates = extract_jobs(name, url, page, today, source.get("default_location", "Not specified"))
    hits = []
    opened = 0
    for job in candidates:
        if not title_ok(job, filters):
            continue
        quick = f"{job.location} {job.text}".lower()
        if job.location != "Not specified" and not any(x in quick for x in filters["locations"]) and "india" not in quick:
            continue
        if job.job_id in known:
            hits.append((job, [], "known"))
            continue
        if opened >= 30:
            break
        opened += 1
        try:
            if method == "oracle feed":
                text, extra = detail_oracle(job)
            elif method == "workday feed":
                text, extra = detail_workday(job)
            else:
                text, extra = detail_page(job, browser_mode != "requests")
        except Exception:
            continue  # the link does not open: not a usable posting
        verdict, reasons = assess(job, text, extra, filters)
        if verdict != "reject":
            hits.append((replace(job, text=text[:6000], posted=extra.get("posted") or job.posted), reasons, verdict))
    return len(candidates), hits, method


def scan(config: dict, browser_mode: str = "auto", progress: Callable[[int, int, str], None] | None = None,
         on_result: Callable[[str, dict], None] | None = None, known: set[str] | frozenset = frozenset()) -> dict[str, dict]:
    """Check all portals, six at a time. Returns {portal: {"count", "hits", "method"} or {"error"}}.

    on_result gets each portal as soon as it is finished. Daemon threads are used so closing the app never waits.
    """
    today = date.today().isoformat()
    sources = config["sources"]
    todo: queue.Queue = queue.Queue()
    finished: queue.Queue = queue.Queue()
    for source in sorted(sources, key=lambda s: bool(s.get("force_browser"))):  # quick ones first
        todo.put(source)

    def work() -> None:
        while True:
            try:
                source = todo.get_nowait()
            except queue.Empty:
                return
            try:
                count, hits, method = check_source(source, config["filters"], browser_mode, today, known)
                finished.put((source["name"], {"count": count, "hits": hits, "method": method}))
            except Exception as exc:
                finished.put((source["name"], {"error": str(exc).splitlines()[0][:300] if str(exc) else type(exc).__name__}))

    for _ in range(min(6, len(sources))):
        threading.Thread(target=work, daemon=True).start()
    results: dict[str, dict] = {}
    for done in range(1, len(sources) + 1):
        name, result = finished.get()
        results[name] = result
        if on_result:
            on_result(name, result)
        if progress:
            progress(done, len(sources), name)
    return results


def mentioned_experience_ranges(text: str) -> list[tuple[int, int]]:
    found: list[tuple[int, int]] = []
    patterns = [
        r"\b(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*(?:years?|yrs?)\b",
        r"\b(?:minimum|min\.?|at least)\s*(\d{1,2})\+?\s*(?:years?|yrs?)\b",
        r"\b(\d{1,2})\+\s*(?:years?|yrs?)\b",
    ]
    for index, pattern in enumerate(patterns):
        for match in re.finditer(pattern, text, flags=re.I):
            if index == 0:
                found.append((int(match.group(1)), int(match.group(2))))
            else:
                years = int(match.group(1))
                found.append((years, years))
    return found


def matches(job: Job, filters: dict) -> tuple[bool, list[str]]:
    title = job.title.lower()
    searchable = f"{job.title} {job.location} {job.text}".lower()
    reasons: list[str] = []

    if any(word.lower() in title for word in filters["reject_title_keywords"]):
        return False, ["senior title"]
    if title.endswith(" intern") or any(word.lower() in searchable for word in filters.get("reject_employment_keywords", [])):
        return False, ["internship—not full-time"]

    role_hit = next((word for word in filters["role_keywords"] if word.lower() in searchable), None)
    skill_hit = next((word for word in filters.get("skill_keywords", []) if word.lower() in searchable), None)
    if not role_hit or (not skill_hit and role_hit.lower() not in title):
        return False, ["role/skill mismatch"]
    reasons.append(f"role: {role_hit}")
    reasons.append(f"skill: {skill_hit}" if skill_hit else "skills not listed—manual check")

    max_age = int(filters.get("max_age_days", 30))
    if job.posted:
        try:
            age = (date.today() - date.fromisoformat(job.posted[:10])).days
        except ValueError:
            age = None
        if age is not None and age > max_age:
            return False, [f"posted {age} days ago"]

    excluded = next((place for place in filters["excluded_locations"] if place.lower() in searchable), None)
    if excluded:
        return False, [f"excluded location: {excluded}"]
    location_hit = next((place for place in filters["locations"] if place.lower() in searchable), None)
    if not location_hit:
        return False, ["target location not found"]
    reasons.append(f"location: {location_hit}")

    ranges = mentioned_experience_ranges(searchable)
    max_years = int(filters["max_experience_years"])
    if ranges:
        if not any(low <= max_years and low <= high for low, high in ranges):
            return False, [f"experience above {max_years} years"]
        reasons.append("experience appears eligible")
    elif not filters.get("allow_unspecified_experience", True):
        return False, ["experience not specified"]
    else:
        reasons.append("experience not specified—manual check")

    return True, reasons


def read_state() -> dict:
    if not STATE_FILE.exists():
        return {"seen": {}}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"seen": {}}


def write_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary = STATE_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(STATE_FILE)


def write_reports(jobs: list[tuple[Job, list[str]]], failures: list[str], stamp: str) -> tuple[Path, Path]:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = REPORT_DIR / f"new_jobs_{stamp}.csv"
    html_path = REPORT_DIR / f"new_jobs_{stamp}.html"

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Company", "Title", "Location", "Match reasons", "URL", "First seen"])
        for job, reasons in jobs:
            writer.writerow([job.company, job.title, job.location, "; ".join(reasons), job.url, job.first_seen])

    rows = "".join(
        "<tr>"
        f"<td>{html.escape(job.company)}</td><td>{html.escape(job.title)}</td>"
        f"<td>{html.escape(job.location)}</td><td>{html.escape('; '.join(reasons))}</td>"
        f'<td><a href="{html.escape(job.url, quote=True)}">Open job</a></td></tr>'
        for job, reasons in jobs
    ) or '<tr><td colspan="5">No new matching jobs found.</td></tr>'
    failure_html = "".join(f"<li>{html.escape(item)}</li>" for item in failures)
    document = f"""<!doctype html><html><head><meta charset="utf-8"><title>Career portal report</title>
<style>body{{font-family:Arial,sans-serif;margin:32px;color:#18202a}}table{{border-collapse:collapse;width:100%}}
th,td{{border:1px solid #d8dee8;padding:9px;text-align:left;vertical-align:top}}th{{background:#eef3f8}}
a{{color:#075fc8}}.muted{{color:#5f6b7a}}</style></head><body>
<h1>New matching jobs</h1><p class="muted">Generated {html.escape(stamp)} · {len(jobs)} new match(es)</p>
<table><thead><tr><th>Company</th><th>Role</th><th>Location</th><th>Why it matched</th><th>Application</th></tr></thead>
<tbody>{rows}</tbody></table><h2>Portal failures</h2><ul>{failure_html or '<li>None</li>'}</ul></body></html>"""
    html_path.write_text(document, encoding="utf-8")
    return csv_path, html_path


def send_email(jobs: list[tuple[Job, list[str]]], report_path: Path) -> None:
    required = ["SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "ALERT_FROM", "ALERT_TO"]
    if not all(os.getenv(key) for key in required):
        return
    if not jobs:
        return

    message = EmailMessage()
    message["Subject"] = f"{len(jobs)} new Mumbai/Pune analytics job match(es)"
    message["From"] = os.environ["ALERT_FROM"]
    message["To"] = os.environ["ALERT_TO"]
    message.set_content("\n".join(f"{job.company}: {job.title}\n{job.url}" for job, _ in jobs))
    message.add_attachment(report_path.read_bytes(), maintype="text", subtype="html", filename=report_path.name)

    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ["SMTP_PORT"]), timeout=30) as server:
        server.starttls()
        server.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
        server.send_message(message)


def run(config_path: Path, browser_mode: str, dry_run: bool, email_enabled: bool) -> int:
    load_dotenv(ROOT / ".env")
    config = load_config(config_path)
    now = datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    state = read_state()
    seen: dict = state.setdefault("seen", {})
    matched: list[tuple[Job, list[str]]] = []
    failures: list[str] = []

    results = scan(config, browser_mode, lambda done, total, name: print(f"[{done}/{total}] {name}", flush=True))
    for name, result in results.items():
        if "error" in result:
            failures.append(f"{name}: {result['error']}")
            print(f"  {name}: FAILED: {result['error']}", file=sys.stderr)
            continue
        count = 0
        for job, reasons, _verdict in result["hits"]:
            if dry_run or job.job_id not in seen:
                matched.append((job, reasons))
                count += 1
            if not dry_run:
                seen[job.job_id] = asdict(job)
        print(f"  {name}: {result['count']} candidates, {count} new match(es), via {result['method']}")

    matched.sort(key=lambda item: (item[0].company.lower(), item[0].title.lower()))
    csv_path, html_path = write_reports(matched, failures, stamp)
    if not dry_run:
        state["last_run"] = now.isoformat(timespec="seconds")
        write_state(state)
    if email_enabled:
        send_email(matched, html_path)

    print(f"\nNew matches: {len(matched)}")
    print(f"CSV report:  {csv_path}")
    print(f"HTML report: {html_path}")
    if failures:
        print(f"Portal failures: {len(failures)} (listed in report)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", dest="config_path", type=Path, default=ROOT / "config.json")
    parser.add_argument("--mode", dest="browser_mode", choices=["auto", "requests", "browser"], default="auto")
    parser.add_argument("--dry-run", action="store_true", help="Do not update the seen-job state")
    parser.add_argument("--email", dest="email_enabled", action="store_true", help="Send an email when new matches exist")
    return parser


if __name__ == "__main__":
    raise SystemExit(run(**vars(build_parser().parse_args())))

