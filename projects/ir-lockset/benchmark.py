"""Wall clock from existing upstream outputs through writing each final report."""
from pathlib import Path
import json, os, subprocess, sys, time, statistics

root=Path(__file__).resolve().parent
os.chdir(root)
ros=Path('../../benchmarks/ros2')
samples={'race_node_bind':ros/'data-race/race_node_bind.cpp',
         'case2':Path('../../experiments/svf/case2-timer-completed-x74rYu/original/case2_timer_completed_buggy.cpp'),
         'twist_mux':ros/'real-world/twist_mux'}
results={}
for name,source in samples.items():
    result=Path('../ros2-race-stub/build/regression')/name/'result.json'
    out=Path('build')/name
    ast=out/'ast'
    data={'ast':[], 'ir':[]}
    cmds={'ast':['../race-bridge/bridge.py',result,source,ast], 'ir':['analyze.py',result,out]}
    for i in range(3):
        for version in (['ast','ir'] if i%2==0 else ['ir','ast']):
            start=time.perf_counter()
            subprocess.run([sys.executable,'-B',*cmds[version]],check=True,stdout=subprocess.DEVNULL)
            data[version].append(time.perf_counter()-start)
    for version,path in [('ast',ast),('ir',out)]:
        r=json.loads((path/'final_races.json').read_bytes())
        stats=r['summary']
        assert r['instrumented_sha256']==json.loads(result.read_bytes())['instrumented_sha256']
        if version=='ast':
            assert stats==json.loads((Path('../race-bridge/build')/name/'final_races.json').read_bytes())['summary']
        print(name,version,round(statistics.median(data[version]),3),stats['alignment'],
              stats['pre_lockset_candidates'],stats['filtered_by_lockset'],stats['final_races'],flush=True)
        data[version+'_summary']=stats
    results[name]=data
    Path('build/timing.json').write_text(json.dumps(results,indent=2)+'\n')
