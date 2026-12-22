"""Adds pip from the file in this folder, for a Python that came without it. Same method as Python's own ensurepip."""
import glob
import os
import runpy
import sys

here = os.path.dirname(os.path.abspath(__file__))
wheels = sorted(glob.glob(os.path.join(here, "pip-*.whl")))
if not wheels:
    sys.exit("No pip-*.whl file in this folder. Download the latest pip wheel from https://pypi.org/project/pip/#files, "
             "put it next to install_pip.py and run setup.bat again.")
wheel = wheels[-1]
sys.path.insert(0, wheel)
sys.argv[1:] = ["install", "--no-index", "--no-cache-dir", "--upgrade", "--force-reinstall", wheel]
runpy.run_module("pip", run_name="__main__", alter_sys=True)
