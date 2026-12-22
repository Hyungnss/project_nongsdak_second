# 농스닥

"지금 이 가격이 평년 대비 어느 수준인가"를 한눈에 보여주는 웹서비스.
KAMIS 일별 **소매·도매** 시세를 PostgreSQL 에 적재해 두고, 오늘 가격과 시점별 변동을 화면에 띄운다.

팀 **다채롭조**의 일별(daily) 파트로 시작한 프로젝트다. 팀 결과물은 원래 저장소에 v1 으로 남겨 두었고,
이 저장소는 그 뒤를 이어 개인 프로젝트로 보완 · 배포한다.

**서비스: https://hyungnss.eta.pyhub.kr** · 공개 API `/api/v1` · 상태 확인 `/api/health`

---

## 한눈에 보기

PC 에서만 돌던 서비스를 **컨테이너화 → CI/CD → 운영 → MLOps** 순서로 바꿔, 지금은 서버 한 대에서 스스로 돈다.
매일 가격을 모아 **품종별 1 · 2 · 4주 뒤 가격을 예측**하고, 매주 모델을 다시 학습해 **게이트를 넘은 모델만** 배포한다.

![전체 구조](docs/architecture.png)

| 단계 | 하는 일 | 파일 |
|---|---|---|
| 컨테이너 | 이미지 하나를 웹(`web`) · 수집기(`collector`)가 같이 쓴다. 서버에는 web · collector · db(PostgreSQL) · caddy(https) · prometheus · grafana · node-exporter · loki · fluent-bit **9개** | `Dockerfile` · `docker-compose*.yml` |
| CI | PR · main push 마다 린트 · 시험(실제 PostgreSQL 포함) · compose 로 띄워 헬스체크 | `.github/workflows/ci.yml` |
| CD | `v*` 태그 → 이미지를 GHCR 에 올림 → **서버 안의 self-hosted runner** 가 받아 DB 마이그레이션 → 배포 → `/api/health` 의 버전이 태그와 같은지 확인 | `deploy.yml` · `database/migrate.sh` |
| 수집 · 예측 | 매일 17:30 KAMIS 소매 · 도매 시세 수집 → 바로 예측을 만들어 DB 에 저장 | `collector/` |
| 재학습 · 게이트 | 매주 일요일 03:00 재학습. 최근 8주로 채점해 **기준선(blend)보다 나은지 · 지금 모델보다 나쁘지 않은지 · 저장 후 다시 읽어도 같은지** 를 통과해야 교체 | `train.yml` · `ml/model.py` |
| 되돌리기 | 모델(`train` → rollback) · 앱(`deploy` → 이전 버전) · DB(버킷 백업에서 복원) 를 각각 따로 | [RUNBOOK](docs/RUNBOOK.md) |
| 백업 | 매일 04:00 `pg_dump` → Lightsail 버킷(30일) · 일요일마다 복원 시험. 모델 사본도 버킷에 | `backup.yml` |
| 모니터링 | Grafana — 웹 요청 · 오류 · 서버 자원 + **모델 버전 · 게이트 점수 · 예측이 몇 시간 전에 나왔는지** + **접속 · 보안 기록 검색**(Loki, 30일) | [MONITORING](docs/MONITORING.md) |

**예측 성능** — 2016년부터의 KAMIS 가격 약 77만 행, 미래를 보지 않는 시간 순서 백테스트(walk-forward)로 평가.
시험 기간(2024-10 ~ 2026-10) 동안 기준선 blend 보다 **도매 5~8% · 소매 6~11%** 덜 틀렸다 (MASE 중앙값).
날씨 · 물가는 효과가 없었고, 소매에 **같은 품종의 도매 가격**을 넣은 것이 효과가 있었다. 자세히는 [docs/ML.md](docs/ML.md).

| 문서 | 내용 |
|---|---|
| [docs/ML.md](docs/ML.md) | 예측 모델 결과 요약 → 데이터 · 기준선 · 튜닝 · 실험 · 서빙 문서로 이어짐 |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | 배포 · 되돌리기 · 장애 대응 · 보안 사고 대응 절차 |
| [docs/MONITORING.md](docs/MONITORING.md) | Prometheus · Grafana · Loki 구성 |
| [docs/WORKLOG.md](docs/WORKLOG.md) | 날짜별 작업 기록과 결정 근거 |
| [SETUP.md](SETUP.md) | 처음 세팅하는 순서 |

---

## 실행

```
docker compose up -d db                      # PostgreSQL
uv run uvicorn backend.app:app --reload      # 개발용 웹 → http://127.0.0.1:8000
docker compose up -d --build                 # 또는 컨테이너로 db + web → http://127.0.0.1:8080
```

이미지 하나(`Dockerfile`)를 웹과 수집기가 같이 쓴다. 수집은 서버의 `collector` 컨테이너가 매일 17:30 에
한다(`.env` 에 `COMPOSE_PROFILES=collector`). 최신 데이터는 서버 DB 에만 있고, 로컬 DB 는 개발 · 시험용이다.

검사는 push 하기 전에 로컬에서도 같은 것을 돌릴 수 있다. GitHub 에서는 main push · PR 마다
`.github/workflows/ci.yml` 이 자동으로 돌린다 — ① 린트 · 시험(실제 PostgreSQL 포함) ② 이미지를 만들어
docker compose 로 띄우고 헬스체크 · 화면 · API 확인. `v*` 태그를 올리면 둘 다 통과한 뒤 이미지를
GHCR(`ghcr.io/<계정>/nongsdak:<버전>`)에 올리고 Release 를 만든 다음, 서버에 배포한다 (`deploy.yml`).

