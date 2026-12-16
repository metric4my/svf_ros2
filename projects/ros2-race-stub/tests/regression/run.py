"""Run the public CLI over fresh user-only integration inputs."""
from compile import cases, compile_case, root, out, source_root
import subprocess as sp
import sys

for name in sys.argv[1:] or cases:
    compile_case(name)
    dest=out/name
    with (dest/"analysis.log").open("w") as log:
        sp.run([sys.executable,root/"analyze.py",dest/"user.bc","--sources",source_root(name),
                "--tree","--output",dest/"result.json"],stdout=log,stderr=log,check=True)
    print(name, flush=True)
