FROM debian:trixie-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3 ca-certificates dbus systemd-resolved iproute2 nftables iptables && rm -rf /var/lib/apt/lists/*
ENV LD_LIBRARY_PATH=/opt/dobbyvpn/lib PATH=/opt/dobbyvpn/bin:$PATH
COPY dobbyvpn/ /opt/dobbyvpn/
RUN command -v dobby-cli >/dev/null && test -x /opt/dobbyvpn/bin/dobbyvpn-backend