```
uv run ruff check .     # 린트 — 정의 안 된 이름 · 안 쓰는 import · 문법 오류
uv run pytest           # 시험 — tests/ (인증키 없이 돈다. DB 시험은 docker compose up -d db 가 없으면 건너뜀)
```

**처음 세팅하는 사람은 [SETUP.md](SETUP.md) 를 볼 것** — Docker 로 PostgreSQL 을 띄워 CSV 를 올리고
서비스를 띄우기까지의 순서와, 자주 걸리는 문제를 정리해 두었다.

---

## 화면 기능

| 영역 | 내용 |
|---|---|
| **소매 · 도매 탭** | 제목 아래. 누르면 화면 전체(띠·등락·검색·시세·급등락·포춘쿠키)가 그 시장으로 바뀐다. 기본은 소매 |
| 맨 위 띠 | 오늘 조사된 품목이 흘러간다. 마우스를 올리면 멈춘다 |
| 등락 요약 | `▲47 ▼21 ―19` — 오른/내린/보합 품목 수 |
| **검색** | 품목명·품종명·등급명 부분일치 + **초성 검색**(`ㅂㅊ` → 배추) |
| **품목별 시세** | 오늘 가격 + 어제/1주일/2주일/1개월/1년전/평년 대비 + 최근 90일 추이 차트 + **1 · 2 · 4주 뒤 예측** |
| **오늘의 상한가 · 하한가** | 오른쪽 위 카드. 직전 조사일 대비 많이 오른/내린 품목 3개씩. 누르면 그 품목 상세가 열린다 |
| 지금 사기 좋아요 | 평년 같은 때보다 많이 싼 품목 카드 |
| **모든 품목 (시세판)** | 어제 · 1주 · 평년 대비 열 머리를 눌러 정렬. 한 페이지 30개 |
| 오늘의 포춘쿠키 | 쿠키를 깨면 품목 하나를 무작위로 추천 |
| 오른쪽 위 버튼 | **로그인 · 회원가입** (선택) · 다크 모드 전환 · **앱 설치** (설치할 수 있는 브라우저에서만) · `API`(개발자 페이지 — 좁은 휴대폰 화면에서는 숨김). 로그인하면 닉네임을 눌러 **내 계정**(로그아웃 · 회원 탈퇴), **장바구니** 버튼이 생긴다 |
| 개인정보처리방침 | `/privacy` — 모으는 것 · 보관(접속 · 보안 기록 30일 포함) · 파기 · 탈퇴 방법 · 문의처. 화면 맨 아래 링크 |
| **앱처럼 쓰기 (PWA)** | 휴대폰 홈 화면에 설치. 인터넷이 끊기면 마지막으로 받은 시세를 '오프라인' 띠와 함께 보여 준다. 아이폰은 사파리 공유 → 홈 화면에 추가 (처음 한 번 안내) |

검색은 `/api/products`로 이미 받아 둔 품종(소매 164 · 도매 130개)을 클라이언트에서 거르므로 서버 왕복이 없다.
조사가 끊긴 품종에는 `N일째 조사 없음`을 붙여 오늘 시세가 아님을 알린다.
차트는 주식처럼 상승 빨강 / 하락 파랑이고, **평년가를 청록 점선**으로 겹쳐 그린다.

고른 시장은 주소(`?market=wholesale`)와 브라우저에 기억된다 — 새로고침해도, 링크를 건네도 같은 탭으로 열린다.
도매 탭에서는 **단위를 가격 옆에 크게** 적고 위에 안내를 띄운다. 도매 배추는 `10kg(그물망 3포기)` 단위라
'1포기' 소매가와 같은 눈으로 읽으면 안 되기 때문이다. 축산물은 도매 탭에 없다(아래 함정 참고).

---

## 파일

