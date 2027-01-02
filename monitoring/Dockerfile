# Use a locally prepared, trusted Linux image with Python, dbus, systemd-resolved
# and a matching Dobby backend/CLI. Never install packages at runtime.
ARG PROBE_BASE
FROM ${PROBE_BASE}
ENV LD_LIBRARY_PATH=/opt/dobbyvpn/lib
COPY start.sh dns_path.py ip_check.py probe.py sequence.py discover.py /
RUN command -v timeout && command -v dobby-cli && command -v python3 && command -v dbus-daemon && command -v resolvectl && test -x /usr/lib/systemd/systemd-resolved && test -x /opt/dobbyvpn/bin/dobbyvpn-backend
ENTRYPOINT ["/bin/sh", "/start.sh"]
