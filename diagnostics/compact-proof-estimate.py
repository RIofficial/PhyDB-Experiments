import ctypes as c, pathlib, gzip, json, zlib, struct, time
lib=c.CDLL('libzstd.so.1')
lib.ZSTD_compress.argtypes=[c.c_void_p,c.c_size_t,c.c_void_p,c.c_size_t,c.c_int]
lib.ZSTD_compress.restype=c.c_size_t
rows=[]
for f in pathlib.Path("integration-logs/r16/synthetic-certificates").glob("*.gz"):
 for line in gzip.open(f,"rt"):
  r=json.loads(line)
  if r[0]!="object" or r[2]!='P': continue
  old=bytes.fromhex(r[5]); raw=zlib.decompress(old) if r[3] else old
  rows.append((raw,len(old)))
def shuf(raw):
 return b"".join(raw[i::8] for i in range(8))
def chunk(raw):
 return b"".join(shuf(raw[i:i+4096]) for i in range(0,len(raw),4096))
def codes(raw):
 out=bytearray()
 for (value,) in struct.iter_unpack('<q',raw):
  value=(value << 1) ^ (value >> 63)
  while value >= 128:
   out.append((value&127)|128)
   value >>= 7
  out.append(value)
 return bytes(out)
print('original',sum(x[1] for x in rows),len(rows))
for label,transform in [('raw',lambda x:x),('planes',shuf),('chunk_512',chunk),('varint',codes)]:
 corpus=[(transform(raw),len(raw)) for raw,_ in rows]
 for level in (1,3,5,8,12):
  t=time.monotonic(); sizes=0
  for data,n in corpus:
   buf=c.create_string_buffer(n+128)
   b=lib.ZSTD_compress(buf,len(buf),data,len(data),level)
   sizes+=min(n,b)
  print(label,level,sizes,round((time.monotonic()-t)*1000,2))
for label, transform in [('planes',shuf),('chunk_512',chunk),('varint',codes)]:
 corpus=[(transform(raw),len(raw)) for raw,_ in rows]
 for level in (1,3,5,6):
  t=time.monotonic()
  sizes=sum(min(n,len(zlib.compress(data,level))) for data,n in corpus)
  print('zlib',label,level,sizes,round((time.monotonic()-t)*1000,2))
