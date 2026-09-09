FROM nginx:alpine

# Static files only. All proxying to MinIO is HAProxy's job now; this serves
# the website and does the one thing HAProxy cannot - inject the BIDAS<->MinIO
# integration script into every page.
COPY 40-static-config.sh /docker-entrypoint.d/40-static-config.sh
RUN chmod +x /docker-entrypoint.d/40-static-config.sh

EXPOSE 8080
