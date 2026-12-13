# 스마트 캠퍼스 IoT 서비스

센서 시뮬레이터가 MQTT로 보내는 데이터를 수집·저장하고, 기기 상태 판정·경보·실시간 전송·환기장치 제어를 제공하는 서비스입니다. FastAPI와 docker compose로 만듭니다.

> 데이터 수집·검증·중복 제거·저장, 기기 상태 판정, 경보 6종, 실시간 전송(SSE), 환기장치 제어, 웹 대시보드, 브로커 계정·ACL을 구현했습니다.

## 실행

Docker(compose v2)가 필요합니다. `.env` 없이 바로 뜹니다.

```bash
docker compose up -d --build
curl localhost:8000/api/v1/health
docker compose down
```

- 화면: <http://localhost:8000/>, API 문서: <http://localhost:8000/docs>
- 채점용 테스트 계정: `viewer` / `viewer-pass`, `manager` / `manager-pass`
- 값을 바꾸려면 `.env.example`을 `.env`로 복사해 수정합니다.

## 대시보드

`http://localhost:8000/` 에서 로그인합니다. 방별 최신값·상태·경보를 실시간으로 보여 주며, 환기장치 켜기·끄기 버튼은 `manager`에게만 보입니다.

- 로그인 토큰은 `sessionStorage`에 둡니다 (탭을 닫으면 사라짐).
- 실시간 연결(SSE)에는 `POST /api/v1/auth/sse-token`이 주는 5분짜리 전용 토큰을 씁니다. 이 토큰은 `/events`에만 쓸 수 있습니다.

## 테스트

앱 이미지를 만든 뒤 일회용 컨테이너에서 pytest를 실행합니다.

```bash
docker compose build app
docker compose run --rm --no-deps -e HOME=/tmp -v "$PWD/app:/src:ro" -w /src app \
  sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider tests"
```

## 확인 스크립트

스택을 띄운 뒤 저장소 루트에서 실행합니다 (표준 라이브러리만 사용).

```bash
python3 tools/check_readings.py check              # 전 기기: 중복 seq · 정렬 · 범위 밖 값
python3 tools/check_readings.py snap A.json        # 시작 시점 seq 기록
python3 tools/check_readings.py snap B.json        # 끝 시점 seq 기록 → 15초 뒤
python3 tools/check_readings.py rate A.json B.json # 기기별 저장률
```

경보 대조와 SSE 지연은 아래 스크립트로 확인합니다.

```bash
python3 tools/check_alerts.py capture 600 raw.jsonl   # 600초 동안 원본 MQTT 기록
python3 tools/check_alerts.py compare raw.jsonl       # 정답 구간과 /alerts 대조
python3 tools/check_sse.py 180                        # 180초 동안 SSE 지연·형식·중복
```

개발 중 시뮬레이터를 다시 만들면 `seq`가 1부터 다시 시작하므로 `docker compose down -v`로 DB도 비웁니다.

## 폴더 구조

| 경로 | 내용 | 상태 |
|---|---|---|
| `docs/` | 설계, 사용법, 운영 문서를 두는 곳 | 안내 파일만 있음 |
| `app/` | FastAPI 앱 (수집, API, 화면, 테스트) | 있음 |
| `mosquitto/` | MQTT 브로커 설정 | 있음 |
| `sensor-sim/` | 과제에서 제공한 센서 시뮬레이터 (수정하지 않음) | 있음 |
| `compose.yaml` | 전체 서비스 구성 | 있음 |
| `sim.yaml` | 시뮬레이터 기기 구성 | 있음 |
| `grading.json` | 자동 채점 설정 | 있음 |
| `.env.example` | 환경 변수 예시 | 있음 |
| `tools/` | 확인용 스크립트 (앱과 분리) | 있음 |
| `AI_LOG.md` | AI 사용 기록 | 있음 |
