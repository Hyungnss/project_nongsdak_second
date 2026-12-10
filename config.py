"""DB 접속 정보와 KAMIS 인증키를 한 곳에서 읽는다.

값을 찾는 순서
  1. 환경변수
  2. 프로젝트 최상위의 `.env` 파일
  3. 코드에 적힌 기본값 (DB 접속 정보만)

`.env` 를 함께 보는 이유는, Windows 에서 [Environment]::SetEnvironmentVariable 로 심은
값이 이미 떠 있는 프로세스에는 전달되지 않아 터미널을 다시 열어야 하기 때문이다.
파일로 두면 바로 읽힌다. 대신 이 파일은 절대 커밋하지 않는다 (.gitignore 에 있다).

KAMIS 인증키에는 기본값을 두지 않는다. 없는 채로 수집기를 돌리면 안 되기 때문이다.
다만 import 시점에 터뜨리지는 않는다 — 웹서비스(backend) 는 여기서 DB 정보만 가져다 쓰는데,
인증키가 없다는 이유로 화면이 안 뜨면 곤란하다. 수집기가 require_kamis() 를 부르는
시점에 확인한다.
"""

import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# 표준 출력을 UTF-8 로 고정한다.
#
# 출력이 파일이나 파이프로 넘어가면 (스케줄러가 로그를 남길 때가 그렇다) Python 은
# Windows 기본 인코딩인 cp949 로 글자를 바꾼다. 그런데 cp949 에는 em dash(—) 같은
# 문자가 없어서, 그 글자가 섞인 print 한 줄 때문에 UnicodeEncodeError 로 프로세스가
# 통째로 죽는다. 하필 그런 문구가 대부분 실패·오류 안내라서, 정작 원인을 알려 줘야 할
# 자리에서 엉뚱한 인코딩 에러만 남기고 끝난다.
#
# errors="replace" 를 같이 주는 이유는, 앞으로 이모지처럼 표현 못 하는 글자를 써도
# 그 글자만 ? 로 바뀌고 프로그램은 계속 돌게 하기 위해서다.
# (진짜 콘솔에 붙어 있을 때는 Python 이 이미 UTF-8 로 쓰므로 달라지는 게 없다.)
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"

_file_values = None


def _from_env_file():
    """.env 를 한 번만 읽어 dict 로 들고 있는다. 파일이 없으면 빈 dict."""
    global _file_values
    if _file_values is not None:
        return _file_values

    _file_values = {}
    if not ENV_FILE.exists():
        return _file_values

    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip()
        # 값을 따옴표로 감싼 경우를 벗겨 준다
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        _file_values[key.strip()] = val
    return _file_values


def get(name, default=None):
    """환경변수 -> .env -> 기본값 순으로 찾는다."""
    v = os.environ.get(name)
    if v:
        return v
    v = _from_env_file().get(name)
    if v:
        return v
    return default


# ── PostgreSQL (v2) ───────────────────────────────────────────────────────
# docker compose 의 db 서비스와 같은 값을 쓴다 (.env 의 DB_*). 컨테이너 안에서는
# DB_HOST 가 'db'(서비스 이름)가 되고, 이 PC 에서 직접 붙을 때는 127.0.0.1 이다.
# (localhost 로 적으면 Windows 가 IPv6(::1)를 먼저 시도하다 몇 초씩 멈춘다 — Docker 는 IPv4 에만 열려 있다)
PG = {
    "host": get("DB_HOST", "127.0.0.1"),
    "port": int(get("DB_PORT", "5432")),
    "dbname": get("DB_NAME", "nongsdak"),
    "user": get("DB_USER", "nongsdak"),
    "password": get("DB_PASSWORD", ""),
}

