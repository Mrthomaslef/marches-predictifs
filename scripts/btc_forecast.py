#!/usr/bin/env python3
"""Prix du Bitcoin estimé mois par mois à partir des marchés prédictifs.

Sources (API publiques, sans clé) :
  - Kalshi   KXBTCY      : distribution du prix au 31/12 (fourchettes de 5 000 $)
  - Kalshi   KXBTCPRICE  : « BTC passe sous 40k / 25k avant telle date » (échéances mensuelles)
  - Polymarket           : « BTC atteint X en décembre » (échelle haut/bas)
  - Polymarket           : « BTC atteint 100k / 150k avant telle date » (trimestriel jusqu'à fin 2027)

Méthode : on calibre un modèle de prix log-normal à volatilité mixte
(deux régimes calme/agité → queues épaisses) sur l'ensemble de ces probabilités
(formule exacte de franchissement de barrière d'un mouvement brownien avec dérive),
puis on en déduit la distribution du prix à chaque fin de mois.
Stdlib uniquement. Écrit data/btc.json + data/btc_embedded.js.
"""
from __future__ import annotations

import gzip
import json
import math
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
NOW = datetime.now(timezone.utc)
KALSHI = "https://api.elections.kalshi.com/trade-api/v2/events/{}?with_nested_markets=true"
GAMMA = "https://gamma-api.polymarket.com/events?slug={}"
MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def gj(url: str):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", "User-Agent": "marches-predictifs/1.0"})
    with urllib.request.urlopen(req, timeout=40) as r:
        raw = r.read()
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw)


def iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def years(d: datetime) -> float:
    return (d - NOW).total_seconds() / (365.25 * 86400)


def kmarkets(ticker: str):
    e = gj(KALSHI.format(ticker))
    return e.get("markets") or e.get("event", {}).get("markets") or []


def kmid(m) -> float:
    return (float(m.get("yes_bid_dollars") or 0) + float(m.get("yes_ask_dollars") or 0)) / 2


def pmid(m) -> float:
    try:
        return (float(m["bestBid"]) + float(m["bestAsk"])) / 2
    except (KeyError, TypeError, ValueError):
        return float(json.loads(m.get("outcomePrices") or "[0]")[0])


Phi = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))  # noqa: E731


# ------------------------------------------------------------------ données
def spot() -> float:
    return float(gj("https://api.coinbase.com/v2/prices/BTC-USD/spot")["data"]["amount"])


def eoy_event_ticker() -> str:
    """Événement KXBTCY ouvert le plus proche (fin d'année en cours)."""
    d = gj("https://api.elections.kalshi.com/trade-api/v2/events?series_ticker=KXBTCY&status=open&limit=20")
    evs = sorted(d.get("events", []), key=lambda e: e["event_ticker"])
    return evs[0]["event_ticker"] if evs else ""


def collect():
    touches, sources = [], []  # (sens, barrière, horizon années, proba)
    for t in ("KXBTCPRICE-40000", "KXBTCPRICE-25000"):
        try:
            for m in kmarkets(t):
                if m.get("status") == "active" and m.get("cap_strike"):
                    touches.append(("dn", float(m["cap_strike"]), years(iso(m["close_time"])), kmid(m)))
            sources.append({"name": f"Kalshi — BTC sous {t.split('-')[1][:-3]}k avant…", "url": "https://kalshi.com/markets/kxbtcprice"})
        except Exception as exc:  # noqa: BLE001
            print("  ! Kalshi", t, exc, file=sys.stderr)
    for slug, barrier, label in (("when-will-bitcoin-hit-100k", 1e5, "100k"), ("when-will-bitcoin-hit-150k", 1.5e5, "150k")):
        try:
            for e in gj(GAMMA.format(slug)):
                for m in e["markets"]:
                    if not m.get("closed"):
                        touches.append(("up", barrier, years(iso(m["endDate"])), pmid(m)))
            sources.append({"name": f"Polymarket — BTC atteint {label} avant…", "url": f"https://polymarket.com/event/{slug}"})
        except Exception as exc:  # noqa: BLE001
            print("  ! Polymarket", slug, exc, file=sys.stderr)
    # échelle du mois en cours (« What price will Bitcoin hit in <mois> ? »)
    month_slug = f"what-price-will-bitcoin-hit-in-{['january','february','march','april','may','june','july','august','september','october','november','december'][NOW.month-1]}-{NOW.year}"
    try:
        for e in gj(GAMMA.format(month_slug)):
            for m in e["markets"]:
                g = m.get("groupItemTitle") or ""
                if m.get("closed") or not g[:1] in "↑↓":
                    continue
                b = float(g[1:].replace(",", "").strip())
                touches.append(("up" if g.startswith("↑") else "dn", b, years(iso(m["endDate"])), pmid(m)))
            sources.append({"name": "Polymarket — BTC atteint X ce mois-ci", "url": f"https://polymarket.com/event/{month_slug}"})
    except Exception as exc:  # noqa: BLE001
        print("  ! Polymarket mois", exc, file=sys.stderr)
    # distribution de fin d'année
    eoy = {"T": None, "buckets": []}
    tk = eoy_event_ticker()
    if tk:
        ms = sorted(kmarkets(tk), key=lambda m: float(m.get("floor_strike") or 0))
        tot = sum(kmid(m) for m in ms) or 1
        for m in ms:
            eoy["buckets"].append({"lo": float(m["floor_strike"]) if m.get("floor_strike") else 0.0,
                                   "hi": float(m["cap_strike"]) if m.get("cap_strike") else None,
                                   "p": kmid(m) / tot})
        if ms:
            eoy["T"] = years(iso(ms[0]["close_time"]))
            eoy["date"] = ms[0]["close_time"]
        sources.append({"name": "Kalshi — prix du BTC au 31 décembre (fourchettes)", "url": "https://kalshi.com/markets/kxbtcy"})
    touches = [x for x in touches if x[2] > 3 / 365 and 0.004 < x[3] < 0.996]
    return touches, eoy, sources


