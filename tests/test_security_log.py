"""보안 기록(backend/security_log.py) · 기록 요약(backend/log_report.py) — DB 없이."""

import gzip
import json
from datetime import date, timedelta

import pytest
from starlette.requests import Request

from backend import log_report, security_log


def _request(ip="9.9.9.9", ua="Mozilla/5.0", path="/api/auth/login"):
    return Request({"type": "http", "method": "POST", "path": path, "query_string": b"",
                    "headers": [(b"user-agent", ua.encode())], "client": (ip, 1234),
                    "server": ("test", 80), "scheme": "http"})


@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(security_log, "_sinks", [got.append])
    monkeypatch.setattr(security_log, "_files", None)
    return got


def test_event_has_request_fields_and_cuts_long_user_agent(events, capsys):
    security_log.event("login_failed", _request(ua="x" * 500), user_no=3)
    e = events[0]
    assert e["event"] == "login_failed" and e["ip"] == "9.9.9.9" and e["path"] == "/api/auth/login"
    assert len(e["ua"]) == security_log.UA_MAX and e["user_no"] == 3
    assert e["ts"].endswith("+09:00")
    line = capsys.readouterr().out.strip()
    assert line.startswith("[security] ") and json.loads(line[len("[security] "):])["event"] == "login_failed"


def test_event_never_breaks_the_request(monkeypatch, capsys):
    def boom(rec):
        raise OSError("disk full")
    monkeypatch.setattr(security_log, "_sinks", [boom])
    security_log.event("signup")                   # 터지지 않는다
    assert "기록 실패" in capsys.readouterr().err


def test_daily_files_one_file_per_day_and_forget_after_30_days(tmp_path):
    day = [date(2026, 12, 1)]
    files = security_log.DailyFiles(tmp_path, today=lambda: day[0])
    (tmp_path / "security-2026-10-31.log").write_text("old\n")       # 31일 전 → 지운다
    (tmp_path / "security-2026-11-01.log").write_text("keep\n")      # 30일 전 → 남긴다
    (tmp_path / "notes.txt").write_text("남의 파일")
    files.write('{"a":1}')
    files.write('{"a":2}')
    assert not (tmp_path / "security-2026-10-31.log").exists()
    assert (tmp_path / "security-2026-11-01.log").exists() and (tmp_path / "notes.txt").exists()
    assert (tmp_path / "security-2026-12-01.log").read_text().splitlines() == ['{"a":1}', '{"a":2}']
    day[0] += timedelta(days=1)                    # 날이 바뀌면 새 파일 · 다시 정리
    files.write('{"a":3}')
    assert (tmp_path / "security-2026-12-02.log").read_text() == '{"a":3}\n'
    assert not (tmp_path / "security-2026-11-01.log").exists()


# ── log_report ────────────────────────────────────────────────────────────
def _caddy(ts, ip, uri, status=200, ua="Mozilla/5.0 (iPhone)"):
    return json.dumps({"level": "info", "ts": ts, "msg": "handled request",
                       "request": {"client_ip": ip, "remote_ip": ip, "method": "GET", "uri": uri,
                                   "headers": {"User-Agent": [ua]}},
                       "duration": 0.01, "size": 10, "status": status})


@pytest.mark.parametrize("ua,bot", [
    ("Mozilla/5.0 (Windows NT 10.0) Chrome/130", False),
    ("python-requests/2.32", True), ("Googlebot/2.1", True), ("curl/8.0", True), ("", True),
])
def test_is_bot(ua, bot):
    assert log_report.is_bot(ua) is bot


def test_report_reads_plain_and_gzip_and_ranks_crawlers(tmp_path, capsys):
    now = 2_000_000_000
    lines = [_caddy(now - 10, "1.1.1.1", f"/api/history?item={i}", ua="python-requests/2.32") for i in range(30)]
    lines += [_caddy(now - 10, "2.2.2.2", "/"), _caddy(now - 10, "3.3.3.3", "/wp-login.php", 404, "zgrab")]
    lines += [_caddy(now - 3 * 86400, "4.4.4.4", "/")]                  # 기간 밖
    (tmp_path / "access.log").write_text("\n".join(lines[:20]) + "\n깨진 줄\n", encoding="utf-8")
    with gzip.open(tmp_path / "access-2026-12-10T00-00-00.000.log.gz", "wt", encoding="utf-8") as f:
        f.write("\n".join(lines[20:]) + "\n")

    rows = log_report.read_access(tmp_path, now - 86400)
    assert len(rows) == 32 and "4.4.4.4" not in {r["ip"] for r in rows}
    out = "\n".join(log_report.summarize_access(rows))
    assert "요청 32건 · IP 3개" in out
    top = [ln for ln in out.splitlines() if "1.1.1.1" in ln][0]
    assert "30" in top and "🤖" in top and "python-requests" in top
    assert "/wp-login.php" in out                          # 404 훑기

    detail = "\n".join(log_report.detail_ip(rows, "1.1.1.1"))
    assert "요청 30건" in detail and "GET /api/history" in detail   # 쿼리는 떼고 묶는다


def test_report_security_summary_and_main(tmp_path, capsys, monkeypatch):
    sec = tmp_path / "sec"
    sec.mkdir()
    recent = (log_report.datetime.now(log_report.KST)).isoformat(timespec="seconds")
    evs = [{"ts": recent, "event": "login_failed", "ip": "5.5.5.5"}] * 3 + \
          [{"ts": recent, "event": "login_blocked", "ip": "5.5.5.5"}, {"ts": recent, "event": "signup", "ip": "6.6.6.6"},
           {"ts": "2020-01-01T00:00:00+09:00", "event": "login_failed", "ip": "7.7.7.7"}]
    (sec / "security-2026-12-11.log").write_text("\n".join(json.dumps(e) for e in evs), encoding="utf-8")

    log_report.main(["--access", str(tmp_path / "없음"), "--security", str(sec)])
    out = capsys.readouterr().out
    assert "login_failed 3" in out and "signup 1" in out and "7.7.7.7" not in out
    assert "5.5.5.5" in out and "login_blocked 1" in out
    assert "폴더가 없다" in out
