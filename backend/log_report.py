"""접속 기록(caddy) · 보안 기록(security_log)을 요약한다 — "누가 얼마나 긁어 갔나" 를 보는 도구.

    # 서버 (/srv/nongsdak) — web 컨테이너에 두 기록 폴더가 붙어 있다 (docker-compose.prod.yml)
    docker compose exec web python -m backend.log_report              # 최근 1일
    docker compose exec web python -m backend.log_report --days 7
    docker compose exec web python -m backend.log_report --ip 1.2.3.4 # 그 IP 가 본 주소들

    # 이 PC 에서 받은 파일로
    uv run python -m backend.log_report --access 내려받은폴더 --security 내려받은폴더

표준 라이브러리만 쓴다. 기록 형식은 Caddyfile(log) · backend/security_log.py 를 따른다.
"""

import argparse
import gzip
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))

# User-Agent 에 이 말이 있으면 사람이 아닌 프로그램으로 본다 (대소문자 무시)
BOT_RE = re.compile(r"bot|crawl|spider|slurp|scrap|python|curl|wget|go-http|java/|okhttp|axios|node-fetch|"
                    r"httpclient|libwww|headless|phantom|selenium|playwright|puppeteer|aiohttp|httpx|requests",
                    re.I)


def is_bot(ua):
    return not ua or bool(BOT_RE.search(ua))


