"""로그인 시도 제한(auth.LoginGuard) · 토큰 읽기 · 앱 버전 비교 — DB 없이."""

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from backend import app as app_module

auth = app_module.auth
app_api = app_module.app_api


class Clock:
    def __init__(self):
        self.t = 0.0          # 막 켠 기계처럼 0 에서 시작한다 (model_metrics 캐시 버그와 같은 함정)

    def __call__(self):
        return self.t


@pytest.fixture
def guard():
    clock = Clock()
    return auth.LoginGuard(clock=clock), clock


def test_id_locks_after_consecutive_failures_then_unlocks(guard):
    g, clock = guard
    for _ in range(g.ID_FAILS - 1):
        g.failed("kim", "1.1.1.1")
    g.check("kim", "1.1.1.1")                               # 4번까지는 괜찮다
    g.failed("kim", "1.1.1.1")
    with pytest.raises(auth.TooManyAttempts) as e:
        g.check("kim", "2.2.2.2")                           # IP 를 바꿔도 그 아이디는 막힌다
    assert e.value.retry_after == g.ID_LOCK
    g.check("lee", "2.2.2.2")                               # 다른 아이디는 괜찮다
    clock.t += g.ID_LOCK
    g.check("kim", "1.1.1.1")                               # 시간이 지나면 풀린다


def test_success_resets_id_but_not_ip(guard):
    g, clock = guard
    for _ in range(g.ID_FAILS - 1):
        g.failed("kim", "1.1.1.1")
    g.succeeded("kim")
    for _ in range(g.ID_FAILS - 1):
        g.failed("kim", "1.1.1.1")
    g.check("kim", "1.1.1.1")                               # 맞힌 뒤로 다시 센다
    assert g._ips["1.1.1.1"][0] == 2 * (g.ID_FAILS - 1)     # IP 쪽은 그대로 쌓인다


def test_ip_locks_when_spraying_many_ids(guard):
    g, clock = guard
    for i in range(g.IP_FAILS):
        g.failed(f"user{i}", "9.9.9.9")
    with pytest.raises(auth.TooManyAttempts):
        g.check("someone_new", "9.9.9.9")
    g.check("someone_new", "8.8.8.8")
    clock.t += g.IP_WINDOW
    g.check("someone_new", "9.9.9.9")


def test_old_failures_are_forgotten(guard):
    g, clock = guard
    for _ in range(g.ID_FAILS - 1):
        g.failed("kim", "1.1.1.1")
    clock.t += g.ID_LOCK
    g.failed("kim", "1.1.1.1")
    g.check("kim", "1.1.1.1")                               # 오래전 4번 + 지금 1번 ≠ 연속 5번


def test_prune_keeps_memory_bounded(guard):
    g, clock = guard
    g.MAX_KEYS = 10
    for i in range(10):
        g.failed(f"u{i}", f"ip{i}")
    clock.t += g.IP_WINDOW
    g.failed("new", "newip")
    assert set(g._ids) == {"new"} and set(g._ips) == {"newip"}


def _request(headers=(), cookie=None):
    raw = [(k.lower().encode(), v.encode()) for k, v in headers]
    if cookie:
        raw.append((b"cookie", f"{auth.COOKIE_NAME}={cookie}".encode()))
    return Request({"type": "http", "headers": raw})


def test_request_token_prefers_bearer_header():
    assert auth.request_token(_request([("Authorization", "Bearer abc")], cookie="ck")) == "abc"
    assert auth.request_token(_request([("Authorization", "bearer  abc ")])) == "abc"
    assert auth.request_token(_request(cookie="ck")) == "ck"
    assert auth.request_token(_request([("Authorization", "Basic xyz")], cookie="ck")) == "ck"
    assert auth.request_token(_request([("Authorization", "Bearer ")])) is None


@pytest.mark.parametrize("v, want", [
    ("1.2.3", (1, 2, 3)), ("1.2", (1, 2, 0)), ("2", (2, 0, 0)), ("1.0.0+15", (1, 0, 0)),
    ("abc", None), ("1.2.3.4", None), ("", None), ("1.-1.0", None),
])
def test_parse_version(v, want):
    assert app_api.parse_version(v) == want


def test_app_version_check(monkeypatch):
    monkeypatch.setattr(app_module.config, "MIN_APP_VERSION", "1.2.0")
    app_api.check_app_version("1.2.0")
    app_api.check_app_version("1.10.0")                    # 문자열이 아니라 숫자로 비교
    app_api.check_app_version(None)                        # 헤더 없음 (curl · 시험)
    app_api.check_app_version("이상한값")
    with pytest.raises(HTTPException) as e:
        app_api.check_app_version("1.1.9")
    assert e.value.status_code == 426 and e.value.headers["X-Min-App-Version"] == "1.2.0"


def test_finished_records_are_forgotten_within_minutes(guard):
    g, clock = guard
    g.failed("kim", "1.1.1.1")
    clock.t += g.IP_WINDOW + g.PRUNE_EVERY
    g.check("lee", "2.2.2.2")                               # 로그인 시도 한 번이면 정리가 돈다
    assert g._ids == {} and g._ips == {}
