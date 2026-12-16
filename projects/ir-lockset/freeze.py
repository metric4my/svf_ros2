from pathlib import Path
import os,hashlib
for d in ('../ros2-race','../ros2-race-stub','../race-bridge','../lockset-entry','/mnt/d/static_analyze/ros_data_race/lockset_analysis_release'):
 for p in sorted(Path(d).rglob('*')):
  s=p.lstat()
  if p.is_symlink(): h=os.readlink(p)
  elif p.is_file():
   with p.open('rb') as f: h=hashlib.file_digest(f,'sha256').hexdigest()
  else: h='dir'
  print(p,s.st_mode,s.st_mtime_ns,h)
