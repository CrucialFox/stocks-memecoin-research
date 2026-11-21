"""Pure functions for memecoin risk, social-signal and scoring analysis (no network access here)."""
from __future__ import annotations

import csv
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from ..stocks.scoring import lin


# ---------------------------------------------------------------------------------------------
# Market / liquidity
def pick_main_pair(pairs: list[dict]) -> dict | None:
    sol = [p for p in pairs if p.get("chainId") == "solana"]
    return max(sol, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0, default=None)


def cpmm_sell_impact(sell_usd: float, liquidity_usd: float | None) -> float | None:
    """Price impact of selling `sell_usd` into a constant-product pool whose total liquidity is
    `liquidity_usd` (two equal sides). impact = S / (L/2 + S). Estimate only: concentrated-liquidity
    pools (CLMM/DLMM) can be much shallower or deeper around the current price."""
    if not liquidity_usd or liquidity_usd <= 0:
        return None
    half = liquidity_usd / 2
    return sell_usd / (half + sell_usd)


def market_summary(pairs: list[dict]) -> dict:
    main = pick_main_pair(pairs)
    if not main:
        return {"status": "missing"}
    liq_total = sum(((p.get("liquidity") or {}).get("usd") or 0) for p in pairs if p.get("chainId") == "solana")
    liq = (main.get("liquidity") or {}).get("usd")
    vol, tx = main.get("volume") or {}, main.get("txns") or {}
    t24 = tx.get("h24") or {}
    n24 = (t24.get("buys") or 0) + (t24.get("sells") or 0)
    created = main.get("pairCreatedAt")
    age_h = (datetime.now(timezone.utc).timestamp() * 1000 - created) / 3.6e6 if created else None
    mcap = main.get("marketCap") or main.get("fdv")
    info = main.get("info") or {}
    return {
        "status": "ok",
        "pair_address": main.get("pairAddress"), "dex": main.get("dexId"), "url": main.get("url"),
        "labels": main.get("labels") or [],
        "base": main.get("baseToken"), "quote": main.get("quoteToken"),
        "price_usd": float(main["priceUsd"]) if main.get("priceUsd") else None,
        "liquidity_usd": liq, "liquidity_usd_all_pairs": liq_total, "pair_count": len(pairs),
        "market_cap": main.get("marketCap"), "fdv": main.get("fdv"),
        "liq_to_mcap": (liq_total / mcap) if liq_total and mcap else None,
        "volume": vol, "txns": tx, "price_change": main.get("priceChange") or {},
        "txns_24h": n24, "avg_trade_usd_24h": (vol.get("h24") or 0) / n24 if n24 else None,
        "vol_to_liq_24h": (vol.get("h24") or 0) / liq if liq else None,
        "buy_sell_ratio_24h": (t24.get("buys") or 0) / max(1, t24.get("sells") or 0) if t24 else None,
        "pair_created_at": datetime.fromtimestamp(created / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if created else None,
        "age_hours": age_h,
        "sell_impact_1k": cpmm_sell_impact(1_000, liq), "sell_impact_10k": cpmm_sell_impact(10_000, liq),
        "socials": info.get("socials") or [], "websites": info.get("websites") or [],
        "boosts_active": (main.get("boosts") or {}).get("active"),
    }


# ---------------------------------------------------------------------------------------------
# Contract / holders
def contract_summary(rug: dict | None, mint_info: dict | None) -> dict:
    out: dict = {"flags": []}
    src_mint = (mint_info or {}).get("mint_authority") if mint_info else (rug or {}).get("mintAuthority")
    src_freeze = (mint_info or {}).get("freeze_authority") if mint_info else (rug or {}).get("freezeAuthority")
    out["mint_authority"] = src_mint
    out["freeze_authority"] = src_freeze
    out["authority_source"] = "on-chain mint account (Solana RPC)" if mint_info else ("RugCheck report" if rug else None)
    if mint_info is None and rug is None:
        out["status"] = "missing"
        return out
    out["status"] = "ok"
    if src_freeze:
        out["flags"].append({"level": "critical", "text": "Freeze authority is set: the issuer can freeze holders' tokens, which blocks selling."})
    if src_mint:
        out["flags"].append({"level": "high", "text": "Mint authority is set: supply can be increased at will (dilution)."})
    if rug:
        if rug.get("rugged"):
            out["flags"].append({"level": "critical", "text": "RugCheck marks this token as rugged."})
        tf = rug.get("transferFee") or {}
        if (tf.get("pct") or 0) > 0:
            out["flags"].append({"level": "high", "text": f"Token-2022 transfer fee of {tf['pct']}% applies to every transfer (exit tax)."})
        meta = rug.get("tokenMeta") or {}
        if meta.get("mutable"):
            out["flags"].append({"level": "low", "text": "Token metadata is mutable (name/image can be changed)."})
        if rug.get("graphInsidersDetected"):
            out["flags"].append({"level": "high", "text": f"RugCheck detected insider wallet networks ({rug.get('graphInsidersDetected')} wallets)."})
        out["rugcheck_score_normalised"] = rug.get("score_normalised")
        out["rugcheck_risks"] = [{"name": r.get("name"), "level": r.get("level"), "description": r.get("description"), "value": r.get("value")}
                                 for r in (rug.get("risks") or [])]
        out["launchpad"] = (rug.get("launchpad") or {}).get("name") if isinstance(rug.get("launchpad"), dict) else rug.get("launchpad")
        out["creator"] = rug.get("creator")
        out["creator_balance"] = rug.get("creatorBalance")
        lp = []
        for m in rug.get("markets") or []:
            l = m.get("lp") or {}
            lp.append({"market": m.get("marketType"), "pubkey": m.get("pubkey"), "lp_locked_pct": l.get("lpLockedPct"),
                       "lp_locked_usd": l.get("lpLockedUSD"), "liquidity_usd": (l.get("quoteUSD") or 0) + (l.get("baseUSD") or 0)})
        out["markets"] = lp
    return out


def holder_summary(rug: dict | None) -> dict:
    if not rug or not rug.get("topHolders"):
        return {"status": "missing"}
    known = rug.get("knownAccounts") or {}
    amm_owners = {a for a, v in known.items() if (v or {}).get("type") in ("AMM", "LOCKER")}
    rows = []
    for h in rug["topHolders"]:
        is_pool = h.get("owner") in amm_owners or h.get("address") in amm_owners
        rows.append({"address": h.get("address"), "owner": h.get("owner"), "pct": h.get("pct"),
                     "insider": bool(h.get("insider")), "is_pool_or_locker": is_pool,
                     "label": (known.get(h.get("owner")) or known.get(h.get("address")) or {}).get("name")})
    ex = [r for r in rows if not r["is_pool_or_locker"]]
    top10 = sum((r["pct"] or 0) for r in ex[:10])
    return {"status": "ok", "total_holders": rug.get("totalHolders"), "top1_pct": ex[0]["pct"] if ex else None,
            "top10_pct_ex_pools": top10, "insider_count_top": sum(1 for r in rows if r["insider"]), "rows": rows[:20],
            "note": "Percentages of supply from RugCheck; pool/locker accounts identified via RugCheck's known-accounts list are excluded from concentration."}


def exit_risk(market: dict, contract: dict) -> dict:
    reasons, level = [], "low"

    def bump(l, why):
        nonlocal level
        order = ["low", "medium", "high", "critical"]
        if order.index(l) > order.index(level):
            level = l
        reasons.append(why)

    liq, imp = market.get("liquidity_usd"), market.get("sell_impact_1k")
    if liq is None:
        bump("high", "Liquidity unknown.")
    elif liq < 5_000:
        bump("critical", f"Liquidity only ${liq:,.0f}: even small sales move the price heavily or fail.")
    elif liq < 50_000:
        bump("high", f"Thin liquidity (${liq:,.0f}).")
    elif liq < 250_000:
        bump("medium", f"Moderate liquidity (${liq:,.0f}).")
    if imp is not None and imp > 0.10:
        bump("critical", f"Estimated price impact of a $1,000 sale ~{imp * 100:.1f}%.")
    elif imp is not None and imp > 0.03:
        bump("high", f"Estimated price impact of a $1,000 sale ~{imp * 100:.1f}%.")
    for f in contract.get("flags", []):
        if f["level"] in ("critical", "high") and ("Freeze" in f["text"] or "rugged" in f["text"] or "transfer fee" in f["text"]):
            bump(f["level"], f["text"])
    mk = [m for m in contract.get("markets", []) if m.get("lp_locked_pct") is not None]
    if mk:
        main = max(mk, key=lambda m: m.get("liquidity_usd") or 0)
        if (main.get("lp_locked_pct") or 0) < 50 and (main.get("market") or "").lower() not in ("meteoradlmm", "orca", "raydium_clmm", "meteora_dlmm"):
            bump("high", f"Only {main['lp_locked_pct']:.0f}% of the main pool's LP is locked/burned: liquidity can be withdrawn.")
    if market.get("liq_to_mcap") is not None and market["liq_to_mcap"] < 0.02:
        bump("high", f"On-chain DEX liquidity (all Solana pairs) is {market['liq_to_mcap'] * 100:.1f}% of market cap: the quoted market cap is not realisable on-chain "
                     "(centralised-exchange order books are not included).")
    if not reasons:
        reasons.append("No exit-risk rule triggered (still assume memecoins can go to zero).")
    return {"level": level, "reasons": reasons,
            "note": "Price-impact figures assume a constant-product pool and are estimates; actual slippage depends on pool type and routing."}


def onchain_bot_signals(market: dict, rug: dict | None) -> list[dict]:
    s = []
    ats, n = market.get("avg_trade_usd_24h"), market.get("txns_24h") or 0
    if ats is not None and n > 2000 and ats < 25:
        s.append({"signal": "Many tiny trades", "detail": f"{n:,} txns in 24h averaging ${ats:.2f} — typical of bot/volume-bot activity."})
    vl = market.get("vol_to_liq_24h")
    if vl is not None and vl > 10:
        s.append({"signal": "Volume far exceeds liquidity", "detail": f"24h volume is {vl:.0f}x pool liquidity — possible wash trading or bot churn."})
    bs = market.get("buy_sell_ratio_24h")
    if bs is not None and (bs > 3 or bs < 0.33) and n > 200:
        s.append({"signal": "Lopsided buy/sell count", "detail": f"buy/sell transaction ratio {bs:.2f} in 24h."})
    if rug and rug.get("insiderNetworks"):
        s.append({"signal": "Insider networks", "detail": f"RugCheck lists {len(rug['insiderNetworks'])} insider wallet network(s)."})
    return s


# ---------------------------------------------------------------------------------------------
# Social signals
SOCIAL_COLUMNS = ["post_url", "text", "publisher", "publisher_followers", "publisher_created_at", "published_at",
                  "likes", "reposts", "replies", "views", "measured_at", "snapshot_source"]
PROMO = re.compile(r"\b(100x|1000x|gem|moon|ape|send it|next \w+|don't miss|presale|airdrop)\b", re.I)


def parse_social_csv(text: str) -> list[dict]:
    rows = []
    for r in csv.DictReader(text.splitlines()):
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        if not r.get("published_at"):
            continue
        for k in ("publisher_followers", "likes", "reposts", "replies", "views"):
            try:
                r[k] = int(float(r[k])) if r.get(k) not in (None, "") else None
            except ValueError:
                r[k] = None
        r.setdefault("snapshot_source", "CSV import")
        if not r.get("snapshot_source"):
            r["snapshot_source"] = "CSV import"
        rows.append(r)
    return rows


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def annotate_posts(posts: list[dict]) -> list[dict]:
    """Add per-post timing/bot flags. Metrics are labelled as measured at `measured_at`, never at publication."""
    norm = lambda t: re.sub(r"\W+", " ", (t or "").lower()).strip()
    text_pubs: dict[str, set] = defaultdict(set)
    for p in posts:
        if p.get("text"):
            text_pubs[norm(p["text"])].add(p.get("publisher"))
    out = []
    for p in posts:
        q = dict(p)
        flags = []
        pub, meas = _dt(p.get("published_at")), _dt(p.get("measured_at"))
        if meas and pub:
            lag = (meas - pub).total_seconds() / 3600
            q["metrics_lag_hours"] = round(lag, 1)
            q["metrics_basis"] = ("approximately at publication (measured within 1h)" if lag <= 1 else
                                  f"measured {lag:.0f}h after publication — NOT the value at publication time")
        else:
            q["metrics_basis"] = "measurement time unknown — treat metrics as current, not historical"
        f = p.get("publisher_followers")
        eng = sum(x or 0 for x in (p.get("likes"), p.get("reposts"), p.get("replies")))
        if f is not None and f < 1000 and eng > max(50, f * 0.5):
            flags.append("engagement disproportionate to follower count")
        created = _dt(p.get("publisher_created_at"))
        if created and pub and (pub - created).days < 30:
            flags.append(f"account {(pub - created).days} days old at posting")
        if p.get("text") and len(text_pubs[norm(p["text"])]) >= 3:
            flags.append(f"identical text posted by {len(text_pubs[norm(p['text'])])} accounts")
        if p.get("text") and PROMO.search(p["text"]):
            flags.append("promotional language")
        q["bot_or_spam_flags"] = flags
        out.append(q)
    # bursts: >=5 distinct publishers within 10 minutes
    times = sorted((_dt(p.get("published_at")), p.get("publisher")) for p in posts if _dt(p.get("published_at")))
    bursts = 0
    for i in range(len(times)):
        win = {pub for t, pub in times[i:] if (t - times[i][0]) <= timedelta(minutes=10)}
        if len(win) >= 5:
            bursts += 1
    return out if not bursts else [dict(p, burst_context=f"{bursts} 10-minute window(s) with >=5 distinct posters") for p in out]


def lead_lag(posts: list[dict], bars: list[list]) -> dict:
    """Compare price change in the 24h after each post with the 24h before it and with the average
    24h change over the whole sample. This measures temporal association only."""
    if not posts or len(bars) < 50:
        return {"status": "insufficient", "note": "Needs posts plus hourly OHLCV covering their timestamps (GeckoTerminal free tier: last 180 days)."}
    ts = [b[0] for b in bars]
    close = [b[4] for b in bars]
    import bisect

    def px_at(t: float):
        k = bisect.bisect_right(ts, t) - 1
        return close[k] if k >= 0 else None

    events = []
    for p in posts:
        d = _dt(p.get("published_at"))
        if not d:
            continue
        t = d.timestamp()
        if t < ts[0] + 86400 or t > ts[-1] - 86400:
            continue
        p0, pb, pa = px_at(t), px_at(t - 86400), px_at(t + 86400)
        if p0 and pb and pa:
            events.append({"post_url": p.get("post_url"), "before_24h": p0 / pb - 1, "after_24h": pa / p0 - 1})
    if not events:
        return {"status": "insufficient", "note": "No posts fall inside the available price history (with 24h on both sides)."}
    base = [close[i + 24] / close[i] - 1 for i in range(0, len(close) - 24, 6) if close[i]]
    avg = lambda xs: sum(xs) / len(xs) if xs else None
    return {
        "status": "ok", "n_posts": len(events), "avg_after_24h": avg([e["after_24h"] for e in events]),
        "avg_before_24h": avg([e["before_24h"] for e in events]), "baseline_avg_24h": avg(base), "events": events[:50],
        "interpretation": ("Correlation only. A post followed by a price move does not show the post caused it: promotion is often "
                           "timed after moves (see 'before' column), coordinated groups post and trade together, and market-wide moves "
                           "affect all tokens. A causal claim would need e.g. many independent posts, a control group of similar tokens, "
                           "and archived engagement snapshots — not available here."),
    }


# ---------------------------------------------------------------------------------------------
# Scoring
MEME_WEIGHTS = {"liquidity": 0.20, "exit": 0.10, "contract": 0.20, "holders": 0.15, "activity": 0.10, "momentum": 0.10, "community": 0.15}


def meme_factors(market: dict, contract: dict, holders: dict, social: dict | None) -> list[dict]:
    fs = []

    def add(key, label, value, display, sub, rule, status="ok"):
        fs.append({"key": key, "label": label, "value": value, "display": display,
                   "subscore": None if sub is None else round(sub, 1), "status": status if sub is not None else "missing", "rule": rule})

    liq = market.get("liquidity_usd")
    add("liquidity", "Liquidity depth", liq, f"${liq:,.0f}" if liq else None,
        lin(math.log10(liq), 4, 6) if liq and liq > 0 else None, "log10(liquidity USD): $10k -> 0, $1M -> 100")
    imp = market.get("sell_impact_1k")
    add("exit", "Exit cost ($1k sale impact, est.)", imp, f"{imp * 100:.2f}%" if imp is not None else None,
        lin(imp, 0.05, 0.005) if imp is not None else None, "5% -> 0, 0.5% -> 100 (constant-product estimate)")
    if contract.get("status") == "ok":
        s = 100.0
        for f in contract["flags"]:
            s -= {"critical": 100, "high": 40, "low": 10}.get(f["level"], 0)
        add("contract", "Contract & authority safety", None, f"{len(contract['flags'])} flag(s)", max(0.0, s),
            "start 100; critical flag -100, high -40, low -10")
    else:
        add("contract", "Contract & authority safety", None, None, None, "needs RugCheck or on-chain mint data")
    t10 = holders.get("top10_pct_ex_pools")
    add("holders", "Holder concentration (top 10, ex-pools)", t10, f"{t10:.1f}%" if t10 is not None else None,
        lin(t10, 60, 15) if t10 is not None else None, "top-10 share of supply: 60% -> 0, 15% -> 100")
    vl = market.get("vol_to_liq_24h")
    sub = None
    if vl is not None:
        sub = lin(vl, 0.1, 2.0) if vl <= 10 else 30.0
    add("activity", "Trading activity (24h volume / liquidity)", vl, f"{vl:.2f}x" if vl is not None else None, sub,
        "0.1x -> 0, 2x -> 100; above 10x capped at 30 (wash-trading risk)")
    ch = (market.get("price_change") or {}).get("h24")
    add("momentum", "24h price change", ch, f"{ch:+.1f}%" if ch is not None else None,
        lin(ch, -30, 50) if ch is not None else None, "-30% -> 0, +50% -> 100 (extremely noisy for memecoins)")
    links = {s.get("type") for s in market.get("socials", [])} | ({"website"} if market.get("websites") else set())
    csub = min(100.0, 33.4 * len(links & {"twitter", "telegram", "website"}))
    disp = ", ".join(sorted(links)) or "no social links"
    if social and social.get("posts"):
        n = len(social["posts"])
        flagged = sum(1 for p in social["posts"] if p.get("bot_or_spam_flags"))
        pubs = len({p.get("publisher") for p in social["posts"]})
        csub = 0.5 * csub + 0.5 * lin(pubs, 1, 30) * (1 - flagged / n)
        disp += f"; {n} posts from {pubs} publishers, {flagged} flagged as possible bot/spam"
    add("community", "Community footprint", None, disp, csub,
        "links (X, Telegram, website) 33 pts each; with imported posts: half from unique publishers (1 -> 0, 30 -> 100) discounted by bot/spam share")
    return fs


def meme_score(factors: list[dict], exit_level: str, data_mode: str = "live") -> dict:
    num = den = 0.0
    for f in factors:
        if f["subscore"] is not None:
            w = MEME_WEIGHTS[f["key"]]
            num += w * f["subscore"]
            den += w
    raw = num / den if den else None
    capped = raw is not None and exit_level == "critical" and raw > 20
    score = min(raw, 20.0) if (raw is not None and exit_level == "critical") else raw
    cov = den / sum(MEME_WEIGHTS.values())
    conf = "Sample data" if data_mode == "sample" else ("High" if cov >= 0.85 else "Medium" if cov >= 0.6 else "Low")
    return {"score": None if score is None else round(score, 1), "raw_score": None if raw is None else round(raw, 1),
            "capped_for_exit_risk": capped, "coverage": round(cov, 2), "confidence": conf,
            "label": "Research attention score (higher = more data-supported reasons to look closer; NOT a buy signal)"}