# ------------------------------------------------------------------ modèle
def touch_up(b, t, mu, s):
    st = s * math.sqrt(t)
    return Phi((-b + mu * t) / st) + math.exp(min(50.0, 2 * mu * b / s ** 2)) * Phi((-b - mu * t) / st)


def make_model(S0, touches, eoy):
    cdf_pts = []
    acc = 0.0
    for bk in eoy["buckets"]:
        acc += bk["p"]
        if bk["hi"] and 0.01 < acc < 0.99:
            cdf_pts.append((bk["hi"], acc))
    T_eoy = eoy["T"]

    def mix(fn, th):
        mu, s1, s2, w = th
        return (1 - w) * fn(mu, s1) + w * fn(mu, s2)

    def tp(k, B, t, mu, s):
        b = math.log(B / S0)
        return touch_up(b, t, mu, s) if k == "up" else touch_up(-b, t, -mu, s)

    def loss(th):
        mu, s1, s2, w = th
        if not (0.03 < s1 < s2 < 4 and 0 < w < 1 and -3 < mu < 3):
            return 1e9
        L = sum((mix(lambda m, s: tp(k, B, t, m, s), th) - p) ** 2 for k, B, t, p in touches)
        if T_eoy:
            L += sum((mix(lambda m, s: Phi((math.log(B / S0) - m * T_eoy) / (s * math.sqrt(T_eoy))), th) - c) ** 2 for B, c in cdf_pts)
        return L

    best = None
    for x0 in ([0, 0.4, 1.2, 0.3], [0.2, 0.5, 1.5, 0.2], [-0.2, 0.3, 1.0, 0.5], [0, 0.2, 0.8, 0.8]):
        r = nelder_mead(loss, x0, [0.2, 0.1, 0.3, 0.1])
        if best is None or r[1] < best[1]:
            best = r
    th, L = best
    n = len(touches) + len(cdf_pts)
    rmse = math.sqrt(L / max(n, 1))
    return th, rmse, (lambda k, B, t: mix(lambda m, s: tp(k, B, t, m, s), th))


