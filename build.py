#!/usr/bin/env python3
import subprocess, sys
cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
       "--name", "puppy-home", "--collect-all", "homecore", "puppy_home.py"]
print("Running:", " ".join(cmd)); raise SystemExit(subprocess.call(cmd))
