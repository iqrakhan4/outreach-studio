# Contributing

Thanks for helping. The project is kept small: a handful of Python files and three packages (requests, beautifulsoup4, keyring).

## Ground rules

- **Keep runtime packages to a minimum.** Ask in an issue before adding one. Dev tools (pytest, ruff) are fine.
- **No AI services inside the app.** Drafting with an assistant is up to each user, outside the app.
- **Keep the safety rails.** Nothing is sent without per-email approval, the password is only kept in the system's own password store (Windows Credential Manager / macOS Keychain) when you tick Remember, Gmail is opened read-only, and pasted contact code is never executed. Changes that weaken these will not be merged.
- **Never commit personal data**: real contacts, sent logs, settings, resumes, `mail_cache.db`, `people.json`, LinkedIn notes or exports. Use `examples/make_demo_data.py` for anything you need to show.

## Setup

```bash
python3 -m pip install -r requirements-dev.txt
xvfb-run -a python3 -m pytest -q    # Linux
python3 tests/test_engine.py
xvfb-run -a python3 tests/test_gui.py
python3 -m pytest -q career_portal_monitor/test_monitor.py
ruff check .
```

## Pull requests

1. Open an issue first for anything bigger than a small fix.
2. Add or update a test for the behaviour you changed (`tests/test_core.py` for the email logic, `tests/test_engine.py` for the inbox, reminders, LinkedIn and job reading, `tests/test_gui.py` for the window).
3. Make sure `ruff check .` and the tests pass.
4. For interface changes, attach a screenshot made with demo data.
