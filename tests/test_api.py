"""backend/app.py — API 라우트가 올바르게 응답하는지.

CI(GitHub 서버)에서는 이 PC 의 Oracle 에 접속할 수 없다. 그래서 DB 를 부르는 함수
(db.get_meta 등)를 '정해진 값을 돌려주는 가짜 함수' 로 바꿔 끼우고, API 가 그 값을
받아 올바른 주소 · 상태 코드 · 모양으로 내보내는지만 본다.
실제 DB 와 함께 하는 확인은 로컬에서 서버를 띄워 한다.
"""

import pytest
from fastapi.testclient import TestClient

from backend import app as app_module

db = app_module.db   # app.py 가 쓰는 바로 그 db 모듈 (여기를 바꿔 끼워야 API 에 반영된다)

PRODUCTS = [
    {"item_code": "211", "item_name": "배추", "category": "채소류", "default_kind": "01",
     "kinds": [{"kind_code": "01", "kind_name": "가을(1포기)", "rank_name": "상품"}]},
]


@pytest.fixture
def calls(monkeypatch):
    """DB 함수를 가짜로 바꾸고, 어떤 시장(market)으로 불렸는지 기록한다."""
    log = []

    def fake(name, result):
        def _f(*args, **kwargs):
            log.append((name, args, kwargs))
            return result(*args, **kwargs) if callable(result) else result
        monkeypatch.setattr(db, name, _f)

    fake("get_meta", lambda market: {"market": market, "latest": "2026-11-17", "rows": 10})
    fake("list_products", PRODUCTS)
    fake("get_briefing", lambda market: {"market": market, "count": 0, "items": []})
    fake("get_detail", lambda item, kind, rank, chart_days, market:
         {"item_code": item, "kind_code": kind, "market": market, "price": 3980.0}
         if item == "211" else None)
    # 로그인 쿠키가 없으면 DB 를 안 보지만, 혹시 보더라도 접속하지 않게 막아 둔다
    monkeypatch.setattr(db, "_init_pool", lambda: pytest.fail("시험 중에 실제 DB 에 접속하려 했다"))
    # /metrics 의 예측 모델 지표는 DB 를 읽는다 — 여기서는 끄고, 따로 test_pg_model_metrics 가 실제 DB 로 본다
    monkeypatch.setattr(app_module.model_metrics, "_families", lambda: [])
    app_module.model_metrics.clear_cache()
    return log


@pytest.fixture
def client(calls):
    # `with TestClient(...)` 로 열지 않는다 — 그러면 lifespan 이 돌며 DB 풀을 만들려 한다.
    return TestClient(app_module.app)


def test_meta_default_is_retail(client, calls):
    r = client.get("/api/meta")
    assert r.status_code == 200
    assert r.json()["market"] == "소매"


def test_meta_wholesale(client):
    assert client.get("/api/meta?market=wholesale").json()["market"] == "도매"


def test_unknown_market_is_rejected(client):
    assert client.get("/api/meta?market=foo").status_code == 422


def test_products_and_briefing(client):
    assert client.get("/api/products").status_code == 200
    r = client.get("/api/briefing")
    assert r.status_code == 200 and r.json()["items"] == []


def test_detail_uses_default_kind_when_kind_missing(client):
    r = client.get("/api/detail?item=211")
    assert r.status_code == 200
    assert r.json()["kind_code"] == "01"     # PRODUCTS 의 default_kind


def test_detail_unknown_item_is_404(client):
    assert client.get("/api/detail?item=0000").status_code == 404
    assert client.get("/api/detail?item=0000&kind=00").status_code == 404


def test_detail_requires_item(client):
    assert client.get("/api/detail").status_code == 422


def test_cart_needs_login(client):
    assert client.get("/api/cart").status_code == 401


def test_me_without_login_is_null(client):
    r = client.get("/api/auth/me")
    assert r.status_code == 200


def test_frontend_files_are_served(client):
    """화면 파일은 frontend/ 에 있지만 주소는 /static/... 이다 (폴더를 옮겨도 주소는 그대로)."""
    r = client.get("/")
    assert r.status_code == 200 and "<html" in r.text.lower()
    for path in ["/static/auth.js", "/static/cart.js", "/static/auth.css", "/static/cart.css",
                 "/static/logo.png", "/static/favicon.png", "/static/developers.js"]:
        assert client.get(path).status_code == 200, path
    r = client.get("/developers")
    assert r.status_code == 200 and "/static/developers.js" in r.text and "/static/auth.js" in r.text


def test_service_worker_served_from_root_with_version(client):
    """서비스 워커는 루트(/sw.js)에서 — 그래야 사이트 전체를 다룬다. 버전이 들어가야 배포 때 옛 캐시를 지운다."""
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/javascript")
    assert r.headers["cache-control"] == "no-cache"
    assert "__VERSION__" not in r.text and f"const VERSION = '{app_module.config.APP_VERSION}'" in r.text


