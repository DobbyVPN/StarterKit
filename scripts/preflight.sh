#!/bin/sh
set -eu
for tool in openssl ssh-keygen docker awk; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
docker compose version >/dev/null 2>&1 || { echo "Install the Docker Compose plugin" >&2; exit 1; }
docker info --format '{{.OSType}}' | grep -qx linux || { echo "Linux Docker engine required" >&2; exit 1; }
df -Pk . | awk 'END {print "Available disk (MiB)", int($4/1024); if ($4 < 5242880) print "Warning: less than 5 GiB free"}'
if [ -r /proc/meminfo ]; then
    awk '/MemAvailable:/ {print "Available RAM (MiB)", int($2/1024); if ($2 < 1048576) print "Warning: less than 1 GiB available for build"}' /proc/meminfo
fi
if [ "${1-}" = monitor ]; then
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null || {
        echo "Monitoring needs Python 3.11 or later." >&2; exit 1;
    }
    [ -c /dev/net/tun ] || { echo "Monitoring requires /dev/net/tun on the Linux host" >&2; exit 1; }
fi

if [ "${1-}" = fresh ]; then
    names=$(docker ps -a --format '{{.Names}}')
    volumes=$(docker volume ls --format '{{.Name}}')
    if printf '%s\n' "$names" | grep -Eq '^starterkit-(db|redis|bot|worker|scheduler)$' ||
       printf '%s\n' "$volumes" | grep -Eq '^starterkit_starterkit-(db|redis)-data$'; then
        echo "Existing StarterKit containers or volumes. Locate the original seller directory before installing." >&2
        exit 1
    fi
fi
