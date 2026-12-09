#!/usr/bin/env python3
"""Agrège les probabilités des marchés prédictifs (Polymarket, Kalshi, Manifold).

Produit data/markets.json et data/embedded_data.js (window.MARKETS_DATA)
pour un fonctionnement 100 % hors-ligne / file://.
Aucune clé API requise : uniquement des endpoints publics en lecture.
"""
from __future__ import annotations

import gzip
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
UA = "marches-predictifs-aggregator/1.0 (+https://github.com/mrthomaslef)"
NOW = datetime.now(timezone.utc)


def get_json(url: str, retries: int = 3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=40) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! {url[:90]} ({exc}) essai {attempt + 1}", file=sys.stderr)
            time.sleep(2 * (attempt + 1))
    return None


def fnum(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def parse_date(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


# ---------------------------------------------------------------- catégories
CATS = [
    ("france", "🇫🇷 France", r"\bfran(ce|ç|ais|ch)|macron|le pen|bardella|mélenchon|melenchon|paris\b|édouard philippe|attal"),
    ("geopolitique", "🌍 Géopolitique", r"geopolit|\bwars?\b|ceasefire|invade|invasion|military|nato|iran|israel|gaza|hamas|ukrain|russia|putin|zelensk|china|taiwan|venezuela|cuba|greenland|hormuz|nuclear|strike|middle east|houthi|lebanon|xi jinping|north korea|foreign policy|world affairs"),
    ("elections", "🗳️ Élections & Politique", r"election|president|prime minister|nominee|politic|congress|senate|house|speaker|parliament|trump|vote|governor|supreme court|scotus|cabinet|pope|chancellor|mayor"),
    ("economie", "📈 Économie & Marchés", r"econom|fed\b|fed |fomc|rate|inflation|cpi|gdp|recession|unemployment|tariff|oil|gold|stock|s&p|nasdaq|ipo|financ|compan|business|largest company|treasury|commodit|jobs"),
    ("tech", "🤖 Tech & IA", r"\bai\b|artificial|openai|anthropic|claude|gpt|gemini|grok|agi|nvidia|tech|apple|google|microsoft|tesla|spacex|musk|compute|llm"),
    ("science", "🔬 Science, Santé & Climat", r"science|space|mars|moon|nasa|climate|weather|temperature|hottest|pandemic|virus|measles|health|vaccine|hantavirus|bird flu|alien|p vs np|energy"),
    ("crypto", "₿ Crypto", r"crypto|bitcoin|btc|ethereum|eth\b|solana|token|fdv|satoshi|stablecoin|memecoin|airdrop"),
    ("sport", "⚽ Sport", r"\b(sports?|soccer|football|nfl|nba|mlb|nhl|ufc|tennis|f1|formula 1|champions league|ucl|epl|premier league|la ?liga|ligue 1|world cup|olympics?|super bowl|esports|cs2|golf|cycling|tour de france|six nations|rugby|mls)\b"),
    ("culture", "🎬 Culture & Société", r"culture|movie|film|tv|netflix|music|album|grammy|oscar|award|time person|celebrit|box office|religion|jesus"),
]
CAT_LABELS = {k: lbl for k, lbl, _ in CATS} | {"autre": "📌 Autres"}
CAT_RE = [(k, re.compile(p, re.I)) for k, _, p in CATS]


def categorize(text: str) -> str:
    # ordre de priorité : France > Sport/Crypto (tags très spécifiques) > reste
    t = text.lower()
    order = ["france", "sport", "crypto", "geopolitique", "elections", "tech", "economie", "science", "culture"]
    hits = {k for k, rx in CAT_RE if rx.search(t)}
    for k in order:
        if k in hits:
            return k
    return "autre"


def is_noise(title: str, end: datetime | None, cat: str) -> bool:
    """Exclut les micro-marchés (match du jour, 'Up or Down' 15 min…)."""
    t = title.lower()
    if re.search(r"up or down|\bvs\.? |o/u |over/under|spread|handicap|total (goals|points)|\d{1,2}:\d{2}\s?(am|pm)|tweets? .* (from|between)|# of tweets", t):
        return True
    if end and (end - NOW).total_seconds() < 36 * 3600 and cat in ("sport", "crypto", "economie"):
        return True
    return False


# ---------------------------------------------------------------- Polymarket
def fetch_polymarket(n_pages: int = 4) -> list[dict]:
    out, seen = [], set()
    for order in ("volume", "volume24hr"):
        for page in range(n_pages if order == "volume" else 2):
            url = (f"https://gamma-api.polymarket.com/events?active=true&closed=false&archived=false"
                   f"&order={order}&ascending=false&limit=100&offset={page * 100}")
            data = get_json(url) or []
            for e in data:
                if e["id"] in seen:
                    continue
                seen.add(e["id"])
                ev = norm_polymarket(e)
                if ev:
                    out.append(ev)
            time.sleep(0.3)
    return out


def norm_polymarket(e: dict):
    tags = [t.get("label", "") for t in e.get("tags") or []]
    end = parse_date(e.get("endDate"))
    cat = categorize(" ".join(tags) + " " + e.get("title", ""))
    if is_noise(e.get("title", ""), end, cat):
        return None
    outcomes = []
    markets = [m for m in e.get("markets") or [] if m.get("active") and not m.get("closed")]
    if not markets:
        return None
    binary_single = len(markets) == 1
    for m in markets:
        try:
            names = json.loads(m.get("outcomes") or "[]")
            prices = [fnum(p) for p in json.loads(m.get("outcomePrices") or "[]")]
        except (TypeError, ValueError):
            continue
        if not prices:
            continue
        if binary_single and names and [n.lower() for n in names] != ["yes", "no"]:
            # marché à 2 issues nommées (ex. match) → on garde les deux
            for n, p in zip(names, prices):
                outcomes.append({"name": n, "p": p, "d24": None})
            continue
        p_yes = prices[0]
        if fnum(m.get("bestBid")) and fnum(m.get("bestAsk")) and fnum(m.get("bestAsk")) - fnum(m.get("bestBid")) <= 0.1:
            p_yes = (fnum(m["bestBid"]) + fnum(m["bestAsk"])) / 2
        name = m.get("groupItemTitle") or ("Oui" if binary_single else m.get("question", ""))
        outcomes.append({"name": name, "p": round(p_yes, 4), "d24": m.get("oneDayPriceChange"),
                         "_k": fnum(m.get("groupItemThreshold"), 0)})
    if not outcomes:
        return None
    title = e.get("title", "")
    ladder = bool(re.search(r"by\s*(\.\.\.|…|_+)|hit .* in|price will|how many", title, re.I)) and len(outcomes) > 1
    if ladder:
        outcomes.sort(key=lambda o: o.get("_k", 0))
    else:
        outcomes.sort(key=lambda o: o["p"], reverse=True)
    for o in outcomes:
        o.pop("_k", None)
    return {
        "id": f"pm-{e['id']}",
        "ladder": ladder,
        "source": "Polymarket",
        "title": e.get("title", "").strip(),
        "url": f"https://polymarket.com/event/{e.get('slug')}",
        "image": e.get("icon") or e.get("image"),
        "cat": cat,
        "tags": tags[:6],
        "binary": len(outcomes) == 1,
        "outcomes": outcomes[:12],
        "volume": round(fnum(e.get("volume"))),
        "volume24h": round(fnum(e.get("volume24hr"))),
        "liquidity": round(fnum(e.get("liquidity"))),
        "end": e.get("endDate"),
        "realMoney": True,
    }


# ---------------------------------------------------------------- Kalshi
KALSHI_CAT = {
    "Elections": "elections", "Politics": "elections", "Economics": "economie", "Financials": "economie",
    "Companies": "economie", "Science and Technology": "tech", "Climate and Weather": "science",
    "Health": "science", "Sports": "sport", "Entertainment": "culture", "World": "geopolitique",
    "Crypto": "crypto", "Transportation": "autre", "Social": "culture",
}


def fetch_kalshi(max_pages: int = 8) -> list[dict]:
    out, cursor = [], ""
    for _ in range(max_pages):
        url = ("https://api.elections.kalshi.com/trade-api/v2/events?limit=200&status=open"
               f"&with_nested_markets=true{'&cursor=' + cursor if cursor else ''}")
        data = get_json(url)
        if not data:
            break
        for e in data.get("events", []):
            ev = norm_kalshi(e)
            if ev:
                out.append(ev)
        cursor = data.get("cursor") or ""
        if not cursor:
            break
        time.sleep(0.4)
    out.sort(key=lambda x: x["volume"], reverse=True)
    return out[:250]


def norm_kalshi(e: dict):
    markets = [m for m in e.get("markets") or [] if m.get("status") in ("active", "open")]
    if not markets:
        return None
    title = e.get("title", "").strip()
    text = f"{e.get('category', '')} {title}"
    cat = categorize(title)
    if cat == "autre":
        cat = KALSHI_CAT.get(e.get("category"), "autre")
    if KALSHI_CAT.get(e.get("category")) == "sport":
        cat = "sport"
    ends = [parse_date(m.get("close_time")) for m in markets]
    end = min((d for d in ends if d), default=None)
    if is_noise(title, end, cat):
        return None
    vol = sum(fnum(m.get("volume_fp")) for m in markets)
    if vol < 5000:
        return None
    outcomes = []
    for m in markets:
        bid, ask, last = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars")), fnum(m.get("last_price_dollars"))
        p = (bid + ask) / 2 if bid and ask and ask - bid <= 0.1 else last
        prev = fnum(m.get("previous_price_dollars"), None)
        name = m.get("yes_sub_title") or m.get("subtitle") or m.get("title", "")
        outcomes.append({"name": name, "p": round(p, 4), "d24": round(last - prev, 4) if prev is not None and last else None})
    outcomes.sort(key=lambda o: o["p"], reverse=True)
    binary = len(markets) == 1
    if binary:
        outcomes[0]["name"] = "Oui"
    return {
        "id": f"ks-{e.get('event_ticker')}",
        "source": "Kalshi",
        "title": title,
        "url": f"https://kalshi.com/markets/{(e.get('series_ticker') or '').lower()}",
        "image": None,
        "cat": cat,
        "tags": [e.get("category", "")],
        "binary": binary,
        "outcomes": outcomes[:12],
        "volume": round(vol),
        "volume24h": round(sum(fnum(m.get("volume_24h_fp")) for m in markets)),
        "liquidity": round(sum(fnum(m.get("open_interest_fp")) for m in markets)),
        "end": end.isoformat() if end else None,
        "realMoney": True,
        "_text": text,
    }


# ---------------------------------------------------------------- Manifold
def fetch_manifold() -> list[dict]:
    out, seen = [], set()
    for sort in ("liquidity", "24-hour-vol"):
        data = get_json(f"https://api.manifold.markets/v0/search-markets?sort={sort}&filter=open&contractType=BINARY&limit=100") or []
        for m in data:
            if m["id"] in seen or m.get("probability") is None:
                continue
            if (m.get("uniqueBettorCount") or 0) < 60:
                continue
            seen.add(m["id"])
            ct = m.get("closeTime")
            end = datetime.fromtimestamp(ct / 1000, timezone.utc) if ct and ct < 253402300799000 else None
            if end and end < NOW:
                continue
            cat = categorize(m.get("question", ""))
            if cat == "autre":
                continue
            if is_noise(m.get("question", ""), end, cat):
                continue
            out.append({
                "id": f"mf-{m['id']}",
                "source": "Manifold",
                "title": m.get("question", "").strip(),
                "url": m.get("url"),
                "image": None,
                "cat": cat,
                "tags": [],
                "binary": True,
                "outcomes": [{"name": "Oui", "p": round(m["probability"], 4), "d24": None}],
                "volume": round(fnum(m.get("volume"))),
                "volume24h": round(fnum(m.get("volume24Hours"))),
                "liquidity": round(fnum(m.get("totalLiquidity"))),
                "end": end.isoformat() if end else None,
                "realMoney": False,
            })
    return out


# ---------------------------------------------------------------- consensus
STOP = set("will the a an of in by to be before end and or for on at is who what which when how next after win than more less 2026 2027 2028".split())


def keywords(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ÿ0-9]+", title.lower()) if len(w) > 2 and w not in STOP}


def link_similar(events: list[dict]) -> None:
    """Rapproche les questions binaires très proches entre plateformes (Jaccard ≥ 0.6)."""
    binaries = [e for e in events if e["binary"]]
    kw = {e["id"]: keywords(e["title"]) for e in binaries}
    for i, a in enumerate(binaries):
        for b in binaries[i + 1:]:
            if a["source"] == b["source"]:
                continue
            ka, kb = kw[a["id"]], kw[b["id"]]
            if len(ka) < 3 or len(kb) < 3:
                continue
            j = len(ka & kb) / len(ka | kb)
            if j >= 0.6:
                a.setdefault("similar", []).append({"source": b["source"], "p": b["outcomes"][0]["p"], "url": b["url"], "title": b["title"]})
                b.setdefault("similar", []).append({"source": a["source"], "p": a["outcomes"][0]["p"], "url": a["url"], "title": a["title"]})


def main() -> int:
    DATA.mkdir(exist_ok=True)
    print("→ Polymarket…"); pm = fetch_polymarket()
    print(f"  {len(pm)} événements")
    print("→ Kalshi…"); ks = fetch_kalshi()
    print(f"  {len(ks)} événements")
    print("→ Manifold…"); mf = fetch_manifold()
    print(f"  {len(mf)} marchés")
    events = pm + ks + mf
    if len(events) < 50:
        print("Trop peu de données récupérées : on conserve le fichier précédent.", file=sys.stderr)
        return 1
    for e in events:
        e.pop("_text", None)
    link_similar(events)
    events.sort(key=lambda e: e["volume"], reverse=True)
    payload = {
        "generated": NOW.isoformat(timespec="seconds"),
        "sources": {"Polymarket": len(pm), "Kalshi": len(ks), "Manifold": len(mf)},
        "categories": CAT_LABELS,
        "events": events,
    }
    txt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    (DATA / "markets.json").write_text(txt, encoding="utf-8")
    (DATA / "embedded_data.js").write_text(f"window.MARKETS_DATA={txt};\n", encoding="utf-8")
    print(f"✓ {len(events)} événements écrits ({len(txt) // 1024} Ko)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