def test_manifest_and_icons_served(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    for icon in r.json()["icons"]:
        assert client.get(icon["src"]).status_code == 200, icon["src"]
    for path in ["/static/pwa.js", "/static/pwa.css", "/static/icons/apple-touch-icon.png"]:
        assert client.get(path).status_code == 200, path
    html = client.get("/").text
    assert 'rel="manifest" href="/manifest.webmanifest"' in html and "/static/pwa.js" in html


def test_health_ok(client, monkeypatch):
    monkeypatch.setattr(db, "_query", lambda *a, **k: [{"ok": 1}])
    monkeypatch.setattr(app_module.model_status, "status", lambda: {"status": "ok", "model": {}})
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["version"]
    assert r.json()["status"] == "ok" and "model" in r.json()


def test_health_200_when_model_degraded(client, monkeypatch):
    """모델에 문제가 있어도 DB 가 살아 있으면 200 — 컨테이너 healthcheck · 배포 확인이 모델 때문에 실패하지 않게."""
    monkeypatch.setattr(db, "_query", lambda *a, **k: [{"ok": 1}])
    monkeypatch.setattr(app_module.model_status, "status",
                        lambda: {"status": "degraded", "model": {"retail": {"problems": ["예측이 없음"]}}})
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["status"] == "degraded"


def test_health_503_when_db_down(client, monkeypatch):
    """서버만 떠 있고 DB 를 못 보면 '정상' 이 아니다 — 배포 확인 · 컨테이너 healthcheck 가 이걸 본다."""
    def down(*a, **k):
        raise ConnectionError("db down")
    monkeypatch.setattr(db, "_query", down)
    assert client.get("/api/health").status_code == 503


# ── 운영 지표 (/metrics) ────────────────────────────────────────────────
# 서버의 prometheus 가 web:8000/metrics 를 긁는다. 바깥에서는 caddy 가 막는다 (test_repo_files.py).

def _metric_lines(client, name):
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    return [line for line in r.text.splitlines() if line.startswith(name + "{")]


def test_metrics_counts_requests_by_route_and_status(client):
    client.get("/api/meta")
    client.get("/api/cart")                      # 로그인 없음 → 401
    lines = _metric_lines(client, "http_requests_total")
    assert any('handler="/api/meta"' in s and 'status="200"' in s for s in lines), lines
    # 상태 코드를 2xx/4xx 로 묶지 않고 그대로 센다
    assert any('handler="/api/cart"' in s and 'status="401"' in s for s in lines), lines


def test_metrics_has_latency_histogram(client):
    client.get("/api/meta")
    # 대시보드의 p95 지연이 쓰는 히스토그램 (버킷이 촘촘한 것)
    assert _metric_lines(client, "http_request_duration_highr_seconds_bucket")
    assert _metric_lines(client, "http_request_duration_seconds_bucket")


def test_metrics_groups_unknown_paths(client):
    """없는 주소는 handler="none" 하나로 모은다 — 스캐너가 지표 종류를 끝없이 늘리지 못하게."""
    client.get("/wp-login.php")
    client.get("/no/such/path/12345")
    lines = _metric_lines(client, "http_requests_total")
    assert not any("wp-login" in s or "12345" in s for s in lines), lines
    assert any('handler="none"' in s and 'status="404"' in s for s in lines), lines


def test_metrics_skips_health_and_itself(client, monkeypatch):
    """healthcheck(10초마다)와 prometheus 의 긁기는 방문자 요청 수에 넣지 않는다."""
    monkeypatch.setattr(db, "_query", lambda *a, **k: [{"ok": 1}])
    client.get("/api/health")
    client.get("/metrics")
    lines = _metric_lines(client, "http_requests_total")
    assert not any('handler="/api/health"' in s or 'handler="/metrics"' in s for s in lines), lines


def test_privacy_page_served(client):
    r = client.get("/privacy")
    assert r.status_code == 200 and "개인정보처리방침" in r.text
    # 모으는 것 · 보관 · 탈퇴 방법 · 문의처가 빠지지 않게
    for word in ["모으는 정보", "보관 기간", "회원 탈퇴", "문의처", "30일"]:
        assert word in r.text, word


def test_delete_account_needs_login(client):
    assert client.request("DELETE", "/api/auth/me", json={"password": "x"}).status_code == 401


def test_app_config_skips_version_check(client, monkeypatch):
    monkeypatch.setattr(app_module.config, "MIN_APP_VERSION", "2.0.0")
    monkeypatch.setattr(app_module.config, "LATEST_APP_VERSION", "2.1.0")
    r = client.get("/api/app/v1/config", headers={"X-App-Version": "1.0.0"})
    assert r.status_code == 200
    assert r.json() == {"api": "app/v1", "server_version": app_module.config.APP_VERSION,
                        "min_app_version": "2.0.0", "latest_app_version": "2.1.0"}


def test_old_app_gets_426(client, monkeypatch):
    monkeypatch.setattr(app_module.config, "MIN_APP_VERSION", "2.0.0")
    r = client.get("/api/app/v1/products", headers={"X-App-Version": "1.9.9"})
    assert r.status_code == 426 and r.headers["X-Min-App-Version"] == "2.0.0"
    assert client.get("/api/app/v1/products", headers={"X-App-Version": "2.0.0"}).status_code == 200


def test_app_products_shape_is_fixed(client):
    r = client.get("/api/app/v1/products?market=wholesale").json()
    assert r["market"] == "wholesale"
    (it,) = r["items"]
    assert set(it) == {"item_code", "item_name", "category", "default_kind", "kinds"}


def test_app_private_routes_need_login(client):
    device = {"token": "fcm-token-0123456789", "platform": "android"}
    for method, path, body in [("GET", "/api/app/v1/cart", None), ("GET", "/api/app/v1/auth/me", None),
                               ("GET", "/api/app/v1/alerts", None), ("PUT", "/api/app/v1/devices", device)]:
        assert client.request(method, path, json=body).status_code == 401, path
