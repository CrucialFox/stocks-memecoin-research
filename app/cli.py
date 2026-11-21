"""Command-line entry points (headless use and scheduling).

  python -m app.cli analyze NVDA                 # one stock report (JSON summary)
  python -m app.cli backtest-stocks --horizon short [--fundamentals] [--sample] [--tickers A,B,C]
  python -m app.cli backtest-memecoins [--universe discovery|csv] [--sample]
  python -m app.cli snapshot-memecoins MINT1,MINT2   # record point-in-time token state (schedule hourly/daily)
"""
from __future__ import annotations

import argparse
import json

from .config import load_settings
from .services import Job, Services


def _print_bt(r: dict):
    if r.get("status") != "ok":
        print("ERROR:", r.get("error"))
        return
    print("Survivorship:", r["survivorship"]["statement"])
    print("Chosen on train:", r["tuning"]["chosen"])
    for p, v in r["periods"].items():
        m = v["strategy"].get("metrics") or {}
        print(f"  {p:10s} {v['range'][0]}..{v['range'][1]}  total {m.get('total_return', float('nan')):+.3f}  "
              f"maxDD {m.get('max_drawdown', float('nan')):+.3f}  trades {m.get('trades')}")
        for k, b in v.items():
            if k.startswith("baseline"):
                tr = (b.get("metrics") or b).get("total_return") if not b.get("error") else None
                print(f"      {k[9:]:28s} total {tr:+.3f}" if tr is not None else f"      {k[9:]:28s} {b.get('error')}")
    if r.get("test_run", {}).get("warning"):
        print("WARNING:", r["test_run"]["warning"])
    print(r["case_studies"]["statement"])
    print("Saved:", r.get("saved_as"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze"); a.add_argument("symbol"); a.add_argument("--sample", action="store_true")
    b = sub.add_parser("backtest-stocks"); b.add_argument("--horizon", default="short", choices=["short", "medium", "long"])
    b.add_argument("--fundamentals", action="store_true"); b.add_argument("--sample", action="store_true"); b.add_argument("--tickers", default="")
    m = sub.add_parser("backtest-memecoins"); m.add_argument("--universe", default="discovery", choices=["discovery", "csv"]); m.add_argument("--sample", action="store_true")
    s = sub.add_parser("snapshot-memecoins"); s.add_argument("mints")
    args = ap.parse_args(argv)
    svc = Services(load_settings())
    job = Job(args.cmd)
    job.progress = lambda d, t, msg="": print(f"\r[{d}/{t}] {msg[:60]:60s}", end="", flush=True)  # type: ignore[method-assign]
    if args.cmd == "analyze":
        r = svc.stock_research("sample" if args.sample else "live").analyze(args.symbol.upper())
        print(json.dumps({k: r.get(k) for k in ("symbol", "name", "status", "warnings")}, indent=1))
        for h, v in (r.get("horizons") or {}).items():
            print(f"{h:7s} score {v['score']}  confidence {v['confidence']}  missing {v['missing']}")
    elif args.cmd == "backtest-stocks":
        params = {"mode": "sample" if args.sample else "live", "horizon": args.horizon, "include_fundamentals": args.fundamentals,
                  "symbols": [t for t in args.tickers.split(",") if t] or None}
        r = svc.stock_backtest(job, params); print(); _print_bt(r)
    elif args.cmd == "backtest-memecoins":
        r = svc.memecoin_backtest(job, {"mode": "sample" if args.sample else "live", "universe": args.universe}); print(); _print_bt(r)
    elif args.cmd == "snapshot-memecoins":
        for row in svc.meme_research("live").snapshot([x.strip() for x in args.mints.split(",") if x.strip()]):
            print(row)


if __name__ == "__main__":
    main()
