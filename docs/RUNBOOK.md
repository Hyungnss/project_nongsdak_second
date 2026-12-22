# 운영 런북

서버(AWS Lightsail, 시드니) 배포 · 되돌리기 · 장애 대응 절차. 명령은 그대로 따라 칠 수 있게 적는다.

| | |
|---|---|
| 서비스 | https://hyungnss.eta.pyhub.kr (caddy → web) · 공개 API `/api/v1` · 개발자 `/developers` |
| 서버 폴더 | `/srv/nongsdak` — compose 파일 · Caddyfile · `database/` · `.env`(배포가 Secrets 로 매번 새로 씀) |
| 접속 | `ssh AWS_HG` (PC 의 `~/.ssh/config`) · 비상시 Lightsail 콘솔의 브라우저 SSH (22번) |
| 컨테이너 | `caddy` · `web` · `collector` · `db` (`docker compose ps`) |
| 배포 | `v*` 태그 → `ci.yml`(시험 · 이미지 · Release) → `deploy.yml`(서버 runner) |
| 백업 | 매일 04:00 KST `backup.yml` → `s3://hyungnss-nongsdak/backup/` (30일) · 일요일 복원 시험 |

서버에서 `cd /srv/nongsdak` 뒤에는 `docker compose` 만 치면 된다 — `.env` 의 `COMPOSE_FILE` 이 운영용 두 파일을 함께 쓴다.

---

## 1. 평소 배포

1. 기능 브랜치 → PR → CI 통과 → 머지 (머지만으로는 배포되지 않는다)
2. main 에서 버전 올리기
   ```
   # pyproject.toml 의 version 을 바꾼 뒤
   uv lock
   git commit -am "vX.Y.Z — 요약" && git push
   ```
3. main CI 통과를 본 뒤 태그
   ```
   git tag vX.Y.Z && git push origin vX.Y.Z
   ```
4. Actions 에서 `ci` 의 **서버 배포** 까지 초록인지 본다. 배포 작업이 스스로 확인하는 것:
   - DB 마이그레이션 (`database/migrate.sh`) — 새 버전을 띄우기 **전에**
   - `https://<도메인>/api/health` 200 · 응답의 `version` 이 태그와 같은지
   - 응답의 `status` 가 `degraded` 면 경고(배포는 계속) — 시장마다 `model.<시장>.problems` 에 이유가 있다 (아래 장애 대응)
   - http → https 이동
5. 바깥에서 한 번 더
   ```
   curl -s https://hyungnss.eta.pyhub.kr/api/health
   ```

배포 중 실패하면 옛 버전이 계속 돈다 (마이그레이션에서 멈추면 새 버전은 뜨지 않는다).

---

## 2. 되돌리기

### 앱만 이전 버전으로
Actions → **deploy** → Run workflow → 버전에 `2.2.0` 처럼 이전 버전.
GHCR 에 남아 있는 이미지를 다시 띄운다. 2.1.0 이하는 `/api/health` 에 버전이 없어 확인을 건너뛴다(경고만).

마이그레이션은 **더하기만** 하므로(테이블 · 열 추가) 옛 코드가 새 DB 에서 그대로 돈다. DB 를 되돌릴 필요는 보통 없다.

### 예측 모델만 이전 버전으로
Actions → **train** → Run workflow → action `rollback`, market `소매` 또는 `도매` (to 를 비우면 바로 이전 버전).
`current.json` 만 이전 버전을 가리키게 하고 바로 예측을 다시 만든다. 자세히는 [ML_서빙](ML_서빙.md) '롤백'.

### DB 를 백업 시점으로
데이터가 망가졌을 때만. 서버에서:
```
cd /srv/nongsdak
aws s3 ls s3://hyungnss-nongsdak/backup/ --recursive | tail -5          # 백업 고르기
aws s3 cp s3://hyungnss-nongsdak/backup/2026/11/nongsdak_YYYYMMDD_0400.dump /tmp/x.dump
docker compose stop web collector                                        # 쓰는 쪽을 멈추고
docker compose exec -T db sh -c 'pg_restore --clean --if-exists --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < /tmp/x.dump
docker compose start web collector
rm /tmp/x.dump
```
표 하나만: `pg_restore` 에 `-t tbl_user` 를 더한다. 백업 뒤에 수집된 날은 `collector` 가 다음 실행 때 최근 7일을 다시 받아 메운다.

---

## 3. 자주 쓰는 확인

