"""Local HTTP server: JSON API + static dashboard. Binds to 127.0.0.1 by default (personal tool)."""
from __future__ import annotations

import json
import mimetypes
import re
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import ROOT, load_settings
from .providers.prices import ProviderError, parse_price_csv
from .services import Services

WEB = ROOT / "web"
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


def make_handler(svc: Services):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ResearchDashboard/0.1"

        def log_message(self, fmt, *args):  # quieter console
            if "/api/jobs/" not in (args[0] if args else ""):
                super().log_message(fmt, *args)

        # ---- helpers ---------------------------------------------------------------
        def _json(self, obj, code=200):
            body = json.dumps(obj, default=str, allow_nan=False).encode() if _finite(obj) else json.dumps(_clean(obj), default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20_000_000:
                raise ValueError("body too large")
            return self.rfile.read(n) if n else b""

        def _q(self):
            u = urllib.parse.urlparse(self.path)
            return u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

        # ---- routing ---------------------------------------------------------------
        def do_GET(self):
            path, q = self._q()
            try:
                if not path.startswith("/api/"):
                    return self._static(path)
                mode = "sample" if q.get("mode") == "sample" else "live"
                if path == "/api/status":
                    return self._json(svc.status())
                if path == "/api/macro":
                    if mode == "sample":
                        return self._json({"series": [], "regime_notes": [], "errors": [], "caveat": "Macro panel shows live FRED data only; not available in sample mode."})
                    return self._json(svc.macro())
                if path == "/api/stocks/analyze":
                    sym = (q.get("symbol") or "").upper().strip()
                    if not SYMBOL_RE.match(sym):
                        return self._json({"status": "error", "error": "invalid ticker"}, 400)
                    return self._json(svc.stock_research(mode).analyze(sym, include_news=q.get("news") == "1"))
                if path == "/api/memecoins/discover":
                    return self._json(svc.meme_research(mode).discover(limit=int(q.get("limit", 30))))
                if path == "/api/memecoins/analyze":
                    return self._json(svc.meme_research(mode).analyze(q.get("mint", ""), include_x=q.get("x") == "1"))
                if path.startswith("/api/jobs/"):
                    job = svc.jobs.get(path.rsplit("/", 1)[-1])
                    return self._json(job.to_json() if job else {"status": "error", "error": "unknown job"}, 200 if job else 404)
                if path == "/api/backtest/history":
                    return self._json(svc.backtest_history())
                if path == "/api/backtest/load":
                    return self._json(svc.load_backtest(q.get("file", "")))
                if path == "/api/memecoins/snapshots":
                    return self._json({"snapshots": svc.cache.snapshots("memecoin", q.get("mint") or None, 200)})
                return self._json({"error": "not found"}, 404)
            except FileNotFoundError:
                return self._json({"error": "not found"}, 404)
            except Exception as e:
                traceback.print_exc()
                return self._json({"status": "error", "error": f"{type(e).__name__}: {e}"}, 500)

        def do_POST(self):
            path, q = self._q()
            try:
                raw = self._body()
                mode = "sample" if q.get("mode") == "sample" else "live"
                if path == "/api/stocks/screen":
                    params = json.loads(raw or b"{}")
                    syms = [s.strip().upper() for s in (params.get("symbols") or svc.s.watchlist) if s.strip()]
                    syms = [s for s in syms if SYMBOL_RE.match(s)][:150]
                    if mode == "sample":
                        from .providers.prices import SamplePriceProvider
                        syms = [s for s in SamplePriceProvider.SYMBOLS if s != "DEMOSPY"]
                    research = svc.stock_research(mode)
                    job = svc.jobs.start("stock_screen", lambda j: research.screen(syms, progress=j.progress))
                    return self._json(job.to_json(False))
                if path == "/api/backtest/stocks":
                    params = json.loads(raw or b"{}")
                    params["mode"] = mode
                    job = svc.jobs.start("stock_backtest", lambda j: svc.stock_backtest(j, params))
                    return self._json(job.to_json(False))
                if path == "/api/backtest/memecoins":
                    params = json.loads(raw or b"{}")
                    params["mode"] = mode
                    job = svc.jobs.start("memecoin_backtest", lambda j: svc.memecoin_backtest(j, params))
                    return self._json(job.to_json(False))
                if path == "/api/import/prices":
                    sym = (q.get("symbol") or "").upper()
                    if not SYMBOL_RE.match(sym):
                        return self._json({"error": "invalid ticker"}, 400)
                    text = raw.decode("utf-8-sig")
                    ps = parse_price_csv(sym, text)  # validates before saving
                    (svc.s.imports_dir / "prices" / f"{sym}.csv").write_text(text, encoding="utf-8")
                    return self._json({"ok": True, "symbol": sym, "rows": len(ps), "first": ps.dates[0], "last": ps.last_date})
                if path == "/api/memecoins/social":
                    n = svc.meme_research("live").save_social_csv(q.get("mint", ""), raw.decode("utf-8-sig"))
                    return self._json({"ok": True, "rows": n})
                return self._json({"error": "not found"}, 404)
            except (ValueError, ProviderError) as e:
                return self._json({"status": "error", "error": str(e)}, 400)
            except Exception as e:
                traceback.print_exc()
                return self._json({"status": "error", "error": f"{type(e).__name__}: {e}"}, 500)

        def _static(self, path: str):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            p = (WEB / rel).resolve()
            if WEB.resolve() not in p.parents or not p.is_file():
                self.send_error(404)
                return
            body = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", (mimetypes.guess_type(p.name)[0] or "application/octet-stream") + ("; charset=utf-8" if p.suffix in (".html", ".js", ".css") else ""))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

    return Handler


def _finite(o) -> bool:
    import math
    if isinstance(o, float):
        return math.isfinite(o)
    if isinstance(o, dict):
        return all(_finite(v) for v in o.values())
    if isinstance(o, (list, tuple)):
        return all(_finite(v) for v in o)
    return True


def _clean(o):
    import math
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def main():
    s = load_settings()
    svc = Services(s)
    httpd = ThreadingHTTPServer((s.host, s.port), make_handler(svc))
    print(f"Research dashboard running at http://{s.host}:{s.port}  (Ctrl+C to stop)")
    for w in svc.status()["warnings"]:
        print("WARNING:", w)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
