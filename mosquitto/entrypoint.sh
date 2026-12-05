#!/bin/sh
# 컨테이너가 시작할 때 환경 변수로 계정 파일(passwd)을 만들고 브로커를 실행한다.
# 저장소에는 만드는 방법만 두고 passwd 는 두지 않는다.
set -e
F=/mosquitto/data/passwd

: "${SIM_PW:?SIM_PW 환경 변수가 필요합니다}"
: "${BRIDGE_PW:?BRIDGE_PW 환경 변수가 필요합니다}"
: "${GRADER_PW:?GRADER_PW 환경 변수가 필요합니다}"

rm -f "$F"
mosquitto_passwd -c -b "$F" sim    "$SIM_PW"
mosquitto_passwd    -b "$F" bridge "$BRIDGE_PW"
mosquitto_passwd    -b "$F" grader "$GRADER_PW"
chown mosquitto:mosquitto "$F" 2>/dev/null || true
chmod 0600 "$F"

exec mosquitto -c /mosquitto/config/mosquitto.conf