```
cd /srv/nongsdak
docker compose ps                                           # 상태 · healthy
docker compose logs --tail 50 collector                     # 수집기 (다음 작업 시각이 찍힌다)
docker compose logs --tail 50 web
docker compose exec db psql -U nongsdak -d nongsdak         # DB (비밀번호 없이)
docker compose exec collector python -m collector.check     # 최근 7일 가격 수집 점검
docker compose exec collector python -m collector.quality   # 품질 점검 (가격 · 날씨 · 물가)
free -h ; df -h /                                           # 메모리 · 디스크
```

수집 작업을 지금 한 번 돌리기 (예약 시각을 기다리지 않고):
```
docker compose exec collector python -m collector.scheduler --once            # 가격 → 점검 → 예측
docker compose exec collector python -m collector.predict                     # 예측만 다시 (가격을 손으로 고친 뒤 등)
docker compose exec collector python -m collector.scheduler --once weather    # weather · cpi · forecast_am · forecast_pm
docker compose exec collector python -m collector.train status                # 지금 쓰는 예측 모델 (소매 · 도매)
docker compose exec collector python -m collector.train                       # 모델 재학습 → 게이트 → 배포 (보통은 Actions > train)
```

---

## 4. 장애 대응

| 증상 | 먼저 볼 것 | 조치 |
|---|---|---|
| 사이트가 안 열림 | `docker compose ps` · `logs caddy` · `logs web` | 멈춘 컨테이너 `docker compose up -d`. 인증서 오류면 caddy 로그 (`caddy_data` 볼륨은 지우지 않는다 — 발급 횟수 제한) |
| `/api/health` 503 | `logs db` · `df -h` | DB 가 죽었거나 디스크가 찼다 |
| `/api/health` 의 `status: degraded` | 응답의 `model.retail` · `model.wholesale` 의 `problems` | 200 은 그대로다 (서비스는 돈다). '예측이 최근 가격을 따라오지 못함' · 'N일째 새로 나오지 않음' → 아래 '예측이 안 바뀜'. 'blend 로 예측 중' → 아래 '예측이 blend 로 나옴'. 긴 연휴(설 · 추석)에는 도매 휴장으로 'N일째' 가 뜰 수 있다. 1분 캐시라 고친 뒤 1분 뒤에 바뀐다 |
| 예측이 안 바뀜 · 빈 목록 | `SELECT MAX(base_date), model_version, COUNT(*) FROM tbl_price_forecast GROUP BY 2` · `logs collector` | 예측은 17:30 가격 작업의 마지막 단계다. 철 지난 품종(7일 넘게 조사 없음)은 일부러 예측하지 않는다 (빈 목록). 급하면 `collector.predict` |
| 가격이 안 바뀜 | `logs collector` · `collector.check` | KAMIS 장애면 다음 날 7일치를 다시 받아 메운다. 급하면 `--once` |
| 가격 수집이 전부 **406** (KAMIS 방화벽이 서버 IP 차단) | `SELECT left(message,60), COUNT(*) FROM tbl_fetch_log WHERE status='ERROR' AND fetched_at > now()-interval '1 day' GROUP BY 1` | KAMIS 에 차단 해제를 문의한다. 풀릴 때까지 **PC 에서** 매일 17:45 이후 `uv run python -m collector.relay --ssh AWS_HG` (받기 → 서버 반영 → 점검 → 예측). 7일 넘게 비었으면 `--days` 를 늘린다 |
| 날씨 · 물가 수집 실패 | `TBL_INGEST_LOG` 의 ERROR 행 | 키 만료(공공데이터포털 활용기간 · ECOS) → Secrets 갱신 후 재배포 |
| **예보가 빠짐** | `SELECT TM_FC, COUNT(*) FROM TBL_FCST_RAW GROUP BY 1 ORDER BY 1 DESC LIMIT 5` | 기상청은 **최근 24시간분만** 준다 — 24시간 안이면 `--once forecast_am` 으로 메운다. 지나면 되살릴 수 없다 |
| 백업 실패 (Actions 빨간불) | backup 작업 로그 | 버킷 연결(Lightsail 리소스 액세스) · 디스크 · `aws s3 ls s3://hyungnss-nongsdak` |
| 모델 학습 실패 · 배포 안 됨 (train 빨간불) | train 작업 로그 · `SELECT model_version, passed, reason FROM tbl_model_run ORDER BY trained_at DESC LIMIT 4` | 게이트에서 떨어졌으면 지금 모델이 그대로 쓰인다 (서비스 영향 없음). 이유가 'blend 보다 나쁨' 이면 최근 가격 이상 여부(`collector.quality`). 메모리 부족(Killed)이면 `free -h` |
| 새 모델이 '챔피언보다 나쁨' 으로 배포 안 됨 | `SELECT model_version, score, blend_score, champion_version, champion_score, reason FROM tbl_model_run ORDER BY trained_at DESC LIMIT 4` | 지금 모델이 그대로 쓰인다 (서비스 영향 없음). 같은 방법이면 점수가 같아 걸리지 않으므로, 설정 · 입력(도매 특성 등)을 바꾼 배포라는 뜻 — 바꾼 방법이 최근 8주에서 지금보다 나빴다. 바꾼 쪽을 다시 검토하거나 그대로 둔다. 일부러 바꿔야 하면 rollback 처럼 `current.json` 을 손으로 옮긴다 (`collector.train rollback --to <버전>`) |
| 예측이 blend 로 나옴 | `logs collector` 의 'LightGBM 예측 실패' · `collector.train status` | 모델 파일 문제면 rollback 또는 Actions > train 재학습. 볼륨이 지워졌으면 버킷 `models/` 에서 되살리거나 재학습 |
| 메모리 부족 | `free -h` · `docker stats --no-stream` | 스왑 2GB 가 있다. 계속 모자라면 인스턴스 요금제를 올린다 |
| 회원이 '비밀번호를 여러 번 틀렸어요' 로 로그인 못 함 (429) | 응답의 `Retry-After` | 정상 동작이다 — 아이디는 5분, IP 는 10분 뒤 풀린다. 급하면 `docker compose restart web` (메모리에서 세므로 재시작하면 풀린다) |
| 누가 긁어 가는지 · 공격이 의심됨 | grafana **농스닥 접속 · 보안 기록** · `docker compose exec web python -m backend.log_report` (`--days 7` · `--ip <IP>`) | 아래 **5. 보안 사고 대응** |
| 옛 앱을 끊어야 함 (API 를 깨는 변경) | `curl -s https://<도메인>/api/app/v1/config` | 새 버전이 스토어에 퍼진 뒤 서버 `.env` 의 `MIN_APP_VERSION` 을 올리고 `docker compose up -d web`. 그보다 낮은 앱은 426 을 받고 업데이트 화면을 띄운다. 될 수 있으면 깨지 말고 `/api/app/v2` 를 새로 만든다 |

