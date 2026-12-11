"""앱 전용 API (/api/app/v1) — Flutter 앱이 부른다 (docs/앱_계획.md 2단계 · 검토 1).

왜 따로 두나
  화면용 /api/* 는 웹 화면에 맞춰 언제든 바뀐다. 웹은 배포하면 모두 새 화면이 되지만, 스토어 앱은
  업데이트하지 않은 사람이 옛 버전을 몇 주씩 쓴다. 그래서 앱은 모양이 고정된 이 경로만 쓴다.
  공개 /api/v1 은 회원별 API 키 · 하루 1,000회라 불특정 앱 사용자용이 아니다.

약속
  · 응답의 필드는 **빼거나 이름 · 뜻을 바꾸지 않는다. 더하기만 한다.** 깨야 하면 /api/app/v2 를 만든다.
    그래서 db.py 가 돌려준 dict 를 그대로 내보내지 않고, 여기 적은 필드만 골라 낸다 (_pick).
    tests/test_pg_app_api.py 가 필드 목록을 고정해 둔다 — 필드를 빼면 시험이 깨진다.
  · 앱은 X-App-Version: 1.2.3 을 보낸다. config.MIN_APP_VERSION 보다 낮으면 426 (업데이트 필요).
    /config 는 그 검사 없이 최소 · 최신 버전을 알려 준다 (앱이 켜질 때 먼저 부른다).
  · 로그인은 Bearer 토큰. /auth/login · /auth/signup 이 토큰을 준다 (60일). 세션 표는 웹과 같다.
  · 시세는 로그인 없이. 장바구니 · 기기 · 알림 설정만 로그인이 필요하다 (없으면 401).
  · 오류는 화면용과 같은 {"detail": "사람이 읽는 말"}.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

import auth
import cart
import config
import db
import forecast

Market = Literal["retail", "wholesale"]
MARKET_Q = Query("retail", description="retail=소매 · wholesale=도매")


# ── 앱 버전 ───────────────────────────────────────────────────────────────
def parse_version(v):
    """'1.2.3' → (1, 2, 3). 숫자가 아니면 None. '1.2' 는 (1, 2, 0)."""
    try:
        parts = [int(x) for x in v.strip().split("+")[0].split(".")]
    except (ValueError, AttributeError):
        return None
    if not 1 <= len(parts) <= 3 or any(x < 0 for x in parts):
        return None
    return tuple(parts + [0] * (3 - len(parts)))


def check_app_version(x_app_version: str | None = Header(None)):
    """MIN_APP_VERSION 보다 낮은 앱이면 426. 헤더가 없거나 읽을 수 없으면 통과 (curl · 시험)."""
    have = parse_version(x_app_version) if x_app_version else None
    need = parse_version(config.MIN_APP_VERSION) or (0, 0, 0)
    if have is not None and have < need:
        raise HTTPException(426, f"앱을 업데이트해 주세요 (최소 {config.MIN_APP_VERSION})",
                            headers={"X-Min-App-Version": config.MIN_APP_VERSION})


router = APIRouter(prefix="/api/app/v1", tags=["app"], dependencies=[Depends(check_app_version)])


def _pick(d, keys):
    return {k: d.get(k) for k in keys}


# ── 응답 모양 (더하기만) ──────────────────────────────────────────────────
KIND_FIELDS = ["kind_code", "kind_name", "rank_name", "unit", "latest", "days_stale"]
BRIEF_FIELDS = ["item_code", "kind_code", "rank_name", "item_name", "kind_name", "category", "unit",
                "date", "price", "prev_date", "prev_price", "change_pct",
                "change_7d", "week_price", "change_30d", "month_price",
                "normal", "year_ago", "fc_7d", "fc_7d_date", "spark"]
DETAIL_FIELDS = ["item_code", "kind_code", "rank_name", "item_name", "kind_name", "category", "unit",
                 "date", "price", "normal", "year_ago"]
COMPARE_FIELDS = ["target_offset", "label", "available", "date", "days_ago", "price", "change_pct"]
FORECAST_FIELDS = ["base_date", "base_price", "model", "model_name", "trained_on"]
POINT_FIELDS = ["h", "target_date", "price", "change_pct"]
CART_FIELDS = ["cart_no", "item_code", "kind_code", "rank_name", "qty", "item_name", "kind_name",
               "category", "unit", "date", "price", "change_7d", "normal", "current"]
USER_FIELDS = ["user_no", "login_id", "nickname"]


# ── 설정 ──────────────────────────────────────────────────────────────────
# 버전 검사를 받지 않는다 (낮은 버전 앱도 '업데이트하세요' 를 알아야 하므로) → 라우터를 따로 둔다.
config_router = APIRouter(prefix="/api/app/v1", tags=["app"])


@config_router.get("/config")
def app_config():
    """앱이 켜질 때 먼저 부른다. 최소 버전보다 낮으면 앱이 업데이트 화면을 띄운다."""
    return {"api": "app/v1", "server_version": config.APP_VERSION,
            "min_app_version": config.MIN_APP_VERSION, "latest_app_version": config.LATEST_APP_VERSION}


# ── 시세 ──────────────────────────────────────────────────────────────────
@router.get("/products")
def products(market: Market = MARKET_Q):
    """검색 화면 — 품목 → 품종 (대표 등급). 초성 검색은 앱에서 한다."""
    items = db.list_products(db.MARKETS[market])
    return {"market": market, "items": [
        {**_pick(i, ["item_code", "item_name", "category", "default_kind"]),
         "kinds": [_pick(k, KIND_FIELDS) for k in i["kinds"]]}
        for i in items]}


@router.get("/briefing")
def briefing(market: Market = MARKET_Q):
    """홈 화면 — 지금 조사되는 품목 전부 (평년 대비 · 1주 · 1달 · 1주 뒤 예상 · 작은 추이선)."""
    mkt = db.MARKETS[market]
    b = db.get_briefing(market=mkt)
    # get_meta 는 표 전체를 세느라 무겁다 → 필요한 두 값만 따로 (date: 화면 머리의 '○월 ○일 시세')
    full = db._latest_full_day(mkt)
    fetched = db._last_fetch(mkt)
    return {"market": market, "date": full.isoformat() if full else None,
            "updated_at": fetched["at"] if fetched else None,
            **_pick(b, ["count", "up_count", "down_count", "flat_count"]),
            "items": [_pick(c, BRIEF_FIELDS) for c in b["items"]]}


@router.get("/items/{item_code}/{kind_code}")
def item_detail(item_code: str, kind_code: str,
                rank: str | None = Query(None, description="등급 (생략하면 대표 등급)"),
                days: int = Query(90, ge=7, le=365, description="차트에 담을 최근 일수"),
                market: Market = MARKET_Q):
    """상세 화면 — 오늘 가격 · 시점별 비교 · 차트(평년 함께) · 1 · 2 · 4주 예측을 한 번에."""
    d = db.get_detail(item_code, kind_code, rank, chart_days=days, market=db.MARKETS[market])
    if d is None:
        raise HTTPException(404, f"가격 자료가 없어요: {item_code}/{kind_code}")
    f = forecast.shape(item_code, kind_code, d["rank_name"], d["unit"],
                       forecast.latest_forecast(item_code, kind_code, d["rank_name"], db.MARKETS[market]))
    return {"market": market, **_pick(d, DETAIL_FIELDS),
            "compares": [_pick(c, COMPARE_FIELDS) for c in d["compares"]],
            "chart": [_pick(p, ["date", "price", "normal"]) for p in d["chart"]],
            "forecast": {**_pick(f, FORECAST_FIELDS), "points": [_pick(p, POINT_FIELDS) for p in f["points"]]}}


# ── 로그인 ────────────────────────────────────────────────────────────────
class SignupIn(BaseModel):
    login_id: str
    password: str
    nickname: str


class LoginIn(BaseModel):
    login_id: str
    password: str


class PasswordIn(BaseModel):
    password: str


def _session(user, token):
    return {"token": token, "token_type": "bearer", "expires_in_days": auth.APP_SESSION_DAYS,
            "user": _pick(user, USER_FIELDS)}


@router.post("/auth/signup")
def signup(body: SignupIn, request: Request):
    """가입하고 바로 토큰을 준다. 앱은 토큰을 안전한 저장소(Keystore)에 둔다."""
    return _session(*auth.create_user(body.login_id, body.password, body.nickname, auth.APP_SESSION_DAYS, request))


@router.post("/auth/login")
def login(body: LoginIn, request: Request):
    try:
        return _session(*auth.log_in(request, body.login_id, body.password, auth.APP_SESSION_DAYS))
    except auth.TooManyAttempts as e:
        return auth.too_many(e)


@router.post("/auth/logout")
def logout(request: Request):
    """이 토큰만 끊는다. 알림을 그만 받으려면 먼저 DELETE /devices 를 부른다."""
    auth.log_out(request)
    return {"ok": True}


@router.get("/auth/me")
def me(user: dict = Depends(auth.require_user)):
    return {"user": _pick(user, USER_FIELDS)}


@router.delete("/auth/me")
def delete_me(body: PasswordIn, request: Request, user: dict = Depends(auth.require_user)):
    """회원 탈퇴. 장바구니 · 기기 · 알림 설정 · API 키도 같이 지워진다."""
    try:
        auth.delete_account(request, user, body.password)
    except auth.TooManyAttempts as e:
        return auth.too_many(e)
    return {"ok": True}


# ── 장바구니 (소매) ───────────────────────────────────────────────────────
def _cart(c):
    return {"count": c["count"], "items": [_pick(x, CART_FIELDS) for x in c["items"]]}


@router.get("/cart")
def get_cart(user: dict = Depends(auth.require_user)):
    return _cart(cart.get_cart(user))


@router.post("/cart")
def add_to_cart(body: cart.AddIn, user: dict = Depends(auth.require_user)):
    """담기. 이미 담긴 품종 · 등급이면 수량을 더한다 (최대 99). 바뀐 장바구니 전체를 돌려준다."""
    return _cart(cart.add(body, user))


@router.patch("/cart/{cart_no}")
def set_cart_qty(cart_no: int, body: cart.QtyIn, user: dict = Depends(auth.require_user)):
    return _cart(cart.set_qty(cart_no, body, user))


@router.delete("/cart/{cart_no}")
def remove_from_cart(cart_no: int, user: dict = Depends(auth.require_user)):
    return _cart(cart.remove(cart_no, user))


@router.delete("/cart")
def clear_cart(user: dict = Depends(auth.require_user)):
    return _cart(cart.clear(user))


# ── 알림 기기 · 설정 (발송은 3단계) ───────────────────────────────────────
ALERT_DEFAULT = {"enabled": True, "cheap_pct": 10}


class DeviceIn(BaseModel):
    token: str = Field(..., min_length=10, max_length=512)
    platform: Literal["android", "ios", "web"]


class DeviceOut(BaseModel):
    token: str = Field(..., max_length=512)


class AlertIn(BaseModel):
    enabled: bool
    cheap_pct: int = Field(..., ge=5, le=50)


@router.put("/devices")
def register_device(body: DeviceIn, user: dict = Depends(auth.require_user),
                    x_app_version: str | None = Header(None)):
    """앱이 켜질 때마다 부른다 (로그인한 뒤). 같은 토큰을 다른 회원이 등록하면 그 회원으로 옮긴다."""
    with db._init_pool().connection() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO TBL_PUSH_DEVICE (USER_NO, PUSH_TOKEN, PLATFORM, APP_VERSION)
            VALUES (%(u)s, %(t)s, %(p)s, %(v)s)
            ON CONFLICT (PUSH_TOKEN) DO UPDATE
               SET USER_NO = EXCLUDED.USER_NO, PLATFORM = EXCLUDED.PLATFORM,
                   APP_VERSION = EXCLUDED.APP_VERSION, LAST_SEEN_AT = now()
        """, {"u": user["user_no"], "t": body.token, "p": body.platform, "v": (x_app_version or "")[:20] or None})
        conn.commit()
    return {"ok": True}


