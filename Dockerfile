FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Manila \
    DEBIAN_FRONTEND=noninteractive

# Use Philippine local time for the system clock functions used by trip schedules.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && ln -snf /usr/share/zoneinfo/Asia/Manila /etc/localtime \
    && echo Asia/Manila > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

# Railway should attach its persistent Volume at /data.
RUN mkdir -p /data
EXPOSE 8080

# One worker is intentional: the app uses SQLite and one background tracker.
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 4 --timeout 120 wsgi:app"]
