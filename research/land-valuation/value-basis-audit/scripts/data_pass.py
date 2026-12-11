import json, sys, fsspec, numpy as np, pandas as pd, pyarrow.parquet as pq
from concurrent.futures import ThreadPoolExecutor
BASE="https://landeconomics.blob.core.windows.net/parquets-dev/"
S=json.load(open('audit/schemas.json'))
fs=fsspec.filesystem('http', headers={'x-ms-version':'2023-11-03'}, block_size=8*2**20)
WANT=['current_full_land_value','improvement_value','full_market_value','REALLANDVA','REALIMPROV','TLLDIMPROV',
      'land_value_per_sqft','REALLANDVA_per_sqft','land_area_acres','area_sqft','land_area_sqft','property_land_use_category',
      'property_land_use_refined','exemption_flag','likely_remnant','county','tax_year','valuation_year','value_basis','land_value_basis']
def pick(cols,*c):
    for x in c:
        if x in cols: return x
def one(n):
    cols=S[n]['cols']; use=[c for c in WANT if c in cols]
    try:
        with fs.open(BASE+n,'rb') as f:
            df=pq.read_table(f,columns=use).to_pandas()
    except Exception as e: return n,{'error':repr(e)}
    L=df[pick(cols,'current_full_land_value','REALLANDVA')].astype(float) if pick(cols,'current_full_land_value','REALLANDVA') else None
    I=df[pick(cols,'improvement_value','REALIMPROV')].astype(float) if pick(cols,'improvement_value','REALIMPROV') else None
    tc=pick(cols,'full_market_value','TLLDIMPROV'); T=df[tc].astype(float) if tc else (L+I if L is not None and I is not None else None)
    r={'rows':len(df)}
    if L is not None and T is None: T=L.copy(); r['no_total']=True
    if L is None: r['no_land']=True; return n,r
    if 'land_area_acres' in df: A=df.land_area_acres.astype(float)*43560
    elif 'land_area_sqft' in df: A=df.land_area_sqft.astype(float)
    elif 'area_sqft' in df: A=df.area_sqft.astype(float)
    elif 'land_value_per_sqft' in df: A=L/df.land_value_per_sqft.astype(float)
    elif 'REALLANDVA_per_sqft' in df: A=L/df.REALLANDVA_per_sqft.astype(float)
    else: A=pd.Series(np.nan,index=df.index)
    cat=df.get('property_land_use_category'); cat=cat.astype(str).str.lower() if cat is not None else pd.Series('',index=df.index)
    ex=df['exemption_flag'].astype(str).str.lower().isin(['true','1','exempt','yes']) if 'exemption_flag' in df else pd.Series(False,index=df.index)
    r.update(land_nan=float(L.isna().mean()), land_le1=float((L<=1).mean()), impr_nan=float(I.isna().mean()) if I is not None else None,
             exempt_share=float(ex.mean()))
    v=L.notna()&(L>1)&T.notna()&(T>0)
    if I is not None:
        add=(L+I-T).abs()/T.clip(lower=1); r['additivity_fail']=float((add[v]>0.01).mean())
    share=(L/T)[v]; r['land_gt_total']=float((share>1.001).mean())
    r['land_share_p10_50_90']=[round(float(x),3) for x in share.quantile([.1,.5,.9])]
    # allocation signature: share of parcels whose land share equals the modal share (rounded 0.001)
    rs=share.round(3); vc=rs.value_counts(normalize=True)
    r['land_share_mode']=[float(vc.index[0]),round(float(vc.iloc[0]),3)] if len(vc) else None
    r['land_share_top5_mass']=round(float(vc.iloc[:5].sum()),3) if len(vc) else None
    res=cat.str.contains('resid')
    rv=v&res&(I>0) if I is not None else v&res
    r['res_n']=int(rv.sum())
    r['res_median_total']=float(T[rv].median()) if rv.any() else None
    r['res_median_land']=float(L[rv].median()) if rv.any() else None
    lps=(L/A)[rv&(A>0)]
    r['res_median_land_psf']=float(lps.median()) if len(lps) else None
    # rounding signature
    lv=L[v]; r['land_mult_100']=float((lv%100==0).mean()); r['land_mult_1000']=float((lv%1000==0).mean())
    r['distinct_land_psf_per_1k_res']=round(1000*lps.round(2).nunique()/max(len(lps),1),1)
    for c in ['county','tax_year','valuation_year','value_basis','land_value_basis']:
        if c in df: r[c]=df[c].astype(str).value_counts().head(8).to_dict()
    return n,r
names=[n for n in S if not n.endswith('boundary.parquet')]
def safe(n):
    try: return one(n)
    except Exception as e: return n,{'error':repr(e)}
with ThreadPoolExecutor(8) as ex: res=dict(ex.map(safe,names))
json.dump(res,open('audit/data_stats.json','w'),indent=1,default=str)
print(sum('error' in v for v in res.values()),'errors')