---

## 5. 보안 사고 대응

**순서는 언제나 같다: ① 막는다 → ② 기록을 지킨다 → ③ 범위를 본다 → ④ 되살린다 → ⑤ 적어 둔다.**
막기 전에 원인을 다 알 필요는 없다. 기록(접속 · 보안 기록)은 30일 뒤 지워지므로, 사고면 그 전에 내려받아 둔다.

### 어디서 보나

| 무엇 | 어디 |
|---|---|
| 한눈에 | grafana → **농스닥 접속 · 보안 기록** 대시보드 ([MONITORING](MONITORING.md) '기록 모아 보기') |
| 서버에서 요약 | `docker compose exec web python -m backend.log_report --days 7` · 한 IP 는 `--ip 1.2.3.4` |
| 원본 | 접속 기록 `caddy_logs` 볼륨 `access.log` · 보안 기록 `security_logs` 볼륨 `security-YYYY-MM-DD.log` |
| 보안 사건 이름 | `login_ok` · `login_failed`(`known_id` 가 false 면 없는 아이디) · `login_blocked` · `signup` · `account_deleted` · `api_key_created` · `api_key_revoked` · `api_key_invalid` · `api_limited` |

**기록 지키기** (사고라고 판단하면 가장 먼저 — 30일이 지나면 사라진다):
```
cd /srv/nongsdak && d=/tmp/incident_$(date +%Y%m%d_%H%M) && mkdir -p $d
docker compose cp caddy:/var/log/caddy $d/caddy
docker compose cp web:/app/logs/security $d/security
docker compose logs --no-color web > $d/web.log            # 배포하면 지워지는 프로그램 로그
tar czf $d.tgz -C /tmp $(basename $d) && aws s3 cp $d.tgz s3://hyungnss-nongsdak/incident/
```
PC 로 가져오려면 PC 에서 `scp 'AWS_HG:/tmp/incident_*.tgz' .`. 다 끝나면 서버의 `/tmp` · 버킷 `incident/` 도 지운다 (개인정보가 들어 있다).

### IP 막기 (공통)

