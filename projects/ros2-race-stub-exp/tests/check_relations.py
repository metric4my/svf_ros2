"""Check entity references across a completed regression directory."""
from pathlib import Path
import subprocess
import sys

reports=sorted(Path(sys.argv[1]).glob("*/result.json"))
assert reports
for report in reports:
    subprocess.run([sys.executable,Path(__file__).with_name("check_ros2ir.py"),report],check=True)
