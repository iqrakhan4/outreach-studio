# Career Portal Monitor

Reads company career portals and keeps only new jobs whose description fits the candidate. Outreach Studio's Jobs tab uses it; it also runs on its own. The included `c## What it does

- Checks the 66 career portals listed in `config.json`: Workday and Oracle Cloud job feeds where a company has them, a normal page request otherwise, and Chromium for JavaScript-heavy pages.
- Keeps titles that name a job (analyst, data engineer, MIS executive, management trainee...), not service pages such as "Data Quality Management".
- **Opens every new job and reads its description** (Workday and Oracle job details, or the job page and its JobPosting data):
  - **match**: in an allowed city, full time, posted in the last 30 days, asks for at most `max_required_years` (or says 0–2 years / freshers), and names at least two skills from the skills list.
  - **check**: a real posting that does not state the experience, or has almost no description.
  - everything else is left out: senior roles, internships, contract or part-time jobs, old posts, pages that are not a job posting.
- Each kept job carries short reasons, for example "Experience: 0-2 years" and "Skills: SQL, Power BI".
- Remembers previously seen jobs in `data/seen_jobs.json`, so known jobs are not read again.
- Produces CSV and HTML reports under `reports/`, and can email the HTML report through SMTP.

jobs.json`.
- Produces both CSV and HTML reports under `reports/`.
- Optionally emails the HTML report through SMTP.

## Windows setup

1. Install Python 3.11 or newer from python.org. During installation, select **Add Python to PATH**.
2. Open PowerShell in this folder.
3. Run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\run_monitor.ps1
```

On the first run, the PowerShell script creates a virtual environment, installs the packages and downloads Chromium. Later runs reuse this setup.

The `--email` option is already present in `run_monitor.ps1`, but no email is sent unless all SMTP values exist in `.env`.

## Configure optional Gmail alerts

1. Copy `.env.example` to `.env`.
2. Enable two-step verification on the sending Google account.
3. Generate a Google **App Password** and place that 16-character password in `SMTP_PASSWORD`.
4. Set `SMTP_USERNAME`, `ALERT_FROM` and `ALERT_TO`.

Do not put the normal Gmail password in `.env`, and do not commit `.env` to Git.

## Run manually

```powershell
.\.venv\Scripts\python.exe monitor.py --mode auto
```

Useful options:

```powershell
# Preview matches without recording them as seen
.\.venv\Scripts\python.exe monitor.py --mode auto --dry-run

# Run and email only if at least one new match exists
.\.venv\Scripts\python.exe monitor.py --mode auto --email

# Use browser rendering for every portal
.\.venv\Scripts\python.exe monitor.py --mode browser
```

## Schedule it daily with Windows Task Scheduler

1. Open **Task Scheduler** and choose **Create Task**.
2. Name: `Career Portal Monitor`.
3. Trigger: Daily, for example 9:00 AM.
4. Action: **Start a program**.
5. Program/script: `powershell.exe`.
6. Arguments:

```text
-NoProfile -ExecutionPolicy Bypass -File "C:\full\path\career-portal-monitor\run_monitor.ps1"
```

7. Start in:

```text
C:\full\path\career-portal-monitor
```

Use an absolute path, not the example path above.

## Adjust filters or companies

Edit `config.json` (or use *Jobs > Portals* in Outreach Studio):

- Add or remove portal objects under `sources`.
- `filters.locations` and `filters.excluded_locations`: cities to keep and to drop.
- `filters.max_required_years`: the most years of experience a job may ask for.
- `filters.role_keywords`: extra words that make a title worth reading.

## Important limitations

Career websites change their HTML and anti-bot controls. The program records portal failures in every report, but an individual source may eventually require a custom extractor. The description checks are text-based; a role that does not state the experience is kept as **check** for you to read. Always open the official job page and confirm the location, deadline and eligibility before applying.

The company list is deliberately wider than “website-only” employers. It includes portal-first employers and companies that also cross-post some vacancies to LinkedIn, because individual roles may appear earlier—or only—on the official career portal. Inclusion means the company has a Mumbai/Pune hiring channel or relevant presence; it does not mean every vacancy is based in those cities.

