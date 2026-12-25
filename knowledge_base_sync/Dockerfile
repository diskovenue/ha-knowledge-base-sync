FROM ghcr.io/home-assistant/base:3.24
RUN apk add --no-cache python3 py3-websocket-client ca-certificates
COPY probe.py /probe.py
COPY rooms.py /rooms.py
COPY devices.py /devices.py
COPY device_details.py /device_details.py
COPY device_inventory.py /device_inventory.py
COPY integrations.py /integrations.py
COPY device_integrations.py /device_integrations.py
COPY ha_links.py /ha_links.py
COPY ha_labels.py /ha_labels.py
COPY sync_status.py /sync_status.py
COPY automation_audit.py /automation_audit.py
COPY automation_description.py /automation_description.py
COPY automation_sync.py /automation_sync.py
COPY helper_sync.py /helper_sync.py
COPY run.sh /run.sh
RUN chmod 0755 /run.sh
CMD ["/run.sh"]