| 파일 | 하는 일 |
|---|---|
| `backend/app.py` | FastAPI 라우트. 화면이 쓰는 것은 `/api/meta`, `/api/products`, `/api/detail`, `/api/briefing` (시세판 · 띠 · 상한가/하한가 · 포춘쿠키가 모두 이 자료를 같이 쓴다). `/api/movers`, `/api/fortune` 은 지금 화면에서 부르지 않는다. 전부 `?market=retail\|wholesale` 를 받는다 (기본 retail) |
| `backend/db.py` | PostgreSQL 조회·집계. 모든 조회가 `MARKET_TYPE` 한 시장 안에서만 돈다. 대표 등급 우선순위 `RANK_PRIORITY`도 여기 있다 |
| `backend/forecast.py` | 저장된 예측(`TBL_PRICE_FORECAST`)을 화면 · API 모양으로 (`/api/forecast`) |
| `backend/model_status.py` · `model_metrics.py` · `model_names.py` | `/api/health` 의 모델 상태 · grafana 용 모델 지표(`/metrics`) · 모델 이름을 사람이 읽는 말로 |
| `backend/api_v1.py` · `apikeys.py` | 공개 API (`/api/v1/*`) · 호출 제한 · 사용량, API 키 발급 · 폐기 (`/api/keys/*`) |
| `backend/auth.py` | 회원가입 · 로그인 · 로그아웃 · 탈퇴 (`/api/auth/*`) · 로그인 시도 제한. 다른 API 가 붙여 쓰는 `current_user` · `require_user` 의존성 (쿠키 또는 Bearer) |
| `backend/security_log.py` | **보안 기록** — 로그인 성공 · 실패 · 차단, 가입 · 탈퇴, API 키 발급 · 폐기 · 잘못된 키 · 호출 한도 초과를 JSON 한 줄씩. 서버에서는 하루 한 파일, 30일 보관 |
| `backend/log_report.py` | 접속 기록(caddy) · 보안 기록 요약 — 요청 많은 IP · 봇 · 404 훑기 · 로그인 실패 IP (`python -m backend.log_report`) |
| `backend/app_api.py` | **앱 전용 API** (`/api/app/v1/*`) — 응답 모양 고정 · Bearer 토큰 · 최소 앱 버전 |
| `frontend/privacy.html` | 개인정보처리방침 (`/privacy`) |
| `frontend/developers.html` · `developers.js` | 개발자 페이지 (`/developers`) — 키 발급 · 사용량 · 문서 |
| `frontend/index.html` | 화면 전체 (외부 리소스 0건) |
| `frontend/auth.js` · `auth.css` | 오른쪽 위 로그인 버튼과 팝업. 다른 기능이 쓰는 `window.nongsdaqAuth` |
| `backend/cart.py` | 장바구니 (`/api/cart/*`). 로그인한 회원만 쓴다 |
| `frontend/cart.js` · `cart.css` | 오른쪽 위 장바구니 버튼(로그인했을 때만)과 장바구니 패널, 상세의 '장바구니에 담기' |
| `frontend/sw.js` | 서비스 워커 — 서버가 루트 `/sw.js` 로 버전을 넣어 내보낸다. 화면 · 시세는 네트워크 먼저, 끊기면 캐시. 로그인 · 장바구니 · 키 · 공개 API 는 캐시하지 않는다 |
| `frontend/pwa.js` · `pwa.css` · `manifest.webmanifest` · `icons/` | 워커 등록 · '앱 설치' 버튼 · 오프라인 띠 · 아이폰 안내, 설치 정보와 아이콘 (`icon-1024.png` 가 원본) |
| `Caddyfile` | 서버 앞단 — HTTPS 인증서 · `/metrics` 막기 · `/grafana/` · **접속 기록**(30일, API 키 · 쿠키 · 토큰 헤더는 지움) |
| `monitoring/` | prometheus · loki · fluent-bit 설정, grafana 데이터 원본 · 대시보드 2개(운영 · 접속 · 보안 기록) |

---

## 로그인

**시세는 로그인 없이 본다.** 회원은 장바구니 · 레시피 정리처럼 '내 것'을 저장하는 기능에만 필요하다.

| | |
|---|---|
| 가입 정보 | 아이디(영문 소문자·숫자·`_` 4~20자, 대소문자 구분 없음) · 비밀번호(8~64자) · 닉네임(2~20자) |
| 비밀번호 | 표준 라이브러리 `hashlib.scrypt` 해시만 `TBL_USER` 에 저장. 원문은 어디에도 남지 않는다 |
| 로그인 유지 | `TBL_USER_SESSION` + HttpOnly 쿠키 `nongsdaq_session` (14일). 쿠키에는 무작위 토큰만 있고, DB 에는 그 SHA-256 만 둔다. 로그아웃하면 행을 지워 즉시 무효. 앱은 같은 세션을 `Authorization: Bearer <토큰>` 으로 (60일) |
| 시도 제한 | 같은 아이디로 연달아 5번 틀리면 5분, 같은 IP 로 10분 안에 20번 틀리면 그 10분이 끝날 때까지 `429` + `Retry-After`. 서버 메모리에서 센다 (`auth.LoginGuard`) |
| 탈퇴 | `DELETE /api/auth/me` (비밀번호 다시 확인 · 틀리면 403 · 시도 제한 같이). 회원 행 하나를 지우면 세션 · 장바구니 · API 키 · 사용량 · 알림 기기 · 알림 설정이 외래키 `ON DELETE CASCADE` 로 같이 지워진다 |
| API | `POST /api/auth/signup` · `POST /api/auth/login` · `POST /api/auth/logout` · `GET /api/auth/me` · `DELETE /api/auth/me` |

새 기능에서 로그인을 쓰는 법 — 자세한 예시는 `auth.py` · `auth.js` 맨 위 주석에 있다.

```python
# 서버: 로그인 안 했으면 401. 회원 번호는 user["user_no"]
@app.get("/api/cart")
def cart(user: dict = Depends(auth.require_user)): ...
```

```js
// 화면: 로그인 안 했으면 팝업을 띄우고, 로그인하면 user 를 돌려준다 (닫으면 null)
const user = await nongsdaqAuth.require();
```

개인 데이터 테이블은 `TBL_USER.USER_NO` 를 외래키로 **`ON DELETE CASCADE`** 로 건다 — 빠뜨리면 탈퇴가 실패한다
(`tests/test_pg_app_api.py` 가 TBL_USER 를 가리키는 외래키를 전부 확인한다).

---

## 장바구니

로그인하면 오른쪽 위에 **장바구니** 버튼이 생긴다. 누르면 메인 화면 위로 오른쪽에서 패널이 열린다
(휴대폰은 화면 전체). 메인 화면은 그대로다.

