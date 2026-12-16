"""Only pass a verified snapshot to SVF. Keep the input and all frozen baselines read-only."""
import hashlib, json, os, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def extract(result, out):
    r = json.loads(result.read_bytes())
    module = result.with_name('instrumented.bc').read_bytes()
    digest = hashlib.sha256(module).hexdigest()
    if digest != r['instrumented_sha256']:
        raise ValueError('instrumented.bc SHA-256 mismatch')
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    svf = Path(os.getenv('SVF_BUILD', Path.home()/'SVF/Release-build')).resolve()
    with tempfile.TemporaryDirectory(dir=out) as d:
        bc = Path(d)/'instrumented.bc'
        bc.write_bytes(module)
        facts = Path(d)/'lock_facts.json'
        with (out/'svf.log').open('w') as log:
            subprocess.run([ROOT/'build/lock-facts', '-stat=false', '-extapi='+str(svf/'lib/extapi.bc'), bc],
                           cwd=d, env=dict(os.environ, LOCK_FACTS=str(facts), LOCK_SHA256=digest), check=True,
                           stdout=log, stderr=log)
        data = json.loads(facts.read_bytes())
        facts.replace(out/facts.name)
    return r, data
