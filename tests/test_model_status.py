"""예측 모델 상태 (backend/model_status.py) — /api/health 의 status · model. DB 없이 판단 규칙만."""

from datetime import date

from backend import app as app_module

model_status = app_module.model_status   # 앱이 쓰는 바로 그 모듈 객체

TODAY = date(2026, 11, 19)


def _row(base=date(2026, 11, 18), price=date(2026, 11, 18), model="lgbm",
         version="lgbm-retail-20261115-0300", has_lgbm=True):
    return {"market": "소매", "price_date": price, "base_date": base, "model": model, "version": version,
            "has_lgbm": has_lgbm}


def test_ok_when_forecast_follows_prices():
    s = model_status.evaluate(_row(), TODAY)
    assert s["problems"] == []
    assert s["forecast_age_days"] == 1 and s["base_date"] == "2026-11-18"
    assert s["name"] == "LightGBM · 11월 15일 학습"


def test_blend_is_fine_before_any_lgbm_passed():
    """게이트를 넘은 LightGBM 이 한 번도 없으면 blend 가 정상이다."""
    assert model_status.evaluate(_row(model="blend", version="blend-1", has_lgbm=False), TODAY)["problems"] == []


def test_blend_while_lgbm_deployed_is_degraded():
    p = model_status.evaluate(_row(model="blend", version="blend-1", has_lgbm=True), TODAY)["problems"]
    assert len(p) == 1 and "blend" in p[0]


def test_forecast_behind_prices():
    p = model_status.evaluate(_row(base=date(2026, 11, 17)), TODAY)["problems"]
    assert len(p) == 1 and "따라오지 못함" in p[0]


def test_forecast_too_old():
    """주말(금 → 월 = 3일)은 괜찮고, 그보다 오래되면 멈춤."""
    assert model_status.evaluate(_row(base=date(2026, 11, 16), price=date(2026, 11, 16)), TODAY)["problems"] == []
    p = model_status.evaluate(_row(base=date(2026, 11, 15), price=date(2026, 11, 15)), TODAY)["problems"]
    assert len(p) == 1 and "4일째" in p[0]


def test_no_forecast():
    s = model_status.evaluate({}, TODAY)
    assert s["problems"] == ["예측이 없음"] and s["model"] is None and s["forecast_age_days"] is None


def test_status_combines_markets_and_caches(monkeypatch):
    calls = []

    def fake(sql, params=None):
        calls.append(sql)
        return [_row(), {**_row(model="blend", version="blend-1"), "market": "도매"}]
    monkeypatch.setattr(model_status.db, "_query", fake)
    monkeypatch.setattr(model_status.config, "now_kst", lambda: __import__("datetime").datetime(2026, 11, 19, 9))
    model_status.clear_cache()
    s = model_status.status()
    assert s["status"] == "degraded"
    assert s["model"]["retail"]["problems"] == [] and s["model"]["wholesale"]["problems"]
    model_status.status()
    assert len(calls) == 1                      # 두 번째는 캐시
    model_status.clear_cache()


def test_status_survives_read_error(monkeypatch):
    """모델 상태를 못 읽어도(마이그레이션 전 DB 등) 예외 없이 degraded — /api/health 는 200 을 유지한다."""
    def down(*a, **k):
        raise RuntimeError("no table")
    monkeypatch.setattr(model_status.db, "_query", down)
    model_status.clear_cache()
    s = model_status.status()
    assert s["status"] == "degraded" and s["model"] is None and "RuntimeError" in s["error"]


def test_metrics_cache_refreshes_right_after_boot(monkeypatch):
    """막 켠 기계(time.monotonic() < 60)에서도 비운 캐시는 다시 읽는다 — CI 가상머신에서 지표가 비던 버그."""
    mm = app_module.model_metrics
    calls = []
    monkeypatch.setattr(mm.time, "monotonic", lambda: 5.0)
    monkeypatch.setattr(mm, "_families", lambda: calls.append(1) or ["fam"])
    mm.clear_cache()
    assert list(mm.ModelCollector().collect()) == ["fam"] and calls == [1]
    mm.clear_cache()
