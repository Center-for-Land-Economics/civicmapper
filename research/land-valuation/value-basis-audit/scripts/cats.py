import json, fsspec, pyarrow.parquet as pq, collections
from concurrent.futures import ThreadPoolExecutor
BASE="https://landeconomics.blob.core.windows.net/parquets-dev/"
S=json.load(open('audit/schemas.json'))
fs=fsspec.filesystem('http', headers={'x-ms-version':'2023-11-03'}, block_size=8*2**20)
def one(n):
    cols=[c for c in ['property_land_use_category','property_land_use_refined'] if c in S[n]['cols']]
    with fs.open(BASE+n,'rb') as f: df=pq.read_table(f,columns=cols).to_pandas()
    return n,{c:df[c].astype(str).value_counts().head(12).to_dict() for c in cols}
names=[n for n in S if not n.endswith('boundary.parquet')]
with ThreadPoolExecutor(8) as ex: res=dict(ex.map(one,names))
json.dump(res,open('audit/cats.json','w'),indent=1)
c=collections.Counter(); r=collections.Counter()
for v in res.values():
    for k,n in v.get('property_land_use_category',{}).items(): c[k]+=1
    for k,n in v.get('property_land_use_refined',{}).items(): r[k]+=1
print(c.most_common(40)); print(r.most_common(60))
