import json, fsspec, numpy as np, pandas as pd, pyarrow.parquet as pq
from concurrent.futures import ThreadPoolExecutor
BASE="https://landeconomics.blob.core.windows.net/parquets-dev/"
S=json.load(open('audit/schemas.json'))
fs=fsspec.filesystem('http', headers={'x-ms-version':'2023-11-03'}, block_size=8*2**20)
def pick(cols,*c):
    for x in c:
        if x in cols: return x
def one(n):
    cols=S[n]['cols']
    lc=pick(cols,'current_full_land_value','REALLANDVA'); ic=pick(cols,'improvement_value','REALIMPROV'); tc=pick(cols,'full_market_value','TLLDIMPROV')
    ac=pick(cols,'land_area_acres','land_area_sqft','area_sqft'); pc=pick(cols,'land_value_per_sqft','REALLANDVA_per_sqft')
    use=[c for c in [lc,ic,tc,ac,pc,'property_land_use_category','county'] if c and c in cols]
    with fs.open(BASE+n,'rb') as f: df=pq.read_table(f,columns=list(dict.fromkeys(use))).to_pandas()
    L=df[lc].astype(float); I=df[ic].astype(float) if ic else None; T=df[tc].astype(float) if tc else (L+I if I is not None else L)
    if ac=='land_area_acres': A=df[ac].astype(float)*43560
    elif ac: A=df[ac].astype(float)
    elif pc: A=L/df[pc].astype(float)
    else: A=pd.Series(np.nan,index=df.index)
    cat=df['property_land_use_category'].astype(str).str.lower()
    sf=cat.isin(['single family','single family residential','residential','single-family','sfr'])|cat.str.startswith('single family')
    m=sf&(L>1)&(T>L*1.0001)&(A>500)&(A<5*43560)
    out={'sf_n':int(m.sum())}
    if m.sum()<50: return n,out
    g=lambda s: [round(float(x),3) for x in s.quantile([.1,.5,.9])]
    out.update(sf_total=g(T[m]), sf_land=g(L[m]), sf_lot_sqft=g(A[m]), sf_land_psf=g((L/A)[m]), sf_land_share=g((L/T)[m]))
    # schedule signature: how much land value varies with lot size (log-log slope); per-lot pricing -> ~0, per-sqft -> ~1
    x=np.log(A[m]); y=np.log(L[m]); out['sf_land_lot_elasticity']=round(float(np.polyfit(x,y,1)[0]),3)
    # allocation signature: correlation of land with improvement value among SF (land should be fairly independent once location controlled; raw corr is weak signal)
    out['sf_corr_logL_logI']=round(float(np.corrcoef(np.log(L[m]),np.log(T[m]-L[m]))[0,1]),3)
    out['sf_land_share_cv']=round(float((L/T)[m].std()/(L/T)[m].mean()),3)
    if 'county' in df: out['sf_by_county']={k:int(v) for k,v in df.loc[m,'county'].value_counts().head(6).items()}
    return n,out
def safe(n):
    try: return one(n)
    except Exception as e: return n,{'error':repr(e)}
names=[n for n in S if not n.endswith('boundary.parquet')]
with ThreadPoolExecutor(8) as ex: res=dict(ex.map(safe,names))
json.dump(res,open('audit/sf_stats.json','w'),indent=1)
print(f"{'file':32} {'sf_n':>7} {'total p10/50/90':>30} {'land p50':>9} {'lot p50':>7} {'$/sf p50':>8} {'share p10/50/90':>20} {'elast':>6} {'shCV':>5}")
for k in sorted(res):
    v=res[k]
    if 'error' in v: print(k,v['error'][:100]); continue
    if 'sf_total' not in v: print(f"{k[:-16]:32} {v['sf_n']:>7}  (too few SF)"); continue
    print(f"{k[:-16]:32} {v['sf_n']:>7} {str([int(x) for x in v['sf_total']]):>30} {int(v['sf_land'][1]):>9} {int(v['sf_lot_sqft'][1]):>7} {v['sf_land_psf'][1]:>8.2f} {str(v['sf_land_share']):>20} {v['sf_land_lot_elasticity']:>6} {v['sf_land_share_cv']:>5}")
