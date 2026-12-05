FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# worker 는 1개로 둔다. 무작위 JWT 키와 메모리 상태가 worker 마다 달라지면 안 된다.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