def nelder_mead(f, x0, steps, it=800):
    n = len(x0)
    pts = [list(x0)] + [[x0[j] + (steps[j] if i == j else 0) for j in range(n)] for i in range(n)]
    vals = [f(p) for p in pts]
    for _ in range(it):
        order = sorted(range(n + 1), key=lambda i: vals[i])
        pts, vals = [pts[i] for i in order], [vals[i] for i in order]
        c = [sum(p[j] for p in pts[:-1]) / n for j in range(n)]
        r = [c[j] + (c[j] - pts[-1][j]) for j in range(n)]
        fr = f(r)
        if fr < vals[0]:
            e = [c[j] + 2 * (c[j] - pts[-1][j]) for j in range(n)]
            fe = f(e)
            pts[-1], vals[-1] = (e, fe) if fe < fr else (r, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = r, fr
        else:
            k = [c[j] + 0.5 * (pts[-1][j] - c[j]) for j in range(n)]
            fk = f(k)
            if fk < vals[-1]:
                pts[-1], vals[-1] = k, fk
            else:
                pts = [pts[0]] + [[pts[0][j] + 0.5 * (p[j] - pts[0][j]) for j in range(n)] for p in pts[1:]]
                vals = [vals[0]] + [f(p) for p in pts[1:]]
    i = min(range(n + 1), key=lambda i: vals[i])
    return pts[i], vals[i]


def month_ends(n: int):
    y, m = NOW.year, NOW.month
    out = []
    for _ in range(n):
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        out.append((y, m, datetime(ny, nm, 1, tzinfo=timezone.utc)))  # minuit du 1er = clôture du mois
        y, m = ny, nm
    return out


def quantile(cdf, q, lo=1000.0, hi=2_000_000.0):
    for _ in range(80):
        mid = math.sqrt(lo * hi)
        if cdf(mid) < q:
            lo = mid
        else:
            hi = mid
    return math.sqrt(lo * hi)


def main() -> int:
    DATA.mkdir(exist_ok=True)
    S0 = spot()
    touches, eoy, sources = collect()
    print(f"→ BTC spot {S0:,.0f} $ · {len(touches)} probabilités de franchissement · {len(eoy['buckets'])} fourchettes fin d'année")
    if len(touches) < 8:
        print("Pas assez de marchés : on garde la prévision précédente.", file=sys.stderr)
        return 1
    th, rmse, model_touch = make_model(S0, touches, eoy)
    mu, s1, s2, w = th
    print(f"  modèle μ={mu:+.3f}/an σ calme={s1:.2f} σ agité={s2:.2f} (poids {w:.2f}) · écart moyen aux marchés {rmse*100:.1f} pts")

    last_data = max(t for _, _, t, _ in touches)
    last_dn = max((t for k, _, t, _ in touches if k == "dn"), default=0)
    months = []
    for y, m, end in month_ends(13):
        T = years(end)
        if T > last_data + 0.02:
            break
        def cdf(x, T=T):
            z = math.log(x / S0)
            return (1 - w) * Phi((z - mu * T) / (s1 * math.sqrt(T))) + w * Phi((z - mu * T) / (s2 * math.sqrt(T)))
        q = {k: quantile(cdf, v) for k, v in (("p10", .10), ("p25", .25), ("p50", .50), ("p75", .75), ("p90", .90))}
        # tranche de 5 000 $ la plus probable
        best_b, best_p = 0, -1
        for lo in range(0, 400_000, 5000):
            p = cdf(lo + 5000) - (cdf(lo) if lo else 0)
            if p > best_p:
                best_b, best_p = lo, p
        source = "modele"
        # mois de la distribution de fin d'année : on affiche directement le marché
        if eoy["T"] and abs(T - eoy["T"]) < 3 / 365 and eoy["buckets"]:
            bk = max(eoy["buckets"], key=lambda b: b["p"])
            best_b, best_p = bk["lo"], bk["p"]
            acc, mkt_med = 0.0, None
            for b in eoy["buckets"]:
                if acc + b["p"] >= 0.5 and mkt_med is None and b["hi"]:
                    mkt_med = b["lo"] + (0.5 - acc) / b["p"] * (b["hi"] - b["lo"])
                acc += b["p"]
            if mkt_med:
                q["p50"] = mkt_med
            source = "marche"
        reliab = "élevée" if T <= 0.26 else "moyenne" if T <= last_dn + 0.02 else "faible"
        months.append({
            "label": f"fin {MOIS[m-1]} {y}", "date": end.isoformat(), "T": round(T, 3),
            **{k: round(v, -2) for k, v in q.items()},
            "mode_lo": best_b, "mode_hi": best_b + 5000, "mode_p": round(best_p, 4),
            "p_above_100k": round(1 - cdf(100_000), 4), "p_below_40k": round(cdf(40_000), 4),
            "source": source, "fiabilite": reliab,
        })

    payload = {
        "generated": NOW.isoformat(timespec="seconds"), "spot": round(S0, 2),
        "model": {"mu": round(mu, 4), "sigma_calme": round(s1, 4), "sigma_agite": round(s2, 4), "poids_agite": round(w, 4),
                  "rmse_pts": round(rmse * 100, 2), "n_obs": len(touches) + sum(1 for _ in eoy["buckets"])},
        "fit": [{"sens": k, "seuil": B, "date": (NOW.timestamp() + t * 365.25 * 86400), "marche": round(p, 4),
                 "modele": round(model_touch(k, B, t), 4)} for k, B, t, p in sorted(touches, key=lambda x: (x[0], x[1], x[2]))],
        "eoy": eoy, "months": months, "sources": sources,
    }
    txt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    (DATA / "btc.json").write_text(txt, encoding="utf-8")
    (DATA / "btc_embedded.js").write_text(f"window.BTC_FORECAST={txt};\n", encoding="utf-8")
    for mo in months:
        print(f"  {mo['label']:>16} médiane {mo['p50']:>9,.0f} $ · tranche + probable {mo['mode_lo']:,.0f}–{mo['mode_hi']:,.0f} $ ({mo['mode_p']*100:.0f} %) · 80 % entre {mo['p10']:,.0f} et {mo['p90']:,.0f} · fiabilité {mo['fiabilite']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
