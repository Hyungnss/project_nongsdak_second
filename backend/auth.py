"""회원가입 · 로그인 · 로그아웃.

시세 API 는 로그인 없이 그대로 열려 있다. 로그인은 장바구니 · 레시피 정리처럼
'내 것'을 저장하는 기능에만 쓴다. 그런 API 는 아래 의존성 하나만 붙이면 된다.

    from fastapi import Depends
    import auth

    @app.get("/api/cart")
    def cart(user: dict = Depends(auth.require_user)):     # 로그인 안 했으면 401
        ... user["user_no"] 로 조회 ...

    @app.get("/api/something")
    def something(user: dict | None = Depends(auth.current_user)):   # 로그인 선택
        ...

설계 메모
  · 비밀번호는 표준 라이브러리 scrypt 로 해시한다. 새 패키지를 깔지 않아도 된다.
    해시 문자열에 파라미터를 같이 적어 두므로 나중에 강도를 올려도 예전 회원은 그대로 로그인된다.
  · 로그인 상태는 서버 세션(TBL_USER_SESSION) + HttpOnly 쿠키로 유지한다.
    서명 쿠키(JWT 등)와 달리 로그아웃하면 서버에서 바로 무효가 된다.
    DB 에는 토큰 원문이 아니라 SHA-256 만 둔다.
  · 쿠키는 SameSite=Lax 라 다른 사이트에서 보낸 POST 에는 실리지 않는다 (CSRF 방어).
  · 앱(docs/앱_계획.md 2단계)은 쿠키 대신 `Authorization: Bearer <토큰>` 을 보낸다. 세션 표는 같다 —
    로그인 응답에 토큰을 주는 경로만 다르다 (backend/app_api.py). 헤더가 있으면 헤더가 먼저다.
  · 로그인 · 탈퇴의 비밀번호 확인은 LoginGuard 가 잇단 실패를 막는다 (아이디마다 · IP 마다).
  · 탈퇴하면 회원 행 하나를 지운다. 세션 · 장바구니 · API 키(· 사용량) · 알림 기기 · 알림 설정은
    외래키 ON DELETE CASCADE 로 같이 지워진다.
"""

import hashlib
import hmac
import re
import secrets
import threading
import time

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import db
import security_log

router = APIRouter(prefix="/api/auth", tags=["auth"])

COOKIE_NAME = "nongsdaq_session"
SESSION_DAYS = 14           # 웹(쿠키)
APP_SESSION_DAYS = 60       # 앱(Bearer) — 휴대폰에서 2주마다 다시 로그인하게 하지 않는다

LOGIN_ID_RE = re.compile(r"^[a-z0-9_]{4,20}$")
PASSWORD_MIN, PASSWORD_MAX = 8, 64
NICKNAME_MIN, NICKNAME_MAX = 2, 20

# scrypt 강도. n=2^14, r=8 이면 한 번에 메모리 16MB · 수십 ms 정도라
# 로그인 한 번에는 부담이 없고, 유출된 해시를 대량으로 맞춰 보기는 어렵다.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1


# ── 비밀번호 ──────────────────────────────────────────────────────────────
def hash_password(password):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt,
                       n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${h.hex()}"


def verify_password(password, stored):
    try:
        algo, n, r, p, salt, h = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt),
                              n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc.hex(), h)


# 없는 아이디로 로그인할 때도 해시를 한 번 계산한다.
# 바로 돌려주면 응답 속도 차이로 '그 아이디가 있는지'가 드러난다.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


# ── DB ────────────────────────────────────────────────────────────────────
def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _find_user_by_token(token):
    rows = db._query("""
        SELECT u.USER_NO, u.LOGIN_ID, u.NICKNAME
        FROM   TBL_USER_SESSION s
        JOIN   TBL_USER u ON u.USER_NO = s.USER_NO
        WHERE  s.TOKEN_HASH = %(t)s AND s.EXPIRES_AT > now()
    """, {"t": _token_hash(token)})
    return rows[0] if rows else None


