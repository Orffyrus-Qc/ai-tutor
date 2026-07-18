FROM python:3.12-slim

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py learning_boost.py ./
COPY skills/ /skills-default/

# Seed default skills if volume empty (entrypoint-ish via shell)
RUN mkdir -p /skills /data/finetune \
    && cp -n /skills-default/* /skills/ 2>/dev/null || true

ENV SKILLS_DIR=/skills
ENV FINETUNE_OUT_DIR=/data/finetune

EXPOSE 8090
CMD ["sh", "-c", "cp -n /skills-default/* /skills/ 2>/dev/null; exec uvicorn app:app --host 0.0.0.0 --port 8090"]
