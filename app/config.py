"""환경 변수에서 읽는 설정."""
import os
import secrets
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    mqtt_host: str
    mqtt_port: int
    mqtt_prefix: str
    mqtt_user: str
    mqtt_pw: str
    jwt_secret: str
    jwt_ttl_seconds: int
    viewer_pw: str
    manager_pw: str
    db_path: str


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        mqtt_host=env.get("MQTT_HOST", "mosquitto"),
        mqtt_port=int(env.get("MQTT_PORT", "1883")),
        mqtt_prefix=env.get("MQTT_PREFIX", ""),
        mqtt_user=env.get("MQTT_USER", ""),
        mqtt_pw=env.get("MQTT_PW", ""),
        # 비어 있으면 시작할 때마다 새로 만든다. 재시작하면 기존 토큰은 무효가 된다.
        jwt_secret=env.get("JWT_SECRET") or secrets.token_urlsafe(48),
        jwt_ttl_seconds=12 * 60 * 60,
        viewer_pw=env.get("VIEWER_PW", ""),
        manager_pw=env.get("MANAGER_PW", ""),
        db_path=env.get("DB_PATH", "/data/app.db"),
    )


settings = load_settings()