Lightsail 방화벽은 '허용' 목록만 있어 특정 IP 를 막을 수 없다 → caddy 에서 막는다. `Caddyfile` 의 사이트 블록 맨 위(`encode` 다음, `@metrics` 앞)에:
```
	@blocked remote_ip 1.2.3.4 5.6.7.0/24
	handle @blocked {
		abort
	}
```
`handle` 은 적힌 순서대로 하나만 돌기 때문에 **맨 앞**이어야 한다. `abort` 는 응답 없이 연결을 끊는다 (로컬에서 확인함).
- 급할 때: 서버의 `/srv/nongsdak/Caddyfile` 을 고치고 `docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile` (끊김 없음).
  **다음 배포가 저장소의 Caddyfile 로 덮어쓰므로** 같은 내용을 저장소에도 PR 로 넣는다.
- 평소: 저장소에서 고쳐 PR → 태그 배포.
- 풀 때는 그 줄을 지우고 같은 방법으로. 막은 IP · 날짜 · 이유를 아래 '사고 기록'에 남긴다.

### 상황별

| 상황 | 알아보는 법 | 할 일 |
|---|---|---|
| **누가 대량으로 긁어 감** (크롤링) | 대시보드 '요청이 많은 IP' · '프로그램으로 보이는 User-Agent'. `log_report --ip <IP>` 로 분당 요청 · 본 주소 | 검색 엔진 봇(Googlebot · Bingbot · Yeti(네이버))은 정상 — 막지 않는다. 시세를 통째로 가져가는 스크립트면 공개 API(`/developers`, 하루 한도 있음)를 쓰라는 뜻으로 막는다. 사이트가 느려질 만큼이면 바로 'IP 막기' |
| **취약점 훑기** (`/wp-login.php` · `/.env` · `/.git/` 404) | 대시보드 '없는 주소(404)' | 이 서비스에는 없는 주소라 404 로 끝난다 — 보통 할 일 없음. 같은 IP 가 수천 번이면 'IP 막기'. **2xx 로 끝난 이상한 주소가 있으면** 바로 확인 (그 주소가 실제로 무엇을 내주는지) |
| **비밀번호 대입 공격** | '보안 사건' 의 `login_failed` · `login_blocked` 급증, '실패 · 차단이 많은 IP' | 아이디 5번 → 5분, IP 20번/10분 → 차단은 자동이다 (`auth.LoginGuard`). 한두 IP 면 'IP 막기'. 많은 IP 에서 오면(분산) 막기보다 **성공한 로그인**이 있는지 본다: `{job="security", event="login_ok"}` 에서 실패가 몰린 시간대 · IP → 있으면 아래 '계정 도용' |
| **계정 도용 의심** (모르는 IP 의 `login_ok`, 회원 신고) | `{job="security"} \| json \| user_no="12"` — 그 회원의 로그인 IP · 시각 | ① 그 회원의 세션을 모두 끊는다 (아래 SQL) ② API 키도 폐기 ③ 비밀번호를 바꿀 화면이 아직 없다 → 회원에게 탈퇴 후 재가입을 안내하거나, 급하면 비밀번호 해시를 무작위로 바꿔 잠근다 (아래 SQL) ④ 그 회원의 장바구니 · 키 사용량에 이상한 변경이 있는지 |
| **API 키 유출 · 남용** | '보안 사건' 의 `api_limited` 급증 (`key_no` 가 찍힌다), 키 주인 신고 | 키 주인이 `/developers` 에서 폐기하면 바로 끊긴다. 급하면 아래 SQL 로 폐기. 남용이 한 IP 면 'IP 막기'도 |
| **서버 비밀값 유출** (`.env` · GitHub Secret 이 밖으로 나감) | 커밋 · 로그 · 스크린샷에 값이 보임 | 아래 '비밀값 바꾸기'. 저장소에 커밋됐으면 기록에서 지우는 것보다 **값을 바꾸는 게 먼저** (이미 복사됐다고 본다 — 공개 저장소) |
| **서버 침입 의심** (모르는 프로세스 · 컨테이너 · SSH 로그인, 바뀐 파일) | `last -20` · `sudo journalctl -u ssh --since "-2d" \| grep Accepted` · `docker ps -a` · `ps aux --sort=-%cpu \| head` · `sudo ls -la /root/.ssh ~/.ssh` | ① Lightsail 콘솔에서 **스냅숏**부터 (증거 보존) ② 기록 지키기 ③ 침입이 확실하면 그 서버는 고치지 않고 **새 인스턴스로 옮긴다**: 새 서버 → runner 등록 → 백업에서 DB 복원(2장) → 모든 비밀값 바꾸기 → DNS 를 새 IP 로 → 옛 서버 정지 ④ 회원 정보가 나갔을 수 있으면 아래 '개인정보 유출' |

