FROM ghcr.io/home-assistant/base:3.24
RUN apk add --no-cache python3 py3-websocket-client
COPY probe.py /probe.py
COPY run.sh /run.sh
RUN chmod 0755 /run.sh
CMD ["/run.sh"]
