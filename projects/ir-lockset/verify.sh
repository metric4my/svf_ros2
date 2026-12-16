#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
bash fixture.sh
python3 -B regression.py
bash adversarial.sh
bash member_return.sh
for case in race_node_bind case2 twist_mux; do
  python3 -B analyze.py "../ros2-race-stub/build/regression/$case/result.json" "build/$case"
done
python3 -B audit.py
python3 -B - <<'PY'
from pathlib import Path
import json
for name,count in [('race_node_bind',7),('case2',4),('twist_mux',2243)]:
    r=json.loads((Path('build')/name/'final_races.json').read_bytes())
    s=r['summary']
    assert (s['pre_lockset_candidates'],s['filtered_by_lockset'],s['final_races'])==(count,0,count)
    assert s['anchor_hits']==2*count
    if name=='twist_mux':
        assert s['alignment']=={'analyzed':4096,'no_synchronous_context':390}
print('Real-world checks passed.')
PY
