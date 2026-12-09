"""예측 모델 상태 — /api/health 가 DB 와 함께 내보낸다.

웹은 모델 파일(collector 의 models 볼륨)을 보지 않는다. 대신 모델이 남긴 흔적을 DB 에서 읽는다.
  · TBL_PRICE_FORECAST — 가장 최근 예측을 낸 모델 · 버전 · 기준일
  · TBL_DAILY_PRICE    — 가장 최근 가격 조사일 (예측이 수집을 따라왔나)
  · TBL_MODEL_RUN      — 게이트를 넘은 LightGBM 이 있었나 (있는데 blend 로 예측 중이면 대신 예측 중)

시장마다 문제를 찾아 problems 에 적는다. 하나라도 있으면 status = "degraded".
DB 가 살아 있는 한 /api/health 는 200 이다 — 컨테이너 healthcheck · 배포 확인이 모델 때문에 실패하지 않게.
모델 상태는 응답을 읽는 사람(배포 요약 · 모니터링)이 따로 본다.

healthcheck 가 10초마다 부르므로 DB 는 CACHE_SECONDS 에 한 번만 읽는다.
"""

import time

import config
import db
import model_names

CACHE_SECONDS = 60
MAX_AGE_DAYS = 3        # 기준일이 오늘보다 이만큼 넘게 오래되면 '멈춤' (주말 + 하루 여유. 긴 연휴에는 휴장으로도 뜬다)

_SQL = """
SELECT m.market,
       p.d             AS price_date,
       f.base_date, f.model, f.version,
       EXISTS (SELECT 1 FROM TBL_MODEL_RUN r WHERE r.MARKET_TYPE = m.market AND r.PASSED) AS has_lgbm
FROM   (VALUES ('소매'), ('도매')) m(market)
LEFT   JOIN LATERAL (
         SELECT SURVEY_DATE AS d FROM TBL_DAILY_PRICE
         WHERE  MARKET_TYPE = m.market AND PRICE_TODAY > 0
         ORDER  BY SURVEY_DATE DESC LIMIT 1) p ON TRUE
LEFT   JOIN LATERAL (
         SELECT BASE_DATE AS base_date, MODEL AS model, MODEL_VERSION AS version FROM TBL_PRICE_FORECAST
         WHERE  MARKET_TYPE = m.market
         ORDER  BY BASE_DATE DESC, CREATED_AT DESC LIMIT 1) f ON TRUE
"""

_cache = {"at": None, "value": None}


def evaluate(r, today):
    """한 시장의 행 → 상태 dict. DB 없이 시험할 수 있게 계산만 한다."""
    problems = []
    price_date, base = r.get("price_date"), r.get("base_date")
    out = {"model": r.get("model"), "version": r.get("version"), "name": None,
           "base_date": base.isoformat() if base else None,
           "price_date": price_date.isoformat() if price_date else None,
           "forecast_age_days": (today - base).days if base else None}
    if base is None:
        problems.append("예측이 없음")
    else:
        out["name"] = model_names.describe(r["model"], r["version"])["label"]
        if price_date and base < price_date:
            problems.append(f"예측({base})이 최근 가격({price_date})을 따라오지 못함 — 수집 뒤 예측 실패")
        if out["forecast_age_days"] > MAX_AGE_DAYS:
            problems.append(f"예측이 {out['forecast_age_days']}일째 새로 나오지 않음")
        if r["model"] == "blend" and r.get("has_lgbm"):
            problems.append("배포된 LightGBM 대신 기준선(blend)으로 예측 중 — 모델 파일 · 불러오기 확인")
    out["problems"] = problems
    return out


def _read():
    today = config.now_kst().date()
    rows = {r["market"]: r for r in db._query(_SQL)}
    models = {en: evaluate(rows.get(ko, {}), today) for en, ko in db.MARKETS.items()}
    bad = any(m["problems"] for m in models.values())
    return {"status": "degraded" if bad else "ok", "model": models}


def status():
    """{"status": "ok"|"degraded", "model": {"retail": {...}, "wholesale": {...}}}.

    읽다가 실패하면 (예: 마이그레이션 전 DB) degraded + model=None. 실패는 캐시하지 않는다.
    """
    now = time.monotonic()
    if _cache["at"] is not None and now - _cache["at"] < CACHE_SECONDS:
        return _cache["value"]
    try:
        value = _read()
    except Exception as e:
        return {"status": "degraded", "model": None, "error": f"모델 상태를 읽지 못함: {type(e).__name__}"}
    _cache.update(at=now, value=value)
    return value


def clear_cache():
    _cache["at"] = None