자주 쓰는 SQL (`docker compose exec db psql -U nongsdak -d nongsdak`):
```sql
SELECT user_no, login_id, nickname, created_at, last_login_at FROM tbl_user WHERE login_id = '아이디';
DELETE FROM tbl_user_session WHERE user_no = 12;                                   -- 웹 · 앱 로그인 모두 끊기
UPDATE tbl_api_key SET revoked_at = now() WHERE user_no = 12 AND revoked_at IS NULL; -- 그 회원 키 모두 폐기
UPDATE tbl_api_key SET revoked_at = now() WHERE key_no = 34;                        -- 키 하나만
UPDATE tbl_user SET password_hash = 'locked$' || md5(random()::text) WHERE user_no = 12;  -- 로그인 잠금 (어떤 비밀번호도 맞지 않는다)
```

### 비밀값 바꾸기

모두 GitHub → Settings → Secrets and variables → Actions 에 있고, 배포가 서버 `.env` 에 쓴다. 바꾼 뒤 **다시 배포**해야 서버에 들어간다 (Actions → deploy → 지금 버전으로 Run workflow).

| 비밀값 | 바꾸는 법 |
|---|---|
| `KAMIS_CERT_KEY` · `KAMIS_CERT_ID` · `DATA_GO_KR_KEY` · `ECOS_KEY` | 각 사이트(KAMIS · 공공데이터포털 · 한국은행 ECOS)에서 재발급 → Secret 바꾸기 → 배포 |
| `GRAFANA_ADMIN_PASSWORD` | Secret 바꾸기 + 서버에서 `docker compose exec grafana grafana cli admin reset-admin-password '새값'` (Secret 만 바꾸면 반영 안 됨 — MONITORING '처음 한 번') |
| `DB_PASSWORD` | DB 는 바깥에 열려 있지 않아 급하지 않다. 바꾸려면 ① `docker compose exec db psql -U nongsdak -d nongsdak -c "ALTER USER nongsdak PASSWORD '새값'"` ② 곧바로 Secret 바꾸기 → 배포 (그 사이 1~2분 web · collector 가 새 연결을 못 맺는다) |
| SSH 키 | Lightsail 콘솔 → 계정 → SSH 키에서 새 키, 서버 `~/.ssh/authorized_keys` 에서 옛 키 줄 지우기 |
| 회원 세션 전체 (토큰 탈취 의심) | `TRUNCATE tbl_user_session;` — 모든 회원이 다시 로그인한다 |

### 개인정보 유출

회원 정보(아이디 · 닉네임 · 비밀번호 해시 · 장바구니)나 기록(IP)이 밖으로 나갔다고 판단되면 — 비밀번호는 원문이 없고 scrypt 해시라 바로 쓰이지는 않지만, 유출로 본다.
- **72시간 안에** 회원에게 알린다. 회원 연락처를 받지 않으므로 사이트 첫 화면 · `/privacy` 에 공지한다 (무엇이 · 언제 · 어떻게 나갔는지, 한 일, 회원이 할 일 — 같은 비밀번호를 쓰는 다른 사이트의 비밀번호 바꾸기, 문의처).
- 해킹처럼 밖에서 불법으로 접근해 나갔거나 1천 명 이상이면 개인정보보호위원회 · KISA 에도 72시간 안에 신고해야 한다 (개인정보 포털 privacy.go.kr, 상담 118). **기준은 그때 법령을 다시 확인한다.**
- 막고 나서 할 것: 원인 고치기 → 모든 세션 끊기(`TRUNCATE tbl_user_session`) → 비밀값 바꾸기.

### 사고 기록

끝나면 [WORKLOG](WORKLOG.md) 에 남긴다: 언제 알았나 · 무엇이 일어났나 · 막은 것(IP · 키 · 세션) · 원인 · 다시 안 일어나게 바꾼 것.
`Caddyfile` 에 막은 IP 는 이유와 날짜를 주석으로 함께 적는다.

---

## 6. v2.3.0 배포 (2026-11-19 · 한 번만)

v2.3.0 은 평소보다 손이 더 간다: 마이그레이션 003 · 004, 로컬에서 받은 백필 약 110만 행 이전, 수집 작업이 1개에서 5개로.
**순서가 중요하다** — 테이블(마이그레이션)이 생긴 뒤에 데이터를 옮긴다.

