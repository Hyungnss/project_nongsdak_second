"""KAMIS 가 서버 IP 를 막았을 때 — 이 PC 에서 받아 서버 DB 에 넣는다 (임시 우회로).

  실행:  uv run python -m collector.relay --ssh AWS_HG              (오늘부터 7일치 → 점검 → 예측)
         uv run python -m collector.relay --ssh AWS_HG --dry-run    (받아서 서버에서 풀어만 보고 DB 는 그대로)
         uv run python -m collector.relay --ssh AWS_HG 2026-12-21 --days 6

왜 필요한가
  2026-12-17 부터 KAMIS 웹 방화벽이 서버의 요청을 전부 406 으로 막았다. 같은 요청이 이 PC 에서는 된다.
  차단이 풀리면 서버가 스스로 최근 7일치를 다시 받으므로 이 스크립트는 더 쓰지 않는다.

어떻게 하나
  1. 이 PC 가 KAMIS 응답만 받는다. 로컬 DB 는 필요 없다. 인증키는 응답에서 가린 뒤 보낸다.
  2. 응답을 ssh 로 서버 collector 컨테이너에 넘기고, 거기 있는 collector.upsert 를 그대로 돌린다.
     KAMIS 를 부르는 함수만 '받아 둔 응답 돌려주기' 로 바꾼다. 그래서 변환 · 갱신 규칙과
     원문 보관 · 수집 이력이 매일 수집과 똑같고, 여러 번 돌려도 결과는 같다.
  3. 서버에서 점검(collector.check)과 예측(collector.predict)을 이어서 돌린다.

서버 수집(17:30)이 실패 기록을 남긴 뒤에 돌린다 (17:45 이후). 먼저 돌리면 가격은 들어가지만 뒤따르는
실패 기록 때문에 점검이 '실패' 로 보인다. TBL_FETCH_LOG 에는 서버가 직접 받은 것과 구분 없이 남는다.
"""

import argparse
import base64
import gzip
import json
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
import config  # noqa: E402
from collector import kamis, upsert  # noqa: E402

REMOTE_DIR = "/srv/nongsdak"
BLOCKED = (403, 406)      # 방화벽 차단. 다시 불러도 소용없고 이 PC 까지 막힐 수 있어 바로 멈춘다
RETRIES = 3
SLEEP = 1.0               # 호출 간격(초)

# 서버 컨테이너의 python 이 표준 입력으로 받아 돌리는 코드. 이미지에 이 파일이 없어도 된다.
REMOTE_CODE = '''
import base64, gzip, json, sys
from collector import kamis, upsert
DATA = json.loads(gzip.decompress(base64.b64decode("{payload}")))
def replay(cat_code, regday, cls=kamis.RETAIL):
    key = f"{{regday}}|{{cls}}|{{cat_code}}"
    if key not in DATA:
        raise RuntimeError("PC 에서 받지 못한 부류")
    return DATA[key]
kamis.call_api = replay
upsert.time.sleep = lambda s: None
sys.argv = {argv!r}
upsert.main()
'''


def fetch(days):
    """{'조사일|시장|부류': 응답} 과 못 받은 목록. 인증키는 가린 상태로 담는다."""
    data, missing = {}, []
    for day in days:
        for cls, market in kamis.MARKETS.items():
            counts = []
            for cat in kamis.CATEGORIES:
                body = _call(cat, day, cls)
                if body is None:
                    missing.append(f"{day} {market} {cat}")
                    counts.append(f"{cat}:실패")
                    continue
                data[f"{day}|{cls}|{cat}"] = kamis.mask(body)
                counts.append(f"{cat}:{len(kamis.extract_items(body))}")
            print(f"  {day} {market}  {' '.join(counts)}", flush=True)
    return data, missing


def _call(cat, day, cls):
    """응답 하나. 일시 오류는 다시 부르고, 끝내 안 되면 None. 오류 문구에는 키가 있어 종류만 찍는다."""
    for attempt in range(RETRIES):
        time.sleep(SLEEP)
        try:
            return kamis.call_api(cat, day, cls)
        except requests.RequestException as e:
            code = getattr(e.response, "status_code", None)
            if code in BLOCKED:
                raise SystemExit(f"KAMIS 가 이 PC 의 요청도 막았습니다 (HTTP {code}). 서버에는 아무것도 보내지 않았습니다.")
            print(f"  {day} {cls} {cat} 오류 {type(e).__name__} {code or ''} ({attempt + 1}/{RETRIES})")
            time.sleep(5 * (attempt + 1))
    return None


def build_code(data, day, days, dry=False):
    """서버에서 돌릴 파이썬 코드. 응답은 압축해 코드 안에 넣는다."""
    payload = base64.b64encode(gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"))).decode()
    argv = ["upsert", day, "--days", str(days)] + (["--dry-run"] if dry else [])
    return REMOTE_CODE.format(payload=payload, argv=argv)


def remote(host, args, code=""):
    """서버 collector 컨테이너에서 python 을 돌리고 종료 코드를 돌려준다."""
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host,
                        f"cd {REMOTE_DIR} && docker compose exec -T collector python {args}"],
                       input=code.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(r.stdout.decode("utf-8", "replace"), flush=True)
    return r.returncode


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m collector.relay")
    p.add_argument("day", nargs="?", default=config.now_kst().date().isoformat(), help="마지막 조사일 (기본 오늘)")
    p.add_argument("--days", type=int, default=7, help="거슬러 받을 일수 (기본 7)")
    p.add_argument("--ssh", required=True, help="서버 ssh 호스트 (~/.ssh/config 의 이름)")
    p.add_argument("--dry-run", action="store_true", help="서버 DB 를 바꾸지 않는다")
    a = p.parse_args(argv)
    try:
        date.fromisoformat(a.day)
    except ValueError:
        p.error(f"날짜 형식이 잘못됐습니다: {a.day!r} (YYYY-MM-DD)")
    if a.days < 1:
        p.error("--days 는 1 이상이어야 합니다")

    print(f"\n===== {config.now_kst():%Y-%m-%d %H:%M:%S} KAMIS 받아 서버로 =====", flush=True)
    data, missing = fetch(upsert.target_days(a.day, a.days))
    if not data:
        raise SystemExit("받은 응답이 없습니다. 서버에는 아무것도 보내지 않았습니다.")
    if missing:
        print(f"못 받은 부류 {len(missing)}개 — 서버 기록에 실패로 남습니다: {', '.join(missing)}")

    codes = [remote(a.ssh, "-", build_code(data, a.day, a.days, a.dry_run))]
    if not a.dry_run:
        codes += [remote(a.ssh, "-m collector.check"), remote(a.ssh, "-m collector.predict")]
    print(f"끝 — 종료코드 {codes}")
    return next((c for c in codes if c), 0)


if __name__ == "__main__":
    sys.exit(main())
