"""앱 준비(docs/앱_계획.md 2단계)를 실제 PostgreSQL 로 — 회원 탈퇴 · 로그인 시도 제한 · Bearer 토큰 · /api/app/v1.

/api/app/v1 의 응답 필드는 여기 적은 집합으로 **고정**한다. 앱은 옛 버전이 오래 남으므로
필드를 빼거나 이름을 바꾸면 이 시험이 깨져야 한다 (더하는 것은 괜찮다 — 그때 여기에도 더한다).
"""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from backend import app as app_module
from tests.conftest import add_price
from tests.test_pg_backend import _series

auth = app_module.auth
ACCT = {"login_id": "app_user", "password": "test-pass-1234", "nickname": "앱사용자"}


@pytest.fixture
def client(pg_db):
    return TestClient(app_module.app)


def _count(conn, table, user_no=None):
    if user_no is None:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE USER_NO = %s", (user_no,)).fetchone()[0]


def _app_login(client, acct=ACCT, signup=True):
    path = "/api/app/v1/auth/signup" if signup else "/api/app/v1/auth/login"
    body = acct if signup else {k: acct[k] for k in ("login_id", "password")}
    r = client.post(path, json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ── 회원 탈퇴 ─────────────────────────────────────────────────────────────
def test_delete_account_removes_everything_of_that_user_only(client, pg_db):
    _series(pg_db)
    other = TestClient(app_module.app)
    other.post("/api/auth/signup", json={**ACCT, "login_id": "other_user"})
    other.post("/api/cart", json={"item_code": "211", "kind_code": "01"})

    client.post("/api/auth/signup", json=ACCT)
    me = client.get("/api/auth/me").json()["user"]["user_no"]
    client.post("/api/cart", json={"item_code": "211", "kind_code": "01"})
    client.post("/api/keys", json={"name": "노트북"})
    pg_db.execute("""INSERT INTO TBL_API_USAGE_DAILY (USAGE_DATE, KEY_NO, ENDPOINT, STATUS_CLASS, CALLS)
                     SELECT CURRENT_DATE, KEY_NO, '/items', '2xx', 3 FROM TBL_API_KEY WHERE USER_NO = %s""", (me,))
    pg_db.execute("""INSERT INTO TBL_PUSH_DEVICE (USER_NO, PUSH_TOKEN, PLATFORM) VALUES (%s, 'tok-0123456789', 'android')""",
                  (me,))
    pg_db.execute("INSERT INTO TBL_ALERT_SETTING (USER_NO, CHEAP_PCT) VALUES (%s, 20)", (me,))
    for t in ["TBL_USER_SESSION", "TBL_CART_ITEM", "TBL_API_KEY", "TBL_PUSH_DEVICE", "TBL_ALERT_SETTING"]:
        assert _count(pg_db, t, me) == 1, t

    # 비밀번호가 틀리면 403 (401 이 아니다 — 로그인은 그대로) · 아무것도 안 지워진다
    r = client.request("DELETE", "/api/auth/me", json={"password": "wrong-pass"})
    assert r.status_code == 403
    assert client.get("/api/auth/me").json()["user"]["user_no"] == me

    r = client.request("DELETE", "/api/auth/me", json={"password": ACCT["password"]})
    assert r.status_code == 200
    assert client.get("/api/auth/me").json()["user"] is None          # 쿠키도 지워졌다
    assert _count(pg_db, "TBL_USER", me) == 0
    for t in ["TBL_USER_SESSION", "TBL_CART_ITEM", "TBL_API_KEY", "TBL_PUSH_DEVICE", "TBL_ALERT_SETTING"]:
        assert _count(pg_db, t, me) == 0, t
    assert _count(pg_db, "TBL_API_USAGE_DAILY") == 0

    # 다른 회원 것은 그대로
    assert other.get("/api/cart").json()["count"] == 1
    # 같은 아이디로 다시 가입할 수 있다
    assert client.post("/api/auth/signup", json=ACCT).status_code == 200


def test_every_table_pointing_at_user_cascades(pg_db):
    """TBL_USER 를 가리키는 외래키가 모두 ON DELETE CASCADE — 새 표를 더하면서 빠뜨리면 탈퇴가 실패한다."""
    rows = pg_db.execute("""
        SELECT c.conrelid::regclass::text, c.confdeltype
        FROM   pg_constraint c
        WHERE  c.contype = 'f' AND c.confrelid = 'tbl_user'::regclass
    """).fetchall()
    assert rows and all(d == "c" for _, d in rows), rows


# ── 로그인 시도 제한 ─────────────────────────────────────────────────────
def test_login_is_locked_after_repeated_failures(client, pg_db):
    client.post("/api/auth/signup", json=ACCT)
    client.post("/api/auth/logout")
    bad = {"login_id": ACCT["login_id"], "password": "wrong-pass"}
    for _ in range(auth.guard.ID_FAILS):
        assert client.post("/api/auth/login", json=bad).status_code == 401
    r = client.post("/api/auth/login", json={**bad, "password": ACCT["password"]})
    assert r.status_code == 429                         # 맞는 비밀번호여도 잠긴 동안은 안 된다
    assert int(r.headers["Retry-After"]) > 0 and "분 뒤" in r.json()["detail"]
    # 앱 로그인도 같은 잠금을 본다
    assert client.post("/api/app/v1/auth/login", json={**bad, "password": ACCT["password"]}).status_code == 429
    auth.guard.reset()
    assert client.post("/api/auth/login", json={**bad, "password": ACCT["password"]}).status_code == 200


def test_delete_account_password_is_also_limited(client, pg_db):
    client.post("/api/auth/signup", json=ACCT)
    for _ in range(auth.guard.ID_FAILS):
        assert client.request("DELETE", "/api/auth/me", json={"password": "wrong"}).status_code == 403
    assert client.request("DELETE", "/api/auth/me", json={"password": ACCT["password"]}).status_code == 429
    assert _count(pg_db, "TBL_USER") == 1


# ── Bearer 토큰 ───────────────────────────────────────────────────────────
def test_app_login_gives_bearer_token_that_works_everywhere(client, pg_db):
    s = _app_login(client)
    assert set(s) == {"token", "token_type", "expires_in_days", "user"}
    assert s["token_type"] == "bearer" and s["expires_in_days"] == auth.APP_SESSION_DAYS
    assert set(s["user"]) == {"user_no", "login_id", "nickname"}
    assert auth.COOKIE_NAME not in client.cookies                           # 앱 경로는 쿠키를 굽지 않는다
    days = pg_db.execute("SELECT EXTRACT(DAY FROM EXPIRES_AT - now()) FROM TBL_USER_SESSION").fetchone()[0]
    assert auth.APP_SESSION_DAYS - 1 <= days <= auth.APP_SESSION_DAYS

    bare = TestClient(app_module.app)                   # 쿠키 없는 손님
    h = {"Authorization": f"Bearer {s['token']}"}
    assert bare.get("/api/app/v1/auth/me", headers=h).json()["user"]["login_id"] == ACCT["login_id"]
    assert bare.get("/api/auth/me", headers=h).json()["user"]["login_id"] == ACCT["login_id"]   # 웹 경로도 읽는다
    assert bare.get("/api/app/v1/auth/me", headers={"Authorization": "Bearer wrong"}).status_code == 401

    assert bare.post("/api/app/v1/auth/logout", headers=h).status_code == 200
    assert bare.get("/api/app/v1/auth/me", headers=h).status_code == 401       # 서버에서 바로 끊긴다


def test_app_signup_errors_match_web(client, pg_db):
    _app_login(client)
    assert client.post("/api/app/v1/auth/signup", json=ACCT).status_code == 409
    assert client.post("/api/app/v1/auth/signup", json={**ACCT, "login_id": "x"}).status_code == 400


def test_app_delete_account(client, pg_db):
    s = _app_login(client)
    h = {"Authorization": f"Bearer {s['token']}"}
    bare = TestClient(app_module.app)
    assert bare.request("DELETE", "/api/app/v1/auth/me", headers=h, json={"password": "nope"}).status_code == 403
    assert bare.request("DELETE", "/api/app/v1/auth/me", headers=h,
                        json={"password": ACCT["password"]}).status_code == 200
    assert _count(pg_db, "TBL_USER") == 0
    assert bare.get("/api/app/v1/auth/me", headers=h).status_code == 401


# ── 시세 (모양 고정) ─────────────────────────────────────────────────────
BRIEF_KEYS = {"item_code", "kind_code", "rank_name", "item_name", "kind_name", "category", "unit",
              "date", "price", "prev_date", "prev_price", "change_pct", "change_7d", "week_price",
              "change_30d", "month_price", "normal", "year_ago", "fc_7d", "fc_7d_date", "spark"}


def test_app_briefing_and_products_shape(client, pg_db):
    last = _series(pg_db)
    pg_db.execute("""INSERT INTO TBL_FETCH_LOG (SURVEY_DATE, MARKET_TYPE, STATUS, ROWS_UPSERTED)
                     VALUES (%s, '소매', 'OK', 1)""", (last,))
    b = client.get("/api/app/v1/briefing").json()
    assert set(b) == {"market", "date", "updated_at", "count", "up_count", "down_count", "flat_count", "items"}
    assert b["market"] == "retail" and b["date"] == last.isoformat() and b["updated_at"]
    (it,) = b["items"]
    assert set(it) == BRIEF_KEYS
    assert it["price"] == 1390.0 and it["normal"] == 2000.0 and len(it["spark"]) == 40

    p = client.get("/api/app/v1/products").json()
    (item,) = p["items"]
    assert set(item) == {"item_code", "item_name", "category", "default_kind", "kinds"}
    assert set(item["kinds"][0]) == {"kind_code", "kind_name", "rank_name", "unit", "latest", "days_stale"}


def test_app_item_detail_has_chart_and_forecast(client, pg_db):
    last = _series(pg_db)
    for h, price in [(7, 1400), (14, 1450), (28, 1500)]:
        pg_db.execute("""INSERT INTO TBL_PRICE_FORECAST (BASE_DATE, MARKET_TYPE, ITEM_CODE, KIND_CODE, RANK_NAME, H,
                                TARGET_DATE, BASE_PRICE, PRICE, MODEL, MODEL_VERSION)
                         VALUES (%s, '소매', '211', '01', '상품', %s, %s, 1390, %s, 'lgbm', 'lgbm-retail-20261206-1500')""",
                      (last, h, last + timedelta(days=h), price))
    d = client.get("/api/app/v1/items/211/01?days=30").json()
    assert set(d) == {"market", "item_code", "kind_code", "rank_name", "item_name", "kind_name", "category",
                      "unit", "date", "price", "normal", "year_ago", "compares", "chart", "forecast"}
    assert set(d["compares"][0]) == {"target_offset", "label", "available", "date", "days_ago", "price",
                                     "change_pct"}
    assert set(d["chart"][0]) == {"date", "price", "normal"}
    f = d["forecast"]
    assert set(f) == {"base_date", "base_price", "model", "model_name", "trained_on", "points"}
    assert [p["h"] for p in f["points"]] == [7, 14, 28]
    assert set(f["points"][0]) == {"h", "target_date", "price", "change_pct"}
    assert f["trained_on"] == "2026-12-06"

    assert client.get("/api/app/v1/items/999/01").status_code == 404
    # 예측이 없는 품종은 points: [] (404 가 아니다)
    add_price(pg_db, last.isoformat(), item="212", kind="00", item_name="양배추", kind_name="양배추(1포기)")
    assert client.get("/api/app/v1/items/212/00").json()["forecast"]["points"] == []


# ── 장바구니 · 기기 · 알림 설정 ─────────────────────────────────────────
def test_app_cart_with_bearer(client, pg_db):
    _series(pg_db)
    h = {"Authorization": f"Bearer {_app_login(client)['token']}"}
    c = TestClient(app_module.app)
    r = c.post("/api/app/v1/cart", headers=h, json={"item_code": "211", "kind_code": "01", "qty": 2}).json()
    assert set(r) == {"count", "items"}
    (line,) = r["items"]
    assert set(line) == {"cart_no", "item_code", "kind_code", "rank_name", "qty", "item_name", "kind_name",
                         "category", "unit", "date", "price", "change_7d", "normal", "current"}
    no = line["cart_no"]
    assert c.patch(f"/api/app/v1/cart/{no}", headers=h, json={"qty": 5}).json()["items"][0]["qty"] == 5
    assert c.get("/api/app/v1/cart", headers=h).json()["count"] == 1
    assert c.delete(f"/api/app/v1/cart/{no}", headers=h).json()["count"] == 0
    c.post("/api/app/v1/cart", headers=h, json={"item_code": "211", "kind_code": "01"})
    assert c.delete("/api/app/v1/cart", headers=h).json()["count"] == 0


def test_devices_register_move_and_remove(client, pg_db):
    a = {"Authorization": f"Bearer {_app_login(client)['token']}", "X-App-Version": "1.0.0"}
    b = {"Authorization": f"Bearer {_app_login(client, {**ACCT, 'login_id': 'second'})['token']}"}
    c = TestClient(app_module.app)
    dev = {"token": "fcm-token-0123456789", "platform": "android"}
    assert c.put("/api/app/v1/devices", headers=a, json=dev).status_code == 200
    assert c.put("/api/app/v1/devices", headers=a, json=dev).status_code == 200      # 두 번 불러도 한 줄
    row = pg_db.execute("SELECT USER_NO, APP_VERSION FROM TBL_PUSH_DEVICE").fetchall()
    assert len(row) == 1 and row[0][1] == "1.0.0"
    assert c.put("/api/app/v1/devices", headers=a, json={**dev, "platform": "symbian"}).status_code == 422

    # 같은 휴대폰에 다른 회원이 로그인하면 그 회원으로 옮겨 간다
    c.put("/api/app/v1/devices", headers=b, json=dev)
    second = pg_db.execute("SELECT USER_NO FROM TBL_USER WHERE LOGIN_ID = 'second'").fetchone()[0]
    assert pg_db.execute("SELECT USER_NO FROM TBL_PUSH_DEVICE").fetchone()[0] == second
    # 남의 기기는 지우지 못한다
    c.request("DELETE", "/api/app/v1/devices", headers=a, json={"token": dev["token"]})
    assert _count(pg_db, "TBL_PUSH_DEVICE") == 1
    c.request("DELETE", "/api/app/v1/devices", headers=b, json={"token": dev["token"]})
    assert _count(pg_db, "TBL_PUSH_DEVICE") == 0


def test_alert_settings_default_and_update(client, pg_db):
    h = {"Authorization": f"Bearer {_app_login(client)['token']}"}
    c = TestClient(app_module.app)
    assert c.get("/api/app/v1/alerts", headers=h).json() == {"enabled": True, "cheap_pct": 10}
    assert c.put("/api/app/v1/alerts", headers=h, json={"enabled": False, "cheap_pct": 25}).status_code == 200
    assert c.get("/api/app/v1/alerts", headers=h).json() == {"enabled": False, "cheap_pct": 25}
    assert c.put("/api/app/v1/alerts", headers=h, json={"enabled": True, "cheap_pct": 90}).status_code == 422


# ── 보안 기록 (backend/security_log.py) ──────────────────────────────────
@pytest.fixture
def sec_events(monkeypatch):
    got = []
    monkeypatch.setattr(app_module.auth.security_log, "_sinks", [got.append])
    monkeypatch.setattr(app_module.auth.security_log, "_files", None)
    return got


def test_security_log_records_auth_events_without_secrets(client, pg_db, sec_events):
    s = _app_login(client)                                         # 앱 가입
    user_no = s["user"]["user_no"]
    client.post("/api/auth/login", json={"login_id": "nobody_here", "password": "pw-secret-1"})
    for _ in range(auth.guard.ID_FAILS):
        client.post("/api/auth/login", json={"login_id": ACCT["login_id"], "password": "pw-secret-2"})
    assert client.post("/api/auth/login", json={"login_id": ACCT["login_id"],
                                                "password": ACCT["password"]}).status_code == 429
    auth.guard.reset()
    assert client.post("/api/auth/login", json={"login_id": ACCT["login_id"],
                                                "password": ACCT["password"]}).status_code == 200
    assert client.request("DELETE", "/api/auth/me", json={"password": ACCT["password"]}).status_code == 200
    client.get("/api/v1/items", headers={"X-API-Key": "nsk_not-a-real-key"})

    names = [e["event"] for e in sec_events]
    assert names == ["signup", "login_failed"] + ["login_failed"] * auth.guard.ID_FAILS + \
        ["login_blocked", "login_ok", "login_ok", "account_deleted", "api_key_invalid"]
    unknown, known = sec_events[1], sec_events[2]
    assert unknown["known_id"] is False and unknown["user_no"] is None    # 없는 아이디는 남기지 않는다
    assert known["known_id"] is True and known["user_no"] == user_no
    assert sec_events[-3]["purpose"] == "delete" and sec_events[-2]["user_no"] == user_no
    assert all(e["ip"] == "testclient" for e in sec_events)
    dump = json.dumps(sec_events, ensure_ascii=False)
    for secret in ("nobody_here", "pw-secret", ACCT["password"], s["token"], "nsk_not-a-real-key"):
        assert secret not in dump
