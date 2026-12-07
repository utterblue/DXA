# 构建上下文为仓库根目录：docker build -f server/Dockerfile .
# 基础镜像固定到具体补丁版本；网络可达 registry 后可进一步改为 @sha256:<digest>。
FROM python:3.11.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DXA_DATA_DIR=/app/data

WORKDIR /app

COPY server/requirements.txt ./requirements.txt
COPY server/requirements.lock.txt ./requirements.lock.txt
RUN pip install --no-cache-dir --require-hashes -r requirements.lock.txt \
    || pip install --no-cache-dir -r requirements.txt

COPY version.py ./version.py
COPY server/app ./app

# 非 root 运行；数据目录由卷挂载，启动时赋权。
RUN useradd --create-home --uid 10001 dxa \
    && mkdir -p /app/data \
    && chown -R dxa:dxa /app/data
USER dxa

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