def _create_session(conn, user_no, days=SESSION_DAYS):
    """세션을 만들고 토큰 원문(쿠키 · 앱에 줄 것)을 돌려준다. 커밋은 부르는 쪽에서 한다."""
    token = secrets.token_urlsafe(32)
    with conn.cursor() as cur:
        # 만료된 세션은 따로 청소 작업을 두지 않고 로그인할 때마다 같이 지운다
        cur.execute("DELETE FROM TBL_USER_SESSION WHERE EXPIRES_AT <= now()")
        # 만료 시각은 DB 시계로 정한다 (앱 서버와 DB 의 시간대가 달라도 어긋나지 않게)
        cur.execute("""
            INSERT INTO TBL_USER_SESSION (TOKEN_HASH, USER_NO, EXPIRES_AT)
            VALUES (%(t)s, %(u)s, now() + make_interval(days => %(days)s))
        """, {"t": _token_hash(token), "u": user_no, "days": days})
    return token


def _set_cookie(request, response, token):
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=SESSION_DAYS * 24 * 3600,
        httponly=True,                          # 자바스크립트로 못 읽게
        samesite="lax",
        secure=request.url.scheme == "https",   # 로컬(http)에서도 동작하도록
        path="/",
    )


def _public(u):
    return {"user_no": int(u["user_no"]), "login_id": u["login_id"],
            "nickname": u["nickname"]}


# ── 다른 API 가 붙여 쓰는 의존성 ──────────────────────────────────────────
def request_token(request):
    """요청에 실린 세션 토큰. `Authorization: Bearer` 헤더(앱)가 먼저, 없으면 쿠키(웹)."""
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return request.cookies.get(COOKIE_NAME)


def current_user(request: Request):
    """로그인했으면 {user_no, login_id, nickname}, 아니면 None."""
    token = request_token(request)
    if not token:
        return None
    u = _find_user_by_token(token)
    return _public(u) if u else None


def require_user(user: dict | None = Depends(current_user)):
    """로그인이 꼭 필요한 API 용. 안 했으면 401."""
    if user is None:
        raise HTTPException(401, "로그인이 필요해요")
    return user


# ── 로그인 시도 제한 ──────────────────────────────────────────────────────
class TooManyAttempts(Exception):
    def __init__(self, retry_after):
        self.retry_after = max(1, int(retry_after))


class LoginGuard:
    """비밀번호를 잇달아 틀리면 잠시 막는다. 서버 메모리에만 둔다 (웹 프로세스 하나 — Dockerfile).

    · 아이디마다: 연달아 ID_FAILS 번 틀리면 마지막 실패부터 ID_LOCK 초 동안 막는다.
      맞히면 0 으로. 남의 아이디를 일부러 잠글 수 있으므로 잠금은 짧게 둔다.
    · IP 마다: IP_WINDOW 초 안에 IP_FAILS 번 틀리면 그 창이 끝날 때까지 막는다.
      여러 아이디를 돌려 가며 맞혀 보는 것을 막는다. 성공해도 줄지 않는다 (제 계정으로 지우지 못하게).
    · 막힌 동안에는 비밀번호를 확인하지 않는다 (scrypt 계산도 하지 않는다).
    재시작하면 비워진다 — 막는 시간이 몇 분이라 DB 에 둘 만큼은 아니다.
    끝난 기록은 1분에 한 번 지운다 (개인정보처리방침: IP 는 10분쯤 뒤 잊는다).
    """

    ID_FAILS, ID_LOCK = 5, 300
    IP_FAILS, IP_WINDOW = 20, 600
    MAX_KEYS = 10_000           # 메모리 상한. 넘으면 1분을 기다리지 않고 바로 정리한다
    PRUNE_EVERY = 60

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._ids = {}          # login_id -> [연속 실패 수, 마지막 실패 시각]
        self._ips = {}          # ip -> [창 안 실패 수, 창 시작 시각]
        self._pruned_at = None

    def reset(self):
        with self._lock:
            self._ids.clear()
            self._ips.clear()

    def check(self, login_id, ip):
        """막혀 있으면 TooManyAttempts."""
        now = self._clock()
        with self._lock:
            self._maybe_prune(now)
            n, last = self._ids.get(login_id, (0, None))
            if n >= self.ID_FAILS and now - last < self.ID_LOCK:
                raise TooManyAttempts(self.ID_LOCK - (now - last))
            n, start = self._ips.get(ip, (0, None))
            if n >= self.IP_FAILS and now - start < self.IP_WINDOW:
                raise TooManyAttempts(self.IP_WINDOW - (now - start))

    def failed(self, login_id, ip):
        now = self._clock()
        with self._lock:
            self._maybe_prune(now)
            n, last = self._ids.get(login_id, (0, None))
            if last is not None and now - last >= self.ID_LOCK:
                n = 0                       # 오래전 실패는 잊는다
            self._ids[login_id] = [n + 1, now]
            n, start = self._ips.get(ip, (0, None))
            if start is None or now - start >= self.IP_WINDOW:
                n, start = 0, now
            self._ips[ip] = [n + 1, start]

    def succeeded(self, login_id):
        with self._lock:
            self._ids.pop(login_id, None)

    def _maybe_prune(self, now):
        if (self._pruned_at is None or now - self._pruned_at >= self.PRUNE_EVERY
                or len(self._ids) + len(self._ips) > self.MAX_KEYS):
            self._prune(now)
            self._pruned_at = now

    def _prune(self, now):
        self._ids = {k: v for k, v in self._ids.items() if now - v[1] < self.ID_LOCK}
        self._ips = {k: v for k, v in self._ips.items() if now - v[1] < self.IP_WINDOW}


