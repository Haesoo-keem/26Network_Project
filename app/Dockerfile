FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 일반 사용자로 실행한다. /data 는 DB 와 JWT 키를 두는 곳이라 이 사용자가 써야 한다
# (새 named volume 은 이미지의 /data 소유자를 그대로 가져간다).
RUN useradd --system --uid 10001 --no-create-home app \
 && mkdir -p /data && chown app:app /data
USER app

# worker 는 1개로 둔다. 무작위 JWT 키와 메모리 상태가 worker 마다 달라지면 안 된다.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