def _open(path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


def _lines(paths):
    for p in sorted(paths):
        try:
            with _open(p) as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            yield json.loads(line)
                        except ValueError:
                            continue
        except OSError as e:
            print(f"  ! {p.name} 읽기 실패: {e}", file=sys.stderr)


def read_access(folder, since_ts):
    """caddy 접속 기록 → [{ts, ip, method, uri, status, ua, ms}] (since_ts 이후)."""
    rows = []
    for r in _lines(Path(folder).glob("access*.log*")):
        ts = r.get("ts")
        if not isinstance(ts, (int, float)) or ts < since_ts:
            continue
        req = r.get("request") or {}
        ua = ((req.get("headers") or {}).get("User-Agent") or [""])[0]
        rows.append({"ts": ts, "ip": req.get("client_ip") or req.get("remote_ip") or "-",
                     "method": req.get("method", ""), "uri": req.get("uri", ""),
                     "status": int(r.get("status") or 0), "ua": ua,
                     "ms": float(r.get("duration") or 0) * 1000})
    return rows


def read_security(folder, since):
    """보안 기록 → 사건 dict 목록 (since 이후)."""
    out = []
    for r in _lines(Path(folder).glob("security-*.log")):
        try:
            ts = datetime.fromisoformat(r["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=KST)
        if ts >= since:
            out.append(r)
    return out


def _path(uri):
    return uri.split("?", 1)[0]


def _short(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


def summarize_access(rows, top=10):
    lines = []
    if not rows:
        return ["  (기록 없음)"]
    ips = Counter(r["ip"] for r in rows)
    bots = [r for r in rows if is_bot(r["ua"])]
    lines.append(f"  요청 {len(rows):,}건 · IP {len(ips):,}개 · 프로그램(봇 · 스크립트)으로 보이는 요청 "
                 f"{len(bots):,}건 ({len(bots) / len(rows):.0%})")
    status = Counter(f"{r['status'] // 100}xx" for r in rows)
    lines.append("  상태: " + " · ".join(f"{k} {v:,}" for k, v in sorted(status.items())))

    by_ip = defaultdict(list)
    for r in rows:
        by_ip[r["ip"]].append(r)
    lines.append("")
    lines.append(f"  요청이 많은 IP (위 {top})")
    lines.append(f"  {'IP':<40} {'요청':>7} {'API':>6} {'4xx':>5} {'주소 수':>7}  User-Agent")
    for ip, n in ips.most_common(top):
        rs = by_ip[ip]
        api = sum(1 for r in rs if r["uri"].startswith("/api/"))
        err = sum(1 for r in rs if 400 <= r["status"] < 500)
        paths = len({_path(r["uri"]) for r in rs})
        ua = Counter(r["ua"] for r in rs).most_common(1)[0][0] or "(없음)"
        mark = "🤖 " if is_bot(ua) else ""
        lines.append(f"  {ip:<40} {n:>7,} {api:>6,} {err:>5,} {paths:>7,}  {mark}{_short(ua, 70)}")

    lines.append("")
    lines.append(f"  프로그램으로 보이는 User-Agent (위 {top})")
    for ua, n in Counter(r["ua"] or "(없음)" for r in bots).most_common(top):
        lines.append(f"  {n:>7,}  {_short(ua, 100)}")

    nf = Counter(_path(r["uri"]) for r in rows if r["status"] == 404)
    if nf:
        lines.append("")
        lines.append(f"  없는 주소(404)를 찾은 요청 — 취약점 훑기일 수 있다 (위 {top})")
        for p, n in nf.most_common(top):
            lines.append(f"  {n:>7,}  {_short(p, 100)}")
    return lines


def detail_ip(rows, ip, top=30):
    rs = [r for r in rows if r["ip"] == ip]
    if not rs:
        return [f"  {ip}: 기록 없음"]
    first = datetime.fromtimestamp(min(r["ts"] for r in rs), KST)
    last = datetime.fromtimestamp(max(r["ts"] for r in rs), KST)
    span = max((last - first).total_seconds(), 1)
    lines = [f"  {ip}: 요청 {len(rs):,}건 · {first:%m-%d %H:%M} ~ {last:%m-%d %H:%M} · "
             f"분당 {len(rs) / span * 60:.1f}건"]
    lines.append("  User-Agent: " + " | ".join(_short(u or "(없음)", 80)
                                               for u, _ in Counter(r["ua"] for r in rs).most_common(3)))
    lines.append(f"  자주 본 주소 (위 {top})")
    for p, n in Counter(f"{r['method']} {_path(r['uri'])}" for r in rs).most_common(top):
        lines.append(f"  {n:>7,}  {_short(p, 100)}")
    return lines


def summarize_security(events, top=10):
    if not events:
        return ["  (기록 없음)"]
    lines = ["  " + " · ".join(f"{k} {v:,}" for k, v in Counter(e["event"] for e in events).most_common())]
    bad = [e for e in events if e["event"] in ("login_failed", "login_blocked", "api_key_invalid", "api_limited")]
    if bad:
        lines.append("")
        lines.append(f"  실패 · 차단이 많은 IP (위 {top})")
        by_ip = defaultdict(Counter)
        for e in bad:
            by_ip[e.get("ip", "-")][e["event"]] += 1
        ranked = sorted(by_ip.items(), key=lambda kv: -sum(kv[1].values()))[:top]
        for ip, c in ranked:
            lines.append(f"  {ip:<40} " + " · ".join(f"{k} {v}" for k, v in c.most_common()))
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description="접속 기록 · 보안 기록 요약")
    ap.add_argument("--days", type=float, default=1, help="최근 며칠 (기본 1)")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--ip", help="이 IP 가 본 주소를 자세히")
    ap.add_argument("--access", default=os.environ.get("ACCESS_LOG_DIR", "/logs/caddy"),
                    help="caddy 접속 기록 폴더")
    ap.add_argument("--security", default=os.environ.get("SECURITY_LOG_DIR", "/app/logs/security"),
                    help="보안 기록 폴더")
    a = ap.parse_args(argv)

    since_ts = time.time() - a.days * 86400
    since = datetime.fromtimestamp(since_ts, KST)
    print(f"■ {since:%Y-%m-%d %H:%M} 이후 (최근 {a.days:g}일, 한국 시각)\n")

    print(f"■ 접속 기록 — {a.access}")
    if Path(a.access).is_dir():
        rows = read_access(a.access, since_ts)
        print("\n".join(detail_ip(rows, a.ip) if a.ip else summarize_access(rows, a.top)))
    else:
        print("  폴더가 없다 (서버가 아니면 --access 로 폴더를 준다)")

    if not a.ip:
        print(f"\n■ 보안 기록 — {a.security}")
        if Path(a.security).is_dir():
            print("\n".join(summarize_security(read_security(a.security, since), a.top)))
        else:
            print("  폴더가 없다 (서버가 아니면 --security 로 폴더를 준다)")


if __name__ == "__main__":
    main()
