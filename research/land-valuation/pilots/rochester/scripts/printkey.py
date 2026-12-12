"""Canonical NY print key, so Sales Web's padded keys (046.840-0001-019.018/0000) match roll keys (046.84-1-19.018)."""


def _num(t):
    t = t.strip()
    return str(int(t)) if t.isdigit() else t


def canon(k):
    if not isinstance(k, str):
        return None
    k = k.strip().split("/")[0]
    p = k.split("-")
    if len(p) != 3:
        return k
    sec, blk, lot = p
    s = sec.split(".")
    sec = _num(s[0]) + ("." + s[1].rstrip("0") if len(s) > 1 and s[1].rstrip("0") else "")
    lp = [_num(x) for x in lot.split(".")]
    while len(lp) > 1 and lp[-1] == "0":
        lp.pop()
    return f"{sec}-{_num(blk)}-{'.'.join(lp)}"
