"""Can this Python run Outreach Studio? Exit code 0 = yes. Used by setup.bat."""
import sys

print("Python", sys.version.split()[0], sys.executable)
try:
    if sys.version_info < (3, 11):
        raise RuntimeError("too old, 3.11 or newer is needed")
    import ctypes, imaplib, sqlite3, ssl, zoneinfo  # noqa: F401,E401
    import tkinter
    from tkinter import ttk  # noqa: F401

    window = tkinter.Tk()  # fails here when Python's window files are missing
    window.withdraw()
    window.destroy()
    sqlite3.connect(":memory:").close()
except Exception as exc:
    print("  cannot be used:", type(exc).__name__, exc)
    sys.exit(1)
print("  works")
