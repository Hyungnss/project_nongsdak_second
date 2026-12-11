"""보안 기록 — 로그인 성공 · 실패 · 잠금, 가입 · 탈퇴, API 키 발급 · 폐기 · 잘못된 키 · 호출 한도 초과.

한 줄에 하나씩 JSON 으로 남긴다.
  · 언제나 표준 출력에 `[security] {...}` 로 (docker compose logs web 에 보인다 — 배포하면 지워진다)
  · SECURITY_LOG_DIR 이 있으면 그 폴더에 하루 한 파일 `security-YYYY-MM-DD.log` (한국 날짜).
    서버에서는 docker 볼륨(security_logs)이라 배포해도 남고, KEEP_DAYS(30일)가 지난 파일은 지운다.
    개인정보처리방침(/privacy)에 적은 보관 기준이다.

남기는 것: 시각 · 사건 이름 · IP · User-Agent(앞 200자) · 회원 번호 등 사건에 필요한 값.
비밀번호 · 토큰 · API 키 원문은 남기지 않는다. 없는 아이디로 로그인을 시도하면 그 아이디도 남기지 않는다
(아이디 칸에 비밀번호를 잘못 넣는 일이 흔하다).

    python -m backend.log_report        # 접속 기록 · 보안 기록 요약 (서버: docker compose exec web ...)
"""

import json
import re
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import config

KEEP_DAYS = 30
UA_MAX = 200
FILE_RE = re.compile(r"^security-(\d{4}-\d{2}-\d{2})\.log$")


class DailyFiles:
    """한국 날짜마다 새 파일에 붙여 쓰고, 날짜가 바뀌면 KEEP_DAYS 가 지난 파일을 지운다.

    logging 의 TimedRotatingFileHandler 는 '파일 개수'로 지워서, 기록이 없던 날이 끼면 30일보다
    오래된 파일이 남는다. 그래서 파일 이름의 날짜로 직접 지운다. 웹 프로세스가 하나라 잠금은 스레드만.
    """

    def __init__(self, folder, keep_days=KEEP_DAYS, today=lambda: config.now_kst().date()):
        self.folder = Path(folder)
        self.keep_days = keep_days
        self._today = today
        self._lock = threading.Lock()
        self._day = None

    def write(self, line):
        with self._lock:
            day = self._today()
            if day != self._day:
                self.folder.mkdir(parents=True, exist_ok=True)
                self.purge(day)
                self._day = day
            with open(self.folder / f"security-{day.isoformat()}.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def purge(self, today):
        cutoff = (today - timedelta(days=self.keep_days)).isoformat()
        for p in self.folder.glob("security-*.log"):
            m = FILE_RE.match(p.name)
            if m and m.group(1) < cutoff:
                p.unlink(missing_ok=True)


_folder = config.get("SECURITY_LOG_DIR")
_files = DailyFiles(_folder) if _folder else None
_sinks = []        # 시험이 붙여 보는 곳 (list.append)


def _request_fields(request):
    if request is None:
        return {}
    ip = request.client.host if request.client else "-"
    ua = request.headers.get("user-agent", "")[:UA_MAX]
    return {"ip": ip, "ua": ua, "path": request.url.path}


def event(name, request=None, **fields):
    """보안 사건 하나를 남긴다. 기록이 실패해도 요청 처리는 그대로 간다."""
    rec = {"ts": datetime.now(config.KST).isoformat(timespec="seconds"), "event": name,
           **_request_fields(request), **fields}
    line = json.dumps(rec, ensure_ascii=False, default=str)
    try:
        print(f"[security] {line}", file=sys.stdout, flush=True)
        if _files is not None:
            _files.write(line)
        for sink in _sinks:
            sink(rec)
    except Exception as e:      # 디스크가 차도 로그인은 돼야 한다
        print(f"[security] 기록 실패: {type(e).__name__}: {e}", file=sys.stderr)
