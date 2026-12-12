"""Rochester (SWIS 261400) sales from NYS ORPTS Sales Web (RP-5217 transfer reports).

Source: https://pad.tax.ny.gov (Municipal Data Portal, Sales Web). Buyer and seller names are dropped
in memory, before anything is written. pad.tax.ny.gov serves an incomplete TLS chain, so pass a CA bundle
that adds the GlobalSign Atlas R3 OV TLS CA 2026 Q2 intermediate (from secure.globalsign.com).

usage: python fetch_salesweb.py <ca_bundle.pem> <out.parquet> [from_year] [to_year]
"""
import sys, time
import pandas as pd
import ssl
import requests
from requests.adapters import HTTPAdapter

URL = "https://pad.tax.ny.gov/api/nimu-pad-sales-web/SALESWEBUC/fetchSalesWebData"
DROP = {"buyerFirstName", "buyerLastName", "sellerFirstName", "sellerLastName"}
SWIS = "261400"


class CtxAdapter(HTTPAdapter):
    """Verify against the given bundle, accepting a trusted intermediate as anchor (as curl does)."""
    def __init__(self, cafile):
        self.ctx = ssl.create_default_context(cafile=cafile)
        self.ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        super().__init__()

    def init_poolmanager(self, *a, **k):
        k["ssl_context"] = self.ctx
        return super().init_poolmanager(*a, **k)

    def proxy_manager_for(self, *a, **k):
        k["ssl_context"] = self.ctx
        return super().proxy_manager_for(*a, **k)


def session(cafile):
    s = requests.Session(); s.mount("https://", CtxAdapter(cafile))
    return s


def fetch(sess, frm, to, offset=0, limit=20000, extra=()):
    body = {"data": {"counties": [], "munis": [SWIS], "schools": [], "sortBy": [], "offset": offset,
                     "limit": limit,
                     "criterias": [{"fieldName": "saleDateRange", "saleFromDt": frm, "saleToDt": to}, *extra]}}
    for i in range(4):
        try:
            r = sess.post(URL, json=body, timeout=300)
            r.raise_for_status()
            o = r.json()["app"]["data"]["oServiceResponse"]
            rows = [{k: v for k, v in x.items() if k not in DROP} for x in o.get("salesWebList") or []]
            return o.get("fullLength"), rows
        except Exception as e:
            print("retry", frm, e); time.sleep(5 * (i + 1))
    raise RuntimeError(frm)


if __name__ == "__main__":
    ca, out = sys.argv[1:3]
    y0, y1 = (int(sys.argv[3]), int(sys.argv[4])) if len(sys.argv) > 4 else (2016, 2026)
    s = session(ca)
    FLAGS = {"arms_length": {"fieldName": "armsLength", "value": "Y"},
             "cod_usable": {"fieldName": "codUsable", "value": "Y"},
             "rar_usable": {"fieldName": "rarUsable", "value": "Y"}}
    allrows, tagged = [], {f: set() for f in FLAGS}
    for y in range(y0, y1 + 1):
        for h, (a, b) in enumerate([("01-01", "06-30"), ("07-01", "12-31")]):
            n, rows = fetch(s, f"{y}-{a}", f"{y}-{b}")
            bad = [r for r in rows if r.get("swisCd", "").strip()[:6] != SWIS]
            counts = {}
            for f, c in FLAGS.items():
                _, fr = fetch(s, f"{y}-{a}", f"{y}-{b}", extra=(c,))
                tagged[f] |= {r["saleTranNmbr"] for r in fr}
                counts[f] = len(fr)
            print(y, h, "fullLength", n, "rows", len(rows), "outside SWIS", len(bad), counts, flush=True)
            if (n and n > 20000) or bad or len(rows) != n:
                raise SystemExit("filter not applied, truncated or over 20k; stop")
            allrows += rows
    d = pd.DataFrame(allrows).drop_duplicates()
    for f in FLAGS:
        d[f] = d.saleTranNmbr.isin(tagged[f])
    assert not DROP & set(d.columns)
    d.to_parquet(out, index=False)
    print("saved", len(d), out)
