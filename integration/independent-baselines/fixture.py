"""Build and verify the common compressed transport for the pinned snapshot."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
from time import perf_counter
import zlib

from checkpoint_audit import ints, native_check, require
from compare_native import native_functions

ZERO = '00'*32

def words(values):
    return struct.pack(f'<{len(values)}q', *values)

def read_rows(path):
    with path.open('rb') as f:
        for line in f:
            yield line, json.loads(line)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs',type=Path)
    parser.add_argument('records',type=Path)
    parser.add_argument('library',type=Path)
    parser.add_argument('pins',type=Path)
    parser.add_argument('--pack',type=Path)
    a=parser.parse_args()
    models={r['id']:r for _,r in read_rows(a.inputs/'models.jsonl')}
    pins={p['model']:p for p in json.loads(a.pins.read_bytes())['audits']}
    require(set(pins) == set(models), "Model set differs from trusted pins")
    for key,m in models.items():
        model=words([len(m['lo']),len(m['labels']),len(m['edges'])//4,*m['offsets'],*m['labels'],
                     *m['edges'],*m['lo'],*m['hi']])
        require(m['model_hash'] == hashlib.sha256(b'M' + model).hexdigest(), 'Model hash differs')
        require(m['head'] == pins[key]['head'] and m['version'] + 1 == pins[key]['versions'] == 1801,
                'Model head or retained range differs from trusted pins')
    lib=native_functions(a.library)
    heads={key:(-1,ZERO) for key in models}
    cache=set()
    nrows=proofs=payload_bytes=0
    started=perf_counter()
    out=a.pack.open('xb') if a.pack else None
    try:
        for raw,r in read_rows(a.records):
            m=models[r['id']]
            v,parent=heads[r['id']]
            require(r['version'] == v + 1 and r['parent'] == parent, 'Historical parent or order differs')
            f,rl,rh=r['costs'],r['rl'],r['rh']
            n,k,g=len(m['lo']),len(m['labels']),len(m['edges'])//4
            packets=[bytes.fromhex(p) for p in r['packets']]
            require(1 <= len(packets) <= 65 and len(f) == k and len(rl) == len(rh) == n * (len(packets) - 1),
                    'Invalid proof context dimensions')
            frame=b''.join(words([len(p)])+p for p in packets)
            ctx=words([len(f),len(rl),len(packets),*f,*rl,*rh])+frame
            root=hashlib.sha256(b'PHYDB-SNAPSHOT-1'+bytes.fromhex(parent+m['model_hash'])+
                                words([r['version']])+ctx).hexdigest()
            require(r['root'] == root, 'Historical commitment differs')
            bind=hashlib.sha256(bytes.fromhex(m['model_hash'])+ctx).digest()
            if bind not in cache:
                for i,p in enumerate(packets):
                    lo,hi=(m['lo'],m['hi']) if not i else (rl[(i-1)*n:i*n],rh[(i-1)*n:i*n])
                    require(all(a <= b <= c <= d for a, b, c, d in zip(m['lo'], lo, hi, m['hi'])),
                            'Restricted proof exceeds model bounds')
                    native_check(lib,n,k,g,(m['offsets'],m['labels'],f,m['edges'],lo,hi),ints(p))
                    proofs+=1
                cache.add(bind)
            heads[r['id']]=(r['version'],root)
            nrows+=1
            if out:
                key=f"physical/{r['id']}/{r['version']:08}".encode()
                value=zlib.compress(raw,1)
                out.write(struct.pack('>HI',len(key),len(value))+key+value)
                payload_bytes+=len(value)
    finally:
        if out:
            out.close()
    require(nrows == 3602 and all(heads[k] == (m['version'], m['head']) for k, m in models.items()),
            'Audit did not reach both trusted heads across all 3602 versions')
    print(json.dumps({'versions':nrows,'bytes_compressed':payload_bytes,'distinct_contexts':len(cache),
                      'mathematical_proofs_verified':proofs,'ms':1000*(perf_counter()-started)}))

if __name__=='__main__':
    main()