### 준비 (PC)
- [ ] 로컬 가격 백필 완료 (`uv run python -m collector.backfill --status` — 오류 구간 0)
- [ ] 소매 품질 점검 (`uv run python -m collector.quality --only price --market 소매`)
- [ ] 브랜치 3개가 main 위에 있다 (`feat/backfill` → `feat/ingest-weather-cpi`, `feat/ml-baseline`)
- [ ] GitHub Secrets 에 `DATA_GO_KR_KEY` · `ECOS_KEY` (deploy 가 없으면 멈춘다)

### 순서
| # | 할 일 | 확인 |
|---|---|---|
| 1 | PR `feat/backfill` → 머지 | CI 초록 |
| 2 | PR `feat/ingest-weather-cpi` (base 를 main 으로) → 머지 | CI 초록 (compose 작업이 마이그레이션 003 · 004 를 두 번 적용해 본다) |
| 3 | PR `feat/ml-baseline` → 머지 | CI 초록 (ml 그룹은 서버 이미지에 안 들어간다) |
| 4 | `pyproject.toml` 2.3.0 · `uv lock` · 커밋 · push → main CI | |
| 5 | `git tag v2.3.0 && git push origin v2.3.0` | 서버 배포 로그에 `적용: 003_price_backfill` · `적용: 004_weather_cpi_forecast` · `버전: 2.3.0` |
| 6 | 서버 수집기가 작업 5개로 떴는지 `docker compose logs --tail 5 collector` | `forecast_am 06:40 · weather 11:30 · cpi 11:40 · price 17:30 · forecast_pm 18:40` |
| 7 | PC 에서 데이터 이전 | 아래 |
| 8 | 화면 · API 확인 | 아래 |
| 9 | (17:30 서버 가격 수집을 본 뒤) PC 작업 스케줄러 끄기 | 아래 |

### 7. 데이터 이전 (PC, Git Bash)
```
uv run python database/transfer.py export                  # 로컬 → logs/transfer/*.csv.gz (최신으로 다시)
uv run python database/transfer.py push --ssh AWS_HG        # 표마다 '새로 들어간 행'
uv run python database/transfer.py verify --ssh AWS_HG      # 표마다 로컬 · 서버 행 수 + 내용 해시
```
- 서버에 이미 있는 행은 건너뛴다 — 몇 번 다시 돌려도 결과가 같다. 표마다 한 트랜잭션.
- `verify` 에서 날씨 · 예보가 **서버가 더 많음** 이면 정상이다 (배포 뒤 서버가 직접 받은 날).
- 예보는 로컬에서 받아 둔 발표분까지 옮겨진다 — 배포 전 18시 발표분을 로컬에 받아 뒀다면 그것도.

### 8. 확인
```
curl -s https://hyungnss.eta.pyhub.kr/api/v1/status         # retail.earliest_date 가 2016-…
curl -s -o /dev/null -w "%{time_total}s\n" https://hyungnss.eta.pyhub.kr/api/briefing   # 0.5초 안팎
ssh AWS_HG 'cd /srv/nongsdak && docker compose exec -T db psql -U nongsdak -d nongsdak -c "SELECT version, name FROM tbl_schema_migration ORDER BY 1"' 
ssh AWS_HG 'free -h; df -h /'
```

### 9. PC 작업 스케줄러 끄기
서버 `price` 작업이 17:30 에 돈 것을 본 뒤 (`docker compose logs collector` · `collector.check`).
PC 의 관리자 PowerShell 에서:
```
schtasks /Change /TN KAMIS_fetch_1730 /DISABLE
schtasks /Query /TN KAMIS_fetch_1730 /FO LIST | findstr 상태
```
다시 켤 때는 `/ENABLE`. 이 뒤로 최신 데이터는 서버에만 있다 — 백업은 버킷이 맡는다.

### 실패하면
| 어디서 | 조치 |
|---|---|
| 1~4 (머지 · CI) | 서버는 그대로 — 고쳐서 다시 |
| 5 마이그레이션 | 옛 버전(2.2.0)이 계속 돈다. 로그의 SQL 오류를 고쳐 v2.3.1 |
| 5 새 버전 기동 · 확인 | Actions → deploy → 2.2.0 (2절). 마이그레이션은 더하기라 그대로 둬도 된다 |
| 7 이전 | 실패한 표만 다시 `push` (덮어쓰지 않는다) |
| 8 화면이 느림 | `collector.quality` 와 별개로 `docker stats` · 인덱스 확인 |
