from pathlib import Path
from hashlib import sha256
import ast, json, subprocess

old='406c232'
paths={
  'integration/r08/soak_matrix.py':['worker','RATES','layout','read_verified','publish'],
  'integration/benchmark/run.py':['measure','read_one','sql_certified','connect'],
}
found={}
for path,names in paths.items():
    old_text=subprocess.check_output(['git','show',f'{old}:{path}']).decode()
    new_text=Path(path).read_text(encoding='utf-8')
    def fields(text):
        items={}
        for node in ast.parse(text).body:
            if isinstance(node,ast.FunctionDef) and node.name in names:
                items[node.name]=ast.get_source_segment(text,node)
            if isinstance(node,ast.Assign) and getattr(node.targets[0],'id',None) in names:
                items[node.targets[0].id]=ast.get_source_segment(text,node)
        return items
    a,b=fields(old_text),fields(new_text)
    assert a==b and set(a)==set(names),path
    found[path]={name:sha256(src.encode()).hexdigest() for name,src in a.items()}
Path('integration-logs/native-history/driver-verification.json').write_text(json.dumps({'reference_commit':old,'source_matches':found},indent=2)+'\n')
