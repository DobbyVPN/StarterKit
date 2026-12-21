#!/bin/sh
set -eu
for tool in openssl ssh-keygen docker awk; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
docker compose version >/dev/null
docker info --format '{{.OSType}}' | grep -qx linux || { echo "Linux Docker engine required" >&2; exit 1; }
df -Pk . | awk 'END {print "Available disk (MiB)", int($4/1024); if ($4 < 5242880) print "Warning: less than 5 GiB free"}'
if [ -r /proc/meminfo ]; then
    awk '/MemAvailable:/ {print "Available RAM (MiB)", int($2/1024); if ($2 < 1048576) print "Warning: less than 1 GiB available for build"}' /proc/meminfo
fi
if [ "${1-}" = monitor ]; then
    command -v python3 >/dev/null
    [ -c /dev/net/tun ] || { echo "Monitoring requires /dev/net/tun on the Linux host" >&2; exit 1; }
fi
