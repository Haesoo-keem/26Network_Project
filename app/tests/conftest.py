import os
import sys
from pathlib import Path

# 설정은 import 시점에 읽으므로 앱 모듈보다 먼저 환경 변수를 준다
os.environ["VIEWER_PW"] = "viewer-test-pw"
os.environ["MANAGER_PW"] = "manager-test-pw"
os.environ["JWT_SECRET"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
