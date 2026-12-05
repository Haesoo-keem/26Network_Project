# 스마트 캠퍼스 IoT 서비스

센서 시뮬레이터가 MQTT로 보내는 데이터를 수집·저장하고, 기기 상태 판정·경보·실시간 전송·환기장치 제어를 제공하는 서비스입니다. FastAPI와 docker compose로 만듭니다.

> 구현 중입니다. 지금은 전체 서비스 기동, health, 로그인·권한 검사까지 됩니다. 수집·저장·경보 등은 아직 없습니다.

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

## 테스트

앱 이미지를 만든 뒤 일회용 컨테이너에서 pytest를 실행합니다.

```bash
docker compose build app
docker compose run --rm --no-deps -v "$PWD/app:/src:ro" -w /src app \
  sh -c "pip install -q -r requirements-dev.txt && python -m pytest -q -p no:cacheprovider tests"
```

## 폴더 구조

| 경로 | 내용 | 상태 |
|---|---|---|
| `docs/` | 설계, 사용법, 운영 문서 | 있음 |
| `app/` | FastAPI 앱 (수집, API, 화면, 테스트) | 있음 |
| `mosquitto/` | MQTT 브로커 설정 | 있음 |
| `sensor-sim/` | 과제에서 제공한 센서 시뮬레이터 (수정하지 않음) | 있음 |
| `compose.yaml` | 전체 서비스 구성 | 있음 |
| `sim.yaml` | 시뮬레이터 기기 구성 | 있음 |
| `grading.json` | 자동 채점 설정 | 있음 |
| `.env.example` | 환경 변수 예시 | 있음 |
| `AI_LOG.md` | AI 사용 기록 | 있음 |