| | |
|---|---|
| 테이블 | `TBL_CART_ITEM` (`database/schema.sql`). 회원당 같은 품종 · 등급은 한 줄, 수량 1~99, 최대 50가지 |
| 가격 | 저장하지 않는다. 열 때마다 장보기 브리핑(`/api/briefing`)의 최신 **소매가**를 붙인다. 철 지나 조사가 끊긴 품목은 마지막 조사 가격을 '지금 조사 안 함'과 함께 보여준다 |
| 화면 | 합계 · 지난주 대비 · 평년 대비 막대, 품목마다 '사기 좋은 때 / 평소 가격 / 조금 기다려 보기'(평년 ±10%), 수량 조절 · 빼기 · 비우기, 더 담기, 묶음 담기(김장 · 아침 식탁 · 찌개거리) |
| 담는 곳 | 패널의 '더 담기', 메인 화면 품목 상세의 '장바구니에 담기'(로그인 안 했으면 로그인 창부터) |
| API | `GET /api/cart` · `POST /api/cart` · `POST /api/cart/bulk` · `PATCH /api/cart/{cart_no}` · `DELETE /api/cart/{cart_no}` · `DELETE /api/cart`. 쓰기는 바뀐 뒤의 장바구니 전체를 돌려준다 |

도매는 담지 않는다. 도매가는 10kg · 상자 단위라 장보기 합계에 섞으면 숫자가 의미를 잃는다.

```js
// 다른 화면에서 쓰기 (cart.js 는 auth.js 다음에 불러온다)
nongsdaqCart.open();                       // 패널 열기
nongsdaqCart.add(item, kind, rank, name);  // 한 품목 담기
```

---

## 앱 전용 API (`/api/app/v1`)

스토어 앱(Flutter, [docs/앱_계획.md](docs/앱_계획.md) 3단계 — **지금은 보류**, 휴대폰은 PWA 로 쓴다)을 위해 만들어 두었다.
화면용 `/api/*` 는 웹에 맞춰 언제든 바뀌지만, 스토어 앱은 옛 버전이 몇 주씩 남는다. 그래서 앱은 **응답 모양이 고정된** 이 경로만 쓴다 — 필드는 더하기만 하고,
깨야 하면 `/api/app/v2` 를 만든다. 필드 목록은 `tests/test_pg_app_api.py` 가 고정한다.

| | |
|---|---|
| 인증 | 시세는 없이. 장바구니 · 기기 · 알림 설정은 `Authorization: Bearer <토큰>` (`/auth/login` · `/auth/signup` 이 준다, 60일) |
| 앱 버전 | 앱이 `X-App-Version: 1.2.3` 을 보낸다. `.env` 의 `MIN_APP_VERSION` 보다 낮으면 **`426`** + `X-Min-App-Version` (앱이 업데이트 화면을 띄운다). 헤더가 없으면 통과 |
| 오류 | 화면용과 같은 `{"detail": "..."}` |

| 엔드포인트 | 내용 |
|---|---|
| `GET /config` | 서버 버전 · 최소/최신 앱 버전 (**버전 검사 없이** — 앱이 켜질 때 먼저) |
| `GET /briefing` · `GET /products` | 홈 화면 목록 · 검색용 품목 → 품종 (`market`) |
| `GET /items/{item}/{kind}` | 상세 — 오늘 가격 · 시점별 비교 · 차트(평년) · **1 · 2 · 4주 예측**을 한 번에 (`rank`, `days`, `market`) |
| `POST /auth/signup` · `/auth/login` · `/auth/logout` · `GET/DELETE /auth/me` | 토큰 발급 · 끊기 · 탈퇴 |
| `GET/POST/DELETE /cart` · `PATCH/DELETE /cart/{cart_no}` | 장바구니 (바뀐 장바구니 전체를 돌려준다) |
| `PUT /devices` · `DELETE /devices` (본문 `{token}`) | 알림 받을 기기(FCM 토큰) 등록 · 해제. 같은 토큰을 다른 회원이 등록하면 그 회원으로 옮긴다 |
| `GET/PUT /alerts` | 알림 설정 — 켬/끔 · 평년보다 몇 % 싸면 알릴지 (5~50, 기본 켬 · 10%). 저장만 하고 발송은 아직 없다 (3단계) |

---

## 공개 API (`/api/v1`)

외부에서 쓰는 API 다. 화면용 `/api/*` 와 **따로** 둔다 — 화면에 맞춰 바꿔도 외부 사용자의 코드가 깨지지 않게.
v1 이 살아 있는 동안 응답은 필드를 **더하기만** 한다.

| | |
|---|---|
| 개발자 페이지 | **`/developers`** — 소개 · 빠른 시작 · 키 발급/폐기 · 최근 30일 사용량 · 엔드포인트 문서 · 한도/오류. 메인 화면 오른쪽 위 `API` 버튼 (`frontend/developers.html` · `developers.js`) |
| 문서 | `/api/v1/docs` (Swagger) · `/api/v1/redoc`. 화면용 API 문서(`/docs`)는 닫았다 |
| 인증 | `X-API-Key: nsk_...` 헤더. 키는 회원만 발급 (`/api/keys`, 회원당 3개). DB 에는 SHA-256 만 둔다 |
| 한도 | 회원당 분당 60회 · 하루 1,000회 (한국 날짜). 넘으면 `429` + `Retry-After`. 남은 횟수는 `X-RateLimit-*` 헤더 |
| 응답 | `{"data": ..., "meta": {...}}` · 오류는 `{"error": {"code", "message"}}` |
| CORS | `/api/v1` 만 모든 출처 허용 (쿠키 없이 키로만) |
| 사용량 | `TBL_API_USAGE_DAILY` — (날짜 · 키 · 엔드포인트 · 상태) 마다 호출 수 · 응답 시간 합계 |

