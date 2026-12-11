import os
import sys
import tempfile
from pathlib import Path

# 설정은 import 시점에 읽으므로 앱 모듈보다 먼저 환경 변수를 준다
os.environ["VIEWER_PW"] = "viewer-test-pw"
os.environ["MANAGER_PW"] = "manager-test-pw"
os.environ["JWT_SECRET"] = ""
# 시험용 DB 는 임시 폴더에 둔다. MQTT 수집은 시작하지 않는다.
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="app-test-"), "app.db")
os.environ["MQTT_PREFIX"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
