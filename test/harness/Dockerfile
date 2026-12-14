# Everything a researcher might actually point at BIDAS, in one image:
# MinIO's own client, rclone, and boto3. The permission tests drive the web
# app over HTTP and then check what these three are really allowed to do.

# mc comes out of the server image rather than dl.min.io, which now answers
# 410 Gone for the client binary (checked 2026-12-14) -- the same URL that
# scripts/install-mc.sh still uses.
FROM minio/minio:latest AS mc

FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl unzip \
 && rm -rf /var/lib/apt/lists/*

COPY --from=mc /usr/bin/mc /usr/local/bin/mc
RUN mc --version | grep -q 'mc version RELEASE\.'

RUN curl -fsSL -o /tmp/rclone.zip \
      https://downloads.rclone.org/rclone-current-linux-amd64.zip \
 && unzip -q -j /tmp/rclone.zip '*/rclone' -d /usr/local/bin \
 && chmod +x /usr/local/bin/rclone \
 && rm /tmp/rclone.zip \
 && rclone version | head -1

RUN pip install --no-cache-dir boto3==1.35.90 requests==2.32.3

WORKDIR /harness
COPY run.py .
ENTRYPOINT ["python", "-u", "run.py"]