@router.delete("/devices")
def unregister_device(body: DeviceOut, user: dict = Depends(auth.require_user)):
    """이 기기로 그만 받기 (로그아웃 전에 부른다). 자기 기기만 지운다. 없어도 ok.

    토큰은 주소(?token=)가 아니라 본문으로 받는다 — 주소는 서버 접속 기록에 남는다.
    """
    with db._init_pool().connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM TBL_PUSH_DEVICE WHERE PUSH_TOKEN = %(t)s AND USER_NO = %(u)s",
                    {"t": body.token, "u": user["user_no"]})
        conn.commit()
    return {"ok": True}


@router.get("/alerts")
def get_alerts(user: dict = Depends(auth.require_user)):
    rows = db._query("SELECT ENABLED, CHEAP_PCT FROM TBL_ALERT_SETTING WHERE USER_NO = %(u)s",
                     {"u": user["user_no"]})
    if not rows:
        return dict(ALERT_DEFAULT)
    return {"enabled": bool(rows[0]["enabled"]), "cheap_pct": int(rows[0]["cheap_pct"])}


@router.put("/alerts")
def set_alerts(body: AlertIn, user: dict = Depends(auth.require_user)):
    with db._init_pool().connection() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO TBL_ALERT_SETTING (USER_NO, ENABLED, CHEAP_PCT) VALUES (%(u)s, %(e)s, %(p)s)
            ON CONFLICT (USER_NO) DO UPDATE
               SET ENABLED = EXCLUDED.ENABLED, CHEAP_PCT = EXCLUDED.CHEAP_PCT, UPDATED_AT = now()
        """, {"u": user["user_no"], "e": body.enabled, "p": body.cheap_pct})
        conn.commit()
    return {"enabled": body.enabled, "cheap_pct": body.cheap_pct}
