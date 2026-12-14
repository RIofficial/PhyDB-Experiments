import ctypes as c, pathlib, gzip,json,zlib,time
lib=c.CDLL('libdeflate.so.0')
lib.libdeflate_alloc_compressor.argtypes=[c.c_int]
lib.libdeflate_alloc_compressor.restype=c.c_void_p
lib.libdeflate_zlib_compress.argtypes=[c.c_void_p,c.c_void_p,c.c_size_t,c.c_void_p,c.c_size_t]
lib.libdeflate_zlib_compress.restype=c.c_size_t
data=[]
for f in pathlib.Path("integration-logs/r16/synthetic-certificates").glob("*.gz"):
 for row in gzip.open(f,"rt"):
  r=json.loads(row)
  if r[0]!="object" or r[2]!='P': continue
  old=bytes.fromhex(r[5]); raw=zlib.decompress(old) if r[3] else old
  data.append((raw,c.create_string_buffer(len(raw)+100)))
for level in (6,7,8,9):
 t=time.monotonic()
 sizes=[min(len(raw),len(zlib.compress(raw,level))) for raw,_ in data]
 print('zlib',level,sum(sizes),round(1000*(time.monotonic()-t),2))
for level in (6,7,8,9,10,11,12):
 ptr=lib.libdeflate_alloc_compressor(level); t=time.monotonic()
 sizes=[min(len(raw),lib.libdeflate_zlib_compress(ptr,raw,len(raw),out,len(out)) or len(raw)) for raw,out in data]
 print('libdeflate',level,sum(sizes),round(1000*(time.monotonic()-t),2))