| 엔드포인트 | 내용 |
|---|---|
| `GET /api/v1/status` | 시장별 데이터 기간 · 마지막 수집 시각 (**키 없이**) |
| `GET /api/v1/items` | 품목 · 품종 · 등급 코드 (`market`, `category`) |
| `GET /api/v1/prices/latest` | 품종 · 등급마다 최신 가격 (최근 30일 안에 조사된 것) |
| `GET /api/v1/prices/history` | 한 품종의 일별 가격 (`item`, `kind`, `rank`, `start`, `end` · 최대 366일) |
| `GET /api/v1/changes` | 품목별 등락률 (`period=1d\|1w\|2w\|1m`) |
| `GET /api/v1/forecast` | 한 품종의 **1 · 2 · 4주 뒤 예상 가격** (`item`, `kind`, `rank`). `meta.model` · `model_version` 은 예측한 모델 (ID), `model_name` · `trained_on` 은 사람이 읽는 이름 · 학습 날짜 |

```bash
curl -H "X-API-Key: nsk_..." "https://hyungnss.eta.pyhub.kr/api/v1/prices/latest?item=211"
```

키 관리 API (로그인 쿠키): `GET/POST /api/keys` · `DELETE /api/keys/{key_no}` · `GET /api/keys/usage`.
코드는 `backend/api_v1.py`(공개 API · 호출 제한 · 사용량) · `backend/apikeys.py`(키).

키 발급 · 폐기 · 잘못된 키 · 한도 초과는 보안 기록에 남는다 (`backend/security_log.py`).

호출 제한은 **프로세스 메모리**에서 센다 (하루 합계는 처음 볼 때 DB 에서 이어 받는다). 서버 한 대 ·
uvicorn 프로세스 하나라 충분하다. 프로세스나 서버를 늘리면 Redis 같은 공유 저장소로 옮겨야 한다.

---

## 데이터베이스

PostgreSQL 18 (`docker compose` 의 `db` 서비스). 처음 모양은 **`database/schema.sql`**, 그 뒤 변경은
**`database/migrations/NNN_*.sql`** 이다 (아래 '마이그레이션').

`TBL_DAILY_PRICE` — **771,256행** · `2016-01-04 ~ 2026-12-10` (2026-12-11 서버 기준, `/api/v1/status`)

| 시장 | 행 | 품목 · 품종 (화면 기준) |
|---|---|---|
| 소매 | 368,746 | 100개 · 164개 (주말은 축산물만 조사) |
| 도매 | 402,510 | 78개 · 130개 (축산물 없음) |

2025-09 이전은 KAMIS 기간 API 로 채운 백필이다 (`collector/backfill.py`, `DATA_SOURCE='kamis_period'`).

| 스크립트 | 하는 일 |
|---|---|
| `database/schema.sql` | 처음 모양 (테이블 6개 · 인덱스 · 제약 · 컬럼 설명). DB 를 처음 띄울 때 자동 실행. 나머지 테이블은 마이그레이션 001~008 |
| `database/backup.sh` | 서버 DB 백업 — 매일 04:00 pg_dump → Lightsail 버킷(30일 보관), 일요일마다 임시 DB 에 복원 시험 (`.github/workflows/backup.yml`) |
| `database/transfer.py` | 로컬에서 받은 백필(가격 · 날씨 · 물가 · 예보)을 서버 DB 로 옮긴다 — `export` → `push --ssh <호스트>` → `verify`. 서버에 있는 행은 덮어쓰지 않는다 |
| `database/migrations/` · `migrate.sh` | 그 뒤 변경분. 아직 적용 안 한 것만 순서대로 적용 (`TBL_SCHEMA_MIGRATION` 에 기록) |
| `database/migrate_from_oracle.py` | v1(Oracle) 데이터를 옮기고 모든 행을 비교하는 일회용 도구 |
| `collector/loader.py` | **전체 적재** — 빈 DB 에 CSV 전량을 넣는다 |
| `collector/kamis.py` | KAMIS OpenAPI 호출·응답 해석 (소매 01 / 도매 02). 단독 실행하면 소매 하루치를 CSV 로 떨군다 |
| **`collector/upsert.py`** | **자동 수집의 본체** — 받아서 원문을 `TBL_API_RAW` 에 남기고 `INSERT ... ON CONFLICT` 로 덮어쓴다 |
| `collector/check.py` | 최근 7일 소매·도매 수집 기록 점검 (빈 날이면 경고 · 종료 코드 1) |
| `collector/weather.py` | **관측 날씨** — 기상청 ASOS 일자료, 전국 관측소 97곳 → `TBL_WEATHER_DAILY` (매일 최근 7일 · `--start` 로 백필) |
| `collector/cpi.py` | **소비자물가** — 한국은행 ECOS `901Y010` 특수분류(농축수산물 · 채소 · 과실 등 12계열, 월) → `TBL_CPI_MONTHLY` |
| `collector/predict.py` | **매일 가격 예측** — 17:30 수집 · 점검 뒤 품종 · 등급마다 1 · 2 · 4주 뒤 가격 → `TBL_PRICE_FORECAST` (배포된 LightGBM, 없거나 실패하면 blend — `ml/predict.py`). 화면용 `/api/forecast` 는 `backend/forecast.py` |
| `collector/train.py` | **예측 모델 재학습** — 매주 일 03:00 (`.github/workflows/train.yml`) 학습 → 게이트(blend 보다 나은가 · parity) → 통과하면 배포 · `rollback` · `status`. 이력 `TBL_MODEL_RUN` |
| `collector/forecast.py` | **중기예보 보관** — 기상청이 최근 24시간분만 주므로 발표(06 · 18시)마다 원문과 정리본을 쌓는다 → `TBL_FCST_*` |
| `collector/scheduler.py` | 컨테이너용 실행기 — 예보 06:40 · 날씨 11:30 · 물가 11:40 · 가격 17:30 · 예보 18:40, 늦게 켜지면 따라잡기 |
| `collector/relay.py` | KAMIS 가 서버 IP 를 막았을 때 PC 에서 받아 서버 DB 에 넣는다 (`--ssh <호스트>`, 임시 우회로 — [RUNBOOK](docs/RUNBOOK.md) 4장) |
| `collector/backfill.py` | **과거 가격 백필** — KAMIS 기간 API(품목 · 품종 · 등급별 최대 1년)로 지금 다루는 품종의 과거분을 채운다. 기존 행은 덮어쓰지 않고 `DATA_SOURCE='kamis_period'` 로 표시, 진행은 `TBL_BACKFILL_JOB` 에 남겨 이어받는다 |

