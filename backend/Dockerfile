FROM python:3.12-slim

WORKDIR /app

# System deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY logbook_bot/ ./logbook_bot/
COPY main.py .

# Data volumes mounted externally
RUN mkdir -p /data/fotos /data/backups

CMD ["python", "main.py"]
