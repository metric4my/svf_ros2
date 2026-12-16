import json,re,subprocess,sys
from pathlib import Path
root=Path('/opt/ros/jazzy/include')
out=Path(sys.argv[1])
ir=out/'executor_probe.ll'
subprocess.run(['clang++-18','-std=c++20','-O0','-S','-emit-llvm',*['-I'+str(x) for x in [root,*sorted(root.iterdir())] if x.is_dir()],Path(__file__).with_name('executor_probe.cpp'),'-o',ir],check=True)
slots={}
for name,body in re.findall(r'define .*?@probe_(\w+)\([^\n]*\n(.*?)^}',ir.read_text(),re.M|re.S):
    (fn,args),=re.findall(r'(?:call|invoke) void (%\w+)\((.*)\)',body)
    argc=args.count(',')+1
    defs=dict(re.findall(r'^  (%\w+) = (.*)$',body,re.M))
    p=re.match(r'load ptr, ptr (%\w+)',defs[fn])[1]
    gep=re.match(r'getelementptr(?: inbounds)? ptr, ptr (%\w+), i\d+ (\d+)',defs[p])
    v,k= (gep[1],int(gep[2])) if gep else (p,0)
    recv=re.match(r'load ptr, ptr (%\w+)',defs[v])[1]
    assert args.split(',')[0].split()[-1]==recv
    slots[name]=(k,argc)
if len(slots)!=12 or not slots['single']==slots['multi']==slots['spin']:
    raise ValueError('incompatible Executor vtables')
del slots['single'],slots['multi']
assert len(set(k for k,n in slots.values()))==len(slots)
rows=[]
for method,(k,n) in slots.items():
    kind='spin' if method.startswith('spin') else method.removesuffix('_base')
    rows.append(dict(slot=k,method=method,kind=kind,min_args=n,max_args=n))
(out/'executor_vtable_map.json').write_text(json.dumps(rows,indent=2))
print(slots)
