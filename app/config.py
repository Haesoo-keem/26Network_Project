"""환경 변수에서 읽는 설정."""
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("config")
SECRET_FILE = "jwt_secret"
MIN_SECRET_LENGTH = 32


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
    student_id: str = ""


def load_or_create_secret(path: Path) -> str:
    """저장해 둔 JWT 키를 읽고, 없으면 무작위로 만들어 저장한다 (재시작해도 토큰이 유지된다)."""
    try:
        saved = path.read_text().strip()
        if len(saved) >= MIN_SECRET_LENGTH:
            return saved
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("JWT 키 파일을 읽지 못함: %s", type(e).__name__)
    secret = secrets.token_urlsafe(48)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secret)
        os.replace(tmp, path)
    except OSError as e:
        log.warning("JWT 키를 저장하지 못함 (재시작하면 토큰이 무효): %s", type(e).__name__)
    return secret


def load_settings() -> Settings:
    env = os.environ
    db_path = env.get("DB_PATH", "/data/app.db")
    return Settings(
        mqtt_host=env.get("MQTT_HOST", "mosquitto"),
        mqtt_port=int(env.get("MQTT_PORT", "1883")),
        mqtt_prefix=env.get("MQTT_PREFIX", ""),
        mqtt_user=env.get("MQTT_USER", ""),
        mqtt_pw=env.get("MQTT_PW", ""),
        # 비어 있으면 무작위로 만들어 DB 와 같은 볼륨에 둔다. 볼륨을 지우면 새 키가 된다.
        jwt_secret=env.get("JWT_SECRET") or load_or_create_secret(Path(db_path).parent / SECRET_FILE),
        jwt_ttl_seconds=12 * 60 * 60,
        viewer_pw=env.get("VIEWER_PW", ""),
        manager_pw=env.get("MANAGER_PW", ""),
        db_path=db_path,
        student_id=env.get("STUDENT_ID", ""),
    )


settings = load_settings()
