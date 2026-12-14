from pathlib import Path
import json
from statistics import median
import sys
from time import perf_counter_ns

root=Path.cwd()
sys.path[:0]=[str(root/p) for p in ('integration/tail-study','postgresql','integration/benchmark','integration/real-phy')]
from pressure import phy_scenarios
from psycopg.adapt import PyFormat, Transformer
from array_adapter import install

measurements=root/'integration-logs/real-phy/measurements.json'
cases=phy_scenarios(json.loads(measurements.read_bytes()))
inputs=[v for case in cases for v in [*case.query,*case.restricted]]
tests=[input_value for input_value in inputs]
tests.extend([[],[None],[1,None,2],[[1],[2]],[40000],[-32768,32767],
              [-32769],[2**31],[-2**63],[2**63],['abc'],[True,False]])
def collect(formats):
    result={}
    for format in formats:
        records=[]
        costs=[]
        for values in tests:
            start=perf_counter_ns()
            dumper=Transformer().get_dumper(values,format)
            payload=dumper.dump(values)
            costs.append((perf_counter_ns()-start)/1000)
            records.append((dumper.oid,dumper.format,bytes(payload) if payload is not None else None))
        result[format.name]=records,median(costs)
    return result

formats=(PyFormat.AUTO,PyFormat.TEXT,PyFormat.BINARY)
before=collect(formats)
install()
after=collect(formats)
for format in formats:
    assert before[format.name][0]==after[format.name][0],format
r={'workload_vectors':len(inputs),'additional_vectors':len(tests)-len(inputs),'bit_identical':True,
   'median_us':{format.name:{'psycopg_default':before[format.name][1],
                              'integer_array_adapter':after[format.name][1]} for format in formats}}
(root/'integration-logs/threaded-p95/array-validation.json').write_text(json.dumps(r,indent=2)+'\n')
print(json.dumps(r))
