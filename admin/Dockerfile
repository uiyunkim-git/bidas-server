FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Runs unprivileged: this process holds an operator's MinIO credentials in
# memory for the length of a sign-in and has no reason to touch the filesystem.
RUN useradd --system --no-create-home --uid 10001 bidas
USER 10001

EXPOSE 9500
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:9500/healthz').read()"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "9500", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
