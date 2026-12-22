# Career Portal Monitor

A local automation for monitoring selected company career portals and identifying newly published analytics roles relevant to a 0–2-year candidate in Mumbai or Pune.

## What it does

- Checks more than 50 career portals listed in `config.json`, spanning financial-data firms, banks, global financial institutions, analytics companies, research firms and consulting/technology employers.
- Uses a normal HTTP request when possible and Chromium for JavaScript-heavy portals.
- Searches for analytics, BI, data quality, research, reporting and related roles.
- Includes Mumbai and Pune; excludes Thane, Navi Mumbai and Airoli.
- Rejects visibly senior titles and roles whose stated minimum experience exceeds two years.
- Remembers previously seen matching vacancies in `data/seen_jobs.json`.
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

Edit `config.json`:

- Add/remove portal objects under `sources`.
- Add role titles under `role_keywords`.
- Change allowed or excluded locations.
- Set `max_experience_years`.
- Set `allow_unspecified_experience` to `false` for a stricter filter.

## Important limitations

Career websites change their HTML and anti-bot controls. The program records portal failures in every report, but an individual source may eventually require a custom extractor. Experience filtering is text-based; a role that does not publish experience is retained for manual review. Always open the official job page and confirm the location, deadline and eligibility before applying.

The company list is deliberately wider than “website-only” employers. It includes portal-first employers and companies that also cross-post some vacancies to LinkedIn, because individual roles may appear earlier—or only—on the official career portal. Inclusion means the company has a Mumbai/Pune hiring channel or relevant presence; it does not mean every vacancy is based in those cities.

