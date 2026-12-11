import re, json, sys, fsspec, pyarrow.parquet as pq
from concurrent.futures import ThreadPoolExecutor
BASE="https://landeconomics.blob.core.windows.net/parquets-dev/"
x=open(sys.argv[1],encoding='utf-8-sig').read()
names=[n for n in re.findall(r'<Name>(.*?)</Name>',x) if n.endswith('-parcels.parquet') and '/' not in n]
fs=fsspec.filesystem('http', headers={'x-ms-version':'2023-11-03'}, block_size=2**20)
def one(n):
    try:
        with fs.open(BASE+n,'rb') as f:
            m=pq.ParquetFile(f).metadata
            kv={k.decode():v.decode()[:2000] for k,v in (m.metadata or {}).items() if k!=b'geo'}
            return n,{'rows':m.num_rows,'cols':[m.schema.column(i).name for i in range(m.num_columns)],'kv':kv}
    except Exception as e: return n,{'error':repr(e)}
with ThreadPoolExecutor(12) as ex: res=dict(ex.map(one,names))
json.dump(res,open(sys.argv[2],'w'),indent=1)
print(len(res), sum('error' in v for v in res.values()))