| 테이블 | 담는 것 |
|---|---|
| `TBL_DAILY_PRICE` | 가격. 한 행 = (시장, 조사일, 품목, 품종, 등급). `MARKET_TYPE` 이 `소매`/`도매`. 가격 0 이하는 DB 가 거부한다 |
| `TBL_API_RAW` | KAMIS 응답 원문(JSONB). 호출 1회 = 1행. 직전 원문과 같으면 쌓지 않으므로 **KAMIS 사후 개정 이력**이 된다. 인증키는 `***` 로 가려 저장 |
| `TBL_FETCH_LOG` | 수집 이력. 시장·부류마다 1행 + 시장별 하루 요약 1행 |
| `TBL_USER` | 회원. 아이디 · scrypt 비밀번호 해시 · 닉네임 |
| `TBL_USER_SESSION` | 로그인 세션. 쿠키 토큰의 SHA-256 · 만료 시각. 회원을 지우면 같이 지워진다 |
| `TBL_CART_ITEM` | 장바구니. 회원을 지우면 같이 지워진다 |
| `TBL_PUSH_DEVICE` · `TBL_ALERT_SETTING` | 앱 알림 받을 기기(FCM 토큰 · 플랫폼 · 앱 버전) · 회원별 알림 설정 (마이그레이션 008). 회원을 지우면 같이 지워진다 |
| `TBL_API_KEY` · `TBL_API_USAGE_DAILY` | 공개 API 키(SHA-256) · (날짜 · 키 · 엔드포인트 · 상태)별 호출 수 |
| `TBL_PRICE_FORECAST` · `TBL_MODEL_RUN` | 매일 만든 1 · 2 · 4주 예측 · 매주 재학습 이력(점수 · 게이트 결과 · 배포 여부) |
| `TBL_WEATHER_STATION` · `TBL_WEATHER_DAILY` · `TBL_CPI_MONTHLY` · `TBL_FCST_*` | 날씨 관측 · 소비자물가 · 중기예보 (예측 실험용 — 운영 모델은 쓰지 않는다) |
| `TBL_BACKFILL_JOB` · `TBL_INGEST_LOG` · `TBL_SCHEMA_MIGRATION` | 백필 진행 · 날씨/물가/예보 수집 이력 · 적용한 마이그레이션 |

**평소에는 아무것도 안 해도 된다.** 서버의 `collector` 가 매일 17:30 에 수집 → 점검 → 예측까지 한다.
손으로 돌릴 일이 있으면 (서버에서는 `docker compose exec collector python -m ...`):

```
uv run python -m collector.upsert [YYYY-MM-DD] [--days N] [--market retail|wholesale|all] [--dry-run]
```

`--market` 을 안 주면 소매·도매 둘 다 받는다 (하루 = 소매 6 + 도매 6 호출).

여러 번 돌려도 중복되지 않고 값만 최신이 된다 (`ON CONFLICT DO UPDATE` + `COALESCE` 라 늦게 온 `-` 가
기존 값을 지우지도 않는다). `--days N` 은 그날부터 거슬러 N일치를 함께 요청한다.

변환 규칙(등급 `-`→`없음`, 가격 `-` · `0`→`NULL`)은 `collector/loader.py` 의 함수를 그대로 import 해 쓴다.
같은 규칙을 두 곳에 적어두면 나중에 한쪽만 고쳐져 데이터가 어긋나기 때문이다.

## 자동 수집

서버의 `collector` 컨테이너(`collector/scheduler.py`)가 한다. 늦게 켜지면 놓친 작업을 따라잡는다.

| 시각 (KST) | 작업 |
|---|---|
| 06:40 · 18:40 | 기상청 중기예보 보관 (`collector/forecast.py`) |
| 11:30 · 11:40 | 관측 날씨 · 소비자물가 (`weather.py` · `cpi.py`) |
| **17:30** | **KAMIS 소매 · 도매 가격** `--days 7` → 수집 점검(`check.py`) → 1 · 2 · 4주 예측(`predict.py`) |
| 일 03:00 | 예측 모델 재학습 → 게이트 → 배포 (GitHub Actions `train.yml` 이 서버에서 `collector.train`) |
| 04:00 | DB 백업 → 버킷 (`backup.yml`) |

17:30 인 이유는 **KAMIS 공표가 17:00** 이라서다. 그 전에 받으면 축산물밖에 값이 없다.
30분 여유를 두고, 그래도 늦게 올라온 값은 다음 날 `--days 7` 이 다시 받아 메운다.

```
docker compose logs --tail 50 collector                     # 서버에서 — 다음 작업 시각이 찍힌다
docker compose exec collector python -m collector.check     # 최근 7일 수집 점검
```

화면 위쪽 최신성 표시는 `TBL_FETCH_LOG` 를 읽는다. 수집이 조용히 죽으면
어제 값이 오늘 값처럼 보이므로, 그걸 막으려고 `/api/meta` 가 `status`·`age_minutes`·`stale` 을 같이 준다.