# ── Oracle (v1) — database/migrate_from_oracle.py 에서만 쓴다 ─────────────
# v1.0.0 의 Oracle XE 11g 에서 데이터를 옮겨 올 때만 필요하다. 웹 · 수집은 쓰지 않는다.
ORACLE_USER = get("ORACLE_USER", "kdt_admin")
ORACLE_PASSWORD = get("ORACLE_PASSWORD", "1234")
ORACLE_DSN = {
    "host": get("ORACLE_HOST", "localhost"),
    "port": int(get("ORACLE_PORT", "1521")),
    "service_name": get("ORACLE_SERVICE", "xe"),
}
ORACLE_CLIENT_DIR = get(
    "ORACLE_CLIENT_DIR",
    r"C:\instantclient-basic-windows.x64-23.26.3.0.0\instantclient_23_26",
)

# ── KAMIS OpenAPI ─────────────────────────────────────────────────────────
KAMIS_CERT_KEY = get("KAMIS_CERT_KEY")
KAMIS_CERT_ID = get("KAMIS_CERT_ID")

# 품종명 끝에 `(단위)` 를 어떻게 붙일지.
#   append_unit_except_livestock : 축산물(500)만 빼고 붙인다. 이미 붙어 있으면 두 번 안 붙인다.
#   verbatim                     : API 가 준 그대로 쓴다.
# 기존 43,480행 조사 결과 100·200·300·400·600 은 100% 붙어 있고 500 은 0% 다 (예외 0건).
# 어느 쪽이 API 에서 온 것인지는 실제 응답을 봐야 알 수 있어 갈아끼울 수 있게 둔다.
KAMIS_KIND_NAME_MODE = get("KAMIS_KIND_NAME_MODE", "append_unit_except_livestock")


# ── 버전 ──────────────────────────────────────────────────────────────────
# 이미지에서는 CI 가 빌드할 때 넣어 준 APP_VERSION(태그 버전)을 쓴다 (Dockerfile ARG).
# 로컬에서 그냥 돌릴 때는 pyproject.toml 의 version 을 읽는다. 둘 다 없으면 'dev'.
def _app_version():
    v = os.environ.get("APP_VERSION")
    if v:
        return v
    try:
        import tomllib
        with open(BASE_DIR / "pyproject.toml", "rb") as f:
            return tomllib.load(f)["project"]["version"]
    except (OSError, KeyError, ValueError):
        return "dev"


APP_VERSION = _app_version()

# 앱 전용 API(/api/app/v1 — backend/app_api.py)의 최소 · 최신 앱 버전.
# 앱이 X-App-Version 헤더로 자기 버전을 보낸다. MIN 보다 낮으면 426 '업데이트가 필요해요'.
# 스토어에 새 버전을 낸 뒤 옛 버전을 끊어야 할 때(API 를 깨야 할 때)만 MIN 을 올린다 (.env).
MIN_APP_VERSION = get("MIN_APP_VERSION", "0.0.0")
LATEST_APP_VERSION = get("LATEST_APP_VERSION")      # 없으면 null — 앱이 '새 버전 있어요' 를 띄우지 않는다


# ── 시각 ──────────────────────────────────────────────────────────────────
# KAMIS 조사일 · 공표 시각(17:00) · 수집 시각(17:30)은 전부 한국 시각이다.
# 서버나 컨테이너는 보통 UTC 라서 date.today() / datetime.now() 를 그대로 쓰면
# 밤 0시~9시 사이에 '오늘' 이 하루 어긋난다. 수집기는 이 함수로만 '지금' 을 읽는다.
KST = ZoneInfo("Asia/Seoul")


def now_kst():
    """지금 한국 시각 (시간대 표시 없는 datetime — 기존 코드와 비교 · 출력 방식을 그대로 쓰려고)."""
    return datetime.now(KST).replace(tzinfo=None)


def require_kamis():
    """인증키를 돌려준다. 없으면 무엇을 어떻게 채워야 하는지 알려주고 멈춘다."""
    if KAMIS_CERT_KEY and KAMIS_CERT_ID:
        return KAMIS_CERT_KEY, KAMIS_CERT_ID
    raise SystemExit(
        "KAMIS 인증키가 없습니다.\n"
        f"  {ENV_FILE} 를 만들고 아래 두 줄을 채워 주세요.\n\n"
        "    KAMIS_CERT_KEY=발급받은키\n"
        "    KAMIS_CERT_ID=마이페이지의ID   (로그인 아이디 아님)\n"
    )