guard = LoginGuard()


def client_ip(request):
    # 서버에서는 uvicorn --proxy-headers 가 caddy 의 X-Forwarded-For 로 실제 주소를 넣어 준다
    return request.client.host if request.client else "-"


def too_many(e):
    minutes = -(-e.retry_after // 60)
    return JSONResponse({"detail": f"비밀번호를 여러 번 틀렸어요. {minutes}분 뒤에 다시 시도해 주세요"},
                        status_code=429, headers={"Retry-After": str(e.retry_after)})


def check_password(request, login_id, password, purpose="login"):
    """아이디 · 비밀번호가 맞으면 회원 행(USER_NO · LOGIN_ID · NICKNAME), 틀리면 None.

    막혀 있으면 TooManyAttempts. 웹 로그인 · 앱 로그인 · 탈퇴(purpose="delete")가 같이 쓴다.
    결과는 보안 기록에 남긴다 — 아이디 대신 회원 번호로 (없는 아이디는 남기지 않는다, security_log.py).
    """
    ip = client_ip(request)
    try:
        guard.check(login_id, ip)
    except TooManyAttempts as e:
        security_log.event("login_blocked", request, purpose=purpose, retry_after=e.retry_after)
        raise
    rows = db._query("""
        SELECT USER_NO, LOGIN_ID, NICKNAME, PASSWORD_HASH
        FROM   TBL_USER WHERE LOGIN_ID = %(id)s
    """, {"id": login_id})
    u = rows[0] if rows else None
    ok = verify_password(password, u["password_hash"] if u else _DUMMY_HASH)
    if not (u and ok):
        guard.failed(login_id, ip)
        security_log.event("login_failed", request, purpose=purpose,
                           user_no=int(u["user_no"]) if u else None, known_id=bool(u))
        return None
    guard.succeeded(login_id)
    security_log.event("login_ok", request, purpose=purpose, user_no=int(u["user_no"]))
    return u


def create_user(login_id, password, nickname, days=SESSION_DAYS, request=None):
    """가입 · 세션 만들기. (회원 dict, 토큰 원문). 입력이 틀리면 HTTPException."""
    login_id = login_id.strip().lower()
    nickname = nickname.strip()
    if not LOGIN_ID_RE.match(login_id):
        raise HTTPException(400, "아이디는 영문 소문자·숫자·_ 로 4~20자여야 해요")
    if not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise HTTPException(400, f"비밀번호는 {PASSWORD_MIN}~{PASSWORD_MAX}자여야 해요")
    if not NICKNAME_MIN <= len(nickname) <= NICKNAME_MAX:
        raise HTTPException(400, f"닉네임은 {NICKNAME_MIN}~{NICKNAME_MAX}자여야 해요")

    pw_hash = hash_password(password)
    with db._init_pool().connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO TBL_USER (LOGIN_ID, PASSWORD_HASH, NICKNAME, LAST_LOGIN_AT)
                    VALUES (%(id)s, %(pw)s, %(nick)s, now())
                    RETURNING USER_NO
                """, {"id": login_id, "pw": pw_hash, "nick": nickname})
                user_no = int(cur.fetchone()["user_no"])
        except psycopg.errors.UniqueViolation:
            # 중복 확인을 먼저 SELECT 로 하면 동시에 가입할 때 둘 다 통과한다.
            # 유니크 제약에 맡기고 여기서 받는다.
            raise HTTPException(409, "이미 사용 중인 아이디예요")
        token = _create_session(conn, user_no, days)
        conn.commit()
    security_log.event("signup", request, user_no=user_no)
    return {"user_no": user_no, "login_id": login_id, "nickname": nickname}, token


def log_in(request, login_id, password, days=SESSION_DAYS):
    """(회원 dict, 토큰 원문). 틀리면 401, 막혀 있으면 TooManyAttempts."""
    u = check_password(request, login_id.strip().lower(), password)
    if u is None:
        # 아이디가 틀렸는지 비밀번호가 틀렸는지는 알려주지 않는다
        raise HTTPException(401, "아이디 또는 비밀번호가 올바르지 않아요")
    with db._init_pool().connection() as conn:
        token = _create_session(conn, u["user_no"], days)
        with conn.cursor() as cur:
            cur.execute("UPDATE TBL_USER SET LAST_LOGIN_AT = now() WHERE USER_NO = %(u)s",
                        {"u": u["user_no"]})
        conn.commit()
    return _public(u), token


def log_out(request):
    token = request_token(request)
    if token:
        with db._init_pool().connection() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM TBL_USER_SESSION WHERE TOKEN_HASH = %(t)s",
                        {"t": _token_hash(token)})
            conn.commit()


def delete_account(request, user, password):
    """비밀번호를 다시 확인하고 회원 행을 지운다 (딸린 자료는 CASCADE). 틀리면 403."""
    if check_password(request, user["login_id"], password, purpose="delete") is None:
        # 401 이면 화면이 '로그아웃됨' 으로 읽는다. 로그인은 돼 있고 확인만 틀린 것이라 403
        raise HTTPException(403, "비밀번호가 올바르지 않아요")
    with db._init_pool().connection() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM TBL_USER WHERE USER_NO = %(u)s", {"u": user["user_no"]})
        conn.commit()
    security_log.event("account_deleted", request, user_no=user["user_no"])


# ── API ───────────────────────────────────────────────────────────────────
class SignupIn(BaseModel):
    login_id: str
    password: str
    nickname: str


class LoginIn(BaseModel):
    login_id: str
    password: str


class DeleteIn(BaseModel):
    password: str


@router.post("/signup")
def signup(body: SignupIn, request: Request, response: Response):
    """가입하고 바로 로그인 상태로 만든다."""
    user, token = create_user(body.login_id, body.password, body.nickname, request=request)
    _set_cookie(request, response, token)
    return user


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    try:
        user, token = log_in(request, body.login_id, body.password)
    except TooManyAttempts as e:
        return too_many(e)
    _set_cookie(request, response, token)
    return user


@router.post("/logout")
def logout(request: Request, response: Response):
    log_out(request)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: dict | None = Depends(current_user)):
    """화면이 처음 뜰 때 로그인 상태를 묻는다. 로그인 안 했으면 user 가 null."""
    return {"user": user}


@router.delete("/me")
def delete_me(body: DeleteIn, request: Request, response: Response, user: dict = Depends(require_user)):
    """회원 탈퇴. 비밀번호를 한 번 더 받는다. 장바구니 · API 키 등도 함께 지워지고 되돌릴 수 없다."""
    try:
        delete_account(request, user, body.password)
    except TooManyAttempts as e:
        return too_many(e)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}