> 2026-11 까지는 이 PC 의 작업 스케줄러(`KAMIS_fetch_1730` → `run_fetch.bat`)가 수집했다. 서버로 옮긴 뒤 **꺼 두었다**
> (다시 켜면 로컬 DB 에 따로 쌓인다 — [RUNBOOK](docs/RUNBOOK.md) '9. PC 작업 스케줄러 끄기'). `.bat` 이 ASCII 전용인 이유는 [WORKLOG.md](docs/WORKLOG.md).

---

## 알려진 함정

- **Windows 에서 `DB_HOST=localhost` 는 느리다.** IPv6(`::1`)를 먼저 시도하는데 Docker 는 IPv4 에만
  열려 있어 접속마다 몇 초씩 멈춘다. `127.0.0.1` 로 둔다.
- **KAMIS 는 코드는 두고 이름만 바꿀 때가 있다.** 계란은 2026-10-27 부터 `특란10구` → `XL10구`.
  품목 목록을 이름까지 묶으면 한 품종이 둘로 쪼개져 옛 이름이 'N일째 조사 없음' 으로 보인다.
  그래서 (품목, 품종, 등급) **코드로 묶고 이름은 가장 최근 행의 것**을 쓴다.
- **가격 0 은 '조사 없음' 이다.** KAMIS 가 `-` 대신 0 을 줄 때가 있다(닭 절단육). 수집기가 NULL 로 바꾸고,
  DB 도 `CHECK` 로 0 이하를 거부한다.
- **비교 시점을 저장 컬럼(`PRICE_1D` 등)으로 계산하면 안 된다.** 연휴 뒤에는 비어 있다.
  그 품종의 **조사 이력에서 직전 조사일**을 찾아 쓰고, 목표 간격과 다르면 실제 날짜를 화면에 적는다.
- **조사는 평일만 있다.** '어제'가 실제로는 며칠 전일 수 있다.
- **연휴 다음 조사일은 당일가격이 거의 비어 있다.** 2026-08-17(광복절 연휴 뒤 월요일)은
  167행 중 29행만 값이 있다(결측 **82.6%**, 평소는 2~6%). 값이 있는 건 축산물뿐이고,
  원본 CSV에서부터 `-`이므로 적재 실수가 아니다.
- **비교 시점은 품목마다 다르다.** 연휴와 무관한 '한 달 전' 탭도 07-20~07-22로 갈린다.
  그래서 급등락 요약은 한 날짜가 아니라 **범위**(`prev_from`/`prev_to`)로 표시한다.
- **기본 품종은 `최근 조사일 → 최근 자료량 → 이름순`으로 고른다.** 이름순으로만 고르면
  배추가 '가을'(2025-12 이후 조사 없음)로 잡혀 8개월 전 가격을 오늘 시세처럼 보여준다.
- **급등락은 최근 3일 내 조사된 품종만 집계한다.** 철 지나 조사가 끊긴 품종이 53개인데,
  그냥 두면 몇 주 떨어진 마지막 두 관측의 변동률이 '오늘의 변동'처럼 1위로 올라온다.
- **등급 필드에 등급이 아닌 값이 20.5% 섞여 있다** (부위·원산지·제품형태).
- **평년가격은 KAMIS가 계산해 준 값이다.** 최근 5년 중 최고·최저 연도를 뺀 3개년 평균이라,
  적재는 1년치여도 화면에는 5년치 기준선이 뜬다. 다만 **명목가격이라 물가 보정이 없다.**
- **원본 CSV는 절대 덮어쓰지 않는다.** 합칠 때도 새 파일로 만들고 건수를 로그에 남긴다.
- **소매·도매는 같은 품종·등급 코드를 쓴다.** '배추 · 고랭지 · 상품' 이 양쪽에 다 있다.
  그래서 자연키에 `MARKET_TYPE` 이 들어가고, `db.py` 의 모든 조회가 시장 조건을 건다.
  하나라도 빠지면 '1포기' 소매가와 '10kg' 도매가가 한 차트·한 순위에 섞인다.
- **도매 축산물은 KAMIS 가 소매 값을 그대로 돌려준다.** `p_product_cls_code=02` 로 축산물(500)을
  요청해도 data 가 소매와 완전히 같다 (세 날짜로 확인). `collector/upsert.py` 가 같은 날 소매 응답과 비교해 같으면
  건너뛴다 — 원문만 `TBL_API_RAW` 에 남는다. KAMIS 가 따로 주기 시작하면 비교가 달라져 저절로 들어간다.
  같은 날 소매 축산물이 실패했거나 `--market wholesale` 로 돌리면 비교할 값이 없으므로 그 자리에서
  소매 축산물을 한 번 더 받아 비교한다. 그것도 실패하면 넣지 않고 ERROR 로 남긴다
  (예전에는 그대로 넣어 2026-02-15 에 도매 축산물 29행이 생겼다 — WORKLOG 2026-10-16).
- **KAMIS 응답의 `condition` 에 인증키가 그대로 돌아온다.** 원문을 저장·출력할 때는 반드시
  `collector/kamis.py` 의 `mask()` / `raw_text()` 를 거칠 것.

---

## 폴더 구조

