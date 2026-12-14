#!/usr/bin/env python3
"""Generate opt-in candidate source tree; original 1.0 manifest stays intact."""
import argparse, pathlib, re, shutil, json, hashlib
ROOT=pathlib.Path(__file__).resolve().parents[2]
FILES=['executor/small/kernel77.cpp','executor/small/kernel78.cpp','executor/small/kernel79.cpp','executor/small/cut56.cpp','executor/component/kernel81.cpp','executor/component/flow81.cpp','executor/component/cut81.cpp','optimizer/optimizer80.cpp']
def instrument(s):
    # Pinned release sources; mask comments and string/character literals, retaining offsets.
    mask=re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',lambda m:' '*len(m[0]),s,flags=re.S)
    edits=[];counts={'classic':0,'range_braced':0,'while':0,'while_declaration_skipped':0,'range_unbraced_skipped':0}
    for m in re.finditer(r'\b(for|while)\s*\(',mask):
        a=m.end();d=1;sem=[];i=a
        while d:
            c=mask[i]
            if c=='(':d+=1
            elif c==')':d-=1
            elif c==';' and d==1:sem.append(i)
            i+=1
        b=i-1
        if m[1]=='for' and len(sem)==2:
            l,r=sem[0]+1,sem[1]; expr=s[l:r].strip() or 'true';edits.append((l,r,'(r05::tick(),('+expr+'))'));counts['classic']+=1
        elif m[1]=='while':
            if re.match(r'\s*auto\s+\w+\s*=',mask[a:b]):counts['while_declaration_skipped']+=1;continue
            edits.append((a,b,'(r05::tick(),('+s[a:b]+'))'));counts['while']+=1
        else:
            pos=i
            while pos<len(mask) and mask[pos].isspace():pos+=1
            if mask[pos]=='{':edits.append((pos+1,pos+1,'r05::tick();'));counts['range_braced']+=1
            else:counts['range_unbraced_skipped']+=1
    for l,r,v in sorted(edits,reverse=True):s=s[:l]+v+s[r:]
    return s,counts

def main():
    p=argparse.ArgumentParser();p.add_argument('out',type=pathlib.Path);a=p.parse_args();out=a.out.resolve()
    # Reject source drift before applying the pinned-source instrumentation.
    manifest={line.split(None,1)[1].strip():line.split(None,1)[0] for line in (ROOT/'SHA256SUMS').read_text().splitlines() if line.strip()}
    for f in FILES+['CMakeLists.txt']:
        if hashlib.sha256((ROOT/f).read_bytes()).hexdigest()!=manifest[f]:raise ValueError('frozen source mismatch: '+f)
    out.mkdir(parents=True,exist_ok=False)
    for d in ['core','executor','optimizer','include','storage','tests']:shutil.copytree(ROOT/d,out/d,ignore=shutil.ignore_patterns('__pycache__'))
    cm=(ROOT/'CMakeLists.txt').read_text().replace('SHARED core/core84.cpp','SHARED core/r05_control.cpp core/core84.cpp').replace('include/core84.h include/core83.h DESTINATION','include/core84.h include/core83.h include/r05_control.h DESTINATION')
    cm += "\nif(BUILD_TESTING)\n  find_package(Threads REQUIRED)\n  add_executable(r05_native_control tests/r05_native_control.cpp)\n  target_link_libraries(r05_native_control PRIVATE phydb_core Threads::Threads)\n  target_compile_options(r05_native_control PRIVATE -UNDEBUG)\n  add_test(NAME r05_native_control COMMAND r05_native_control)\nendif()\n"
    (out/'CMakeLists.txt').write_text(cm)
    shutil.copyfile(ROOT/'integration/r05/native_control_test.cpp',out/'tests/r05_native_control.cpp')
    for src,dst in [('control.cpp','core/r05_control.cpp'),('control.hpp','core/r05_control.hpp'),('control.h','include/r05_control.h')]:shutil.copyfile(ROOT/'integration/r05'/src,out/dst)
    report={}
    for f in FILES:
        path=out/f;orig=path.read_text();s,counts=instrument(orig)
        # High-degree adjacency scans otherwise have only outer-node polling.
        s=s.replace('for(auto &e:g[a])if(e.cap&&level[e.v]<0){level[e.v]=level[a]+1;q.push(e.v);}', 'for(auto &e:g[a]){r05::tick();if(e.cap&&level[e.v]<0){level[e.v]=level[a]+1;q.push(e.v);}}')
        # Recursive tree search and verification have explicit entry checks.
        s=s.replace('walk=[&](Box b){','walk=[&](Box b){r05::tick();')
        path.write_text('#include "r05_control.hpp"\n'+s)
        report[f]={'original_sha256':hashlib.sha256(orig.encode()).hexdigest(),**counts}
    (out/'instrumentation.json').write_text(json.dumps(report,indent=2)+'\n')
if __name__=='__main__':main()
