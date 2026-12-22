"""collector/relay.py — PC 에서 받은 KAMIS 응답을 서버에서 다시 풀기. KAMIS · ssh 는 부르지 않는다."""

import time

import pytest
import requests

from collector import kamis, relay, upsert

DAY = "2026-12-21"
BODY = {"condition": [{"p_cert_key": "SECRET-KEY", "p_cert_id": "my-id"}],
        "data": {"error_code": "000", "item": [
            {"item_name": "배추", "item_code": "211", "kind_name": "가을", "kind_code": "01", "rank": "상품",
             "rank_code": "04", "unit": "1포기", "dpr1": "3,980"}]}}


def _error(code):
    e = requests.HTTPError(f"{code} for url: http://k?p_cert_key=SECRET-KEY")
    e.response = requests.Response()
    e.response.status_code = code
    return e


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


def test_fetch_collects_both_markets_and_masks_key(monkeypatch):
    monkeypatch.setattr(kamis, "call_api", lambda *a: BODY)
    data, missing = relay.fetch([DAY])
    assert len(data) == 12 and not missing
    assert "SECRET-KEY" not in str(data) and "my-id" not in str(data)


def test_fetch_stops_at_once_when_blocked(monkeypatch):
    """차단(406)이면 되풀이해 부르지 않는다."""
    calls = []

    def blocked(*a):
        calls.append(a)
        raise _error(406)

    monkeypatch.setattr(kamis, "call_api", blocked)
    with pytest.raises(SystemExit):
        relay.fetch([DAY])
    assert len(calls) == 1


def test_fetch_retries_then_reports_missing_without_key(monkeypatch, capsys):
    def flaky(cat, day, cls):
        if cat == "300" and cls == kamis.RETAIL:
            raise _error(500)
        return BODY

    monkeypatch.setattr(kamis, "call_api", flaky)
    data, missing = relay.fetch([DAY])
    assert len(data) == 11 and missing == [f"{DAY} 소매 300"]
    assert "SECRET-KEY" not in capsys.readouterr().out


def test_remote_code_replays_through_upsert(monkeypatch, capsys):
    """서버로 보내는 코드를 여기서 dry-run 으로 돌려 본다 — 진짜 upsert.main 이 받아 둔 응답을 쓴다."""
    data = {f"{DAY}|{cls}|{cat}": BODY for cls in kamis.MARKETS for cat in kamis.CATEGORIES}
    del data[f"{DAY}|01|300"]
    code = relay.build_code(data, DAY, 1, dry=True)
    monkeypatch.setattr(kamis, "call_api", kamis.call_api)          # 코드가 바꾼 것을 시험 뒤에 되돌린다
    monkeypatch.setattr("sys.argv", ["x"])
    exec(compile(code, "remote", "exec"), {})
    out = capsys.readouterr().out
    assert "받은 행 10" in out                                       # 12 - 못 받은 1 - 도매 축산물 1
    assert "PC 에서 받지 못한 부류" in out and "소매와 같은 값" in out


@pytest.mark.parametrize("dry, calls", [(True, 1), (False, 3)])
def test_main_runs_check_and_predict_only_when_writing(monkeypatch, dry, calls):
    seen = []
    monkeypatch.setattr(relay, "fetch", lambda days: ({"k": BODY}, []))
    monkeypatch.setattr(relay, "remote", lambda host, args, code="": seen.append(args) or 0)
    assert relay.main([DAY, "--ssh", "h"] + (["--dry-run"] if dry else [])) == 0
    assert len(seen) == calls


def test_main_sends_nothing_when_nothing_fetched(monkeypatch):
    monkeypatch.setattr(relay, "fetch", lambda days: ({}, ["x"]))
    monkeypatch.setattr(relay, "remote", lambda *a: pytest.fail("서버를 부르면 안 된다"))
    with pytest.raises(SystemExit):
        relay.main([DAY, "--ssh", "h"])


def test_default_days_match_server_window():
    assert upsert.target_days(DAY, 7)[-1] == "2026-12-15"
