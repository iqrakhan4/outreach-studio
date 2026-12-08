# Contributing

Thanks for helping. This project is intentionally small: one Python file, standard library only.

## Ground rules

- **No third-party runtime dependencies.** Dev tools (pytest, ruff) are fine.
- **Keep the safety rails.** Nothing is sent without per-email approval, the password is never written to disk, and pasted contact code is never executed. Changes that weaken these will not be merged.
- **Never commit personal data**: real contacts, sent logs, settings, resumes. Use `examples/make_demo_data.py` for anything you need to show.

## Setup

```bash
python3 -m pip install -r requirements-dev.txt
xvfb-run -a python3 -m pytest -q    # Linux
ruff check .
```

## Pull requests

1. Open an issue first for anything bigger than a small fix.
2. Add or update a test for the behaviour you changed (logic tests in `tests/test_core.py`, window tests in `tests/test_gui_smoke.py`).
3. Make sure `ruff check .` and the tests pass.
4. For interface changes, attach a screenshot made with demo data.
