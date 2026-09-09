FROM haproxy:alpine

# Config is rendered at container start from the compose environment so that
# ports and bucket routes stay in sync with .env.
USER root
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 80 9000
ENTRYPOINT ["/entrypoint.sh"]
