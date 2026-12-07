FROM python:3.11-slim

WORKDIR /app

# 清华镜像加速
RUN pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple

# 先安装 CPU 版 PyTorch（约 200MB，避免下载 ~2.5GB 的 CUDA 版）
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu "torch>=2.2.0"

# 其余依赖层（利用 Docker 缓存）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 源码
COPY backend/app/ ./backend/app/
COPY alembic/ ./alembic/
COPY alembic.ini .
COPY scripts/ ./scripts/

# 静态数据与挂载目录
RUN mkdir -p /app/data/uploads/voice /app/backend/data /app/models /app/secrets
COPY data/bm25_stats.json data/product_alias_overrides.json data/subcategory_image_manifest.json ./data/
COPY ecommerce_agent_dataset/ ./ecommerce_agent_dataset/

# 入口
COPY backend/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

EXPOSE 8006

ENTRYPOINT ["/entrypoint.sh"]
