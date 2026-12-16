"""Build and check the core execution and scheduling regressions."""
from pathlib import Path
import subprocess
import sys

tests=Path(__file__).resolve().parent
cases=["groups0","groups1","groups2","groups3","groups4","groups5","external","shared","pthread"]
for script in ("run.py","check.py"):
    subprocess.run([sys.executable,tests/"regression"/script,*cases],check=True)
