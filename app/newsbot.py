"""Daily top-10 economic news, delivered to you on Telegram.

  python -m app.newsbot preview     # build today's digest and print it; sends nothing
  python -m app.newsbot setup       # after pressing Start in your bot: find your chat id, save it to .env, send a test
  python -m app.newsbot send        # build and send the digest (this is what the daily schedule runs)

Needs TELEGRAM_BOT_TOKEN (from @BotFather) in .env or the environment; `setup` fills in TELEGRAM_CHAT_ID.
Optional NEWS_TZ (for example "+08:00") sets the time shown in the message; default is local time.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import ROOT, Settings, load_settings
from .net import Cache, HttpClient
from .news.digest import build_stories, digest_record, format_telegram, rank
from .news.telegram import Telegram, TelegramError, private_chats
from .providers.news_rss import fetch_all


def local_now(tz_spec: str) -> tuple[datetime, str]:
    m = re.fullmatch(r"([+-])(\d{1,2}):?(\d{2})?", tz_spec or "")
    if m:
        sign = 1 if m.group(1) == "+" else -1
        off = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0)) * sign
        now = datetime.now(timezone(off))
    else:
        now = datetime.now().astimezone()
    off = now.utcoffset() or timedelta(0)
    mins = int(off.total_seconds() // 60)
    label = "UTC" if mins == 0 else f"UTC{'+' if mins > 0 else '-'}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
    return now, label


def set_env_value(path: Path, key: str, value: str) -> None:
    """Set KEY=value in a .env file, replacing an existing line or appending one."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pat = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for i, line in enumerate(lines):
        if pat.match(line):
            lines[i] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_digest(settings: Settings, top_n: int = 10):
    http = HttpClient(Cache(settings.cache_dir / "cache.sqlite"), offline=settings.offline)
    results = fetch_all(http)
    now, label = local_now(settings.news_tz)
    top = rank(build_stories(results, now.astimezone(timezone.utc)), top_n)
    record = digest_record(top, results, now)
    out = settings.news_dir / f"{now.strftime('%Y-%m-%d_%H%M')}.json"
    out.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    return format_telegram(top, results, now, label), record, out


def _plain(msg: str) -> str:
    """Telegram HTML -> readable console text."""
    import html
    msg = re.sub(r'<a href="([^"]*)">(.*?)</a>', r"\2", msg)
    return html.unescape(re.sub(r"</?[bi]>", "", msg))


def cmd_preview(settings: Settings) -> int:
    msgs, record, path = build_digest(settings)
    for m in msgs:
        print(_plain(m))
        print()
    print(f"Saved: {path}")
    return 0


def cmd_send(settings: Settings) -> int:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        print("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set (run `python -m app.newsbot setup` first).",
              file=sys.stderr)
        return 2
    bot = Telegram(settings.telegram_bot_token)
    try:
        msgs, record, path = build_digest(settings)
    except Exception as e:  # still tell the user something went wrong
        bot.send_message(settings.telegram_chat_id, f"Economic news digest failed today: {type(e).__name__}: {e}"[:500])
        raise
    for m in msgs:
        bot.send_message(settings.telegram_chat_id, m)
    print(f"Sent {len(msgs)} message(s) with {len(record['stories'])} stories. Saved: {path}")
    return 0


def cmd_setup(settings: Settings, wait: int) -> int:
    if not settings.telegram_bot_token:
        print("Put TELEGRAM_BOT_TOKEN=<token from @BotFather> in .env first.", file=sys.stderr)
        return 2
    bot = Telegram(settings.telegram_bot_token, timeout=45)
    me = bot.get_me()
    print(f"Bot: @{me.get('username')}  ({me.get('first_name')})")
    chats = private_chats(bot.get_updates())
    if not chats:
        print(f"Open https://t.me/{me.get('username')} , press Start (or send any message). Waiting up to {wait}s...")
        deadline = time.monotonic() + wait
        while not chats and time.monotonic() < deadline:
            # Telegram ends each long poll after at most ~50 s, so poll repeatedly until the deadline.
            step = int(max(1, min(25, deadline - time.monotonic())))
            chats = private_chats(bot.get_updates(wait_seconds=step))
    if not chats:
        print("No message received. Press Start in your bot, then run setup again.", file=sys.stderr)
        return 1
    chat = chats[0]
    who = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username") or "?"
    set_env_value(ROOT / ".env", "TELEGRAM_CHAT_ID", str(chat["id"]))
    print(f"Chat found: {who}. Saved TELEGRAM_CHAT_ID to .env.")
    bot.send_message(chat["id"], "Connected. You'll get the top 10 economic news here every day.")
    print("Test message sent.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.newsbot", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preview")
    sub.add_parser("send")
    s = sub.add_parser("setup")
    s.add_argument("--wait", type=int, default=120, help="seconds to wait for you to press Start")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    settings = load_settings()
    try:
        if args.cmd == "preview":
            return cmd_preview(settings)
        if args.cmd == "send":
            return cmd_send(settings)
        return cmd_setup(settings, args.wait)
    except TelegramError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