```
project_nongsdak/
├── backend/                     FastAPI 서버 — app.py(라우트) db.py(조회) auth.py(로그인 · 탈퇴) cart.py(장바구니) app_api.py(앱 전용)
│                                api_v1.py(공개 API · 호출 제한 · 사용량) apikeys.py(API 키)
│                                security_log.py(보안 기록) log_report.py(접속 · 보안 기록 요약)
├── frontend/                    화면 — index.html · auth · cart · pwa · developers · privacy · 아이콘. 주소는 /static/...
├── collector/                   KAMIS 수집 — kamis.py(API 호출) loader.py(변환 · CSV 전체 적재)
│                                upsert.py(매일 수집 본체) check.py(수집 점검)
│                                scheduler.py(컨테이너용 작업 실행기) backfill.py(과거 가격 백필)
│                                weather.py(날씨) cpi.py(물가) forecast.py(예보 보관) ingest.py(공용)
├── database/                    schema.sql(처음 스키마) · migrations/ + migrate.sh(변경분) · migrate_from_oracle.py · oracle/(v1 DDL 보관)
├── data/raws/                   원본 CSV (수정 금지)
├── logs/                        PC 에서 돌린 수집 · 백필 로그 (커밋 안 함)
├── monitoring/                  prometheus · loki · fluent-bit 설정 · grafana 프로비저닝 · 대시보드
├── .github/workflows/           ci(시험 · 이미지 · 배포 연결) · deploy · train(매주 재학습) · backup
├── tests/                       pytest — 순수 로직 · API(가짜 DB) · 실제 PostgreSQL 시험
├── config.py                    DB 접속정보·KAMIS 인증키를 한 곳에서 읽는다 (backend · collector 공용)
├── .env                         인증키·비밀번호 (커밋 안 함 / .env.example 참고)
├── Dockerfile                   웹 · 수집기 공용 이미지 (uv 로 의존성 설치, root 아닌 사용자)
├── docker-compose.yml           db(PostgreSQL) · web · collector(서버에서만, 매일 17:30)
├── docker-compose.prod.yml      서버용 덧씌움 — caddy · 모니터링 · 기록 모아 보기, 이미지는 GHCR
├── Caddyfile                    서버 앞단 (HTTPS · 접속 기록)
├── run_fetch.bat · check_fetch.bat   예전 PC 수집 진입점 (지금은 꺼 둠, ASCII 전용)
├── README.md
├── SETUP.md                     처음 세팅하는 사람용
├── docs/WORKLOG.md              날짜별 작업 기록 (무엇을 왜 그렇게 정했는지)
├── docs/RUNBOOK.md              운영 런북 — 배포 · 되돌리기 · 장애 대응 · 보안 사고 대응 · 자주 쓰는 확인
├── docs/ML.md                   가격 예측 모델 — 결과 요약 (자세한 문서: docs/ML_*.md)
├── docs/MONITORING.md           Prometheus · Grafana · Loki
├── ml/                          예측 모델 — 운영(model · predict)은 서버, 실험(run · tune)은 PC (uv sync --group ml)
├── pyproject.toml · uv.lock      의존성 (uv 로 관리 — 설치는 `uv sync`)
└── .python-version              파이썬 3.11
```

## 실행 환경

Python 3.11 · fastapi · uvicorn · psycopg 3 (+ psycopg-pool) · pandas · LightGBM · prometheus-fastapi-instrumentator
PostgreSQL 18.7 · Docker 이미지는 `python:3.11.18-slim-bookworm` 기반 · 의존성은 uv 로 고정 (`uv.lock`)
서버: AWS Lightsail(1.9GB) · caddy 2.11 · prometheus 3.16 · grafana 13.3 · loki 3.7 · fluent-bit 5.2 — 지금 버전 **v2.12.1**

## 가격 예측 모델

품종별 1 · 2 · 4주 뒤 가격을 예측한다. 기준선(`blend`)과 LightGBM 을 시간 순서 백테스트로 비교 · 튜닝했고,
운영은 도매 **LightGBM A(가격만)**, 소매 **LightGBM A + 같은 품종의 도매 가격** — 서버가 매주 재학습하고
게이트를 넘은 모델만 배포한다 (`ml/model.py`). 모델이 없거나 실패하면 기준선 blend 로 대신 예측한다.
결과 요약은 [docs/ML.md](docs/ML.md), 전처리 · 평가 방식 · 실험 · 튜닝은 거기서 이어지는 `docs/ML_*.md`.

## 지금까지와 앞으로

- 2026-09 — KAMIS OpenAPI 자동 수집 (사람이 CSV 를 옮기던 과정이 없어짐)
- 2026-11 — Oracle XE → PostgreSQL (v2) · 컨테이너화 · CI/CD · AWS Lightsail 배포 · 백업과 복원 시험 · 모니터링
- 2026-11 — 예측 모델 서빙 · 매주 재학습 · 챔피언/도전자 게이트 · 롤백 (v2.4.0 ~ v2.8.0)
- 2026-12 — PWA(홈 화면 설치 · 오프라인) · 앱 준비(회원 탈퇴 · 개인정보처리방침 · 로그인 시도 제한 · 앱 전용 API) (v2.9.0 ~ v2.10.0)
- 2026-12 — 접속 기록 · 보안 기록 · 기록 모아 보기(Loki) · 보안 사고 대응 런북 (v2.11.0 ~ v2.12.0)

다음 후보는 예측 쪽 **더 긴 예측(몇 달)** · **품목별 모델**, 운영 쪽 **SSH · 서버 잠그기**다 ([docs/추가하면좋을것들.md](docs/추가하면좋을것들.md)).
스토어 앱(Flutter)은 보류 — 휴대폰은 PWA 로 쓴다 ([docs/앱_계획.md](docs/앱_계획.md)).
날짜별 기록과 결정 근거는 [WORKLOG.md](docs/WORKLOG.md) 에 있다.
