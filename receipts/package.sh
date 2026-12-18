#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")/.."
dest=$(mktemp -d "${TMPDIR:-/tmp}"/npd-amd64.XXXXXXXX)
trap 'rm -f "$dest/images.tar"' EXIT
receipts/validate.sh
set -- starterkit-npd:pilot-amd64 starterkit-caddy:pilot-amd64 starterkit-bot:npd-pilot-amd64
for img in "$@"; do
  test "$(docker --context desktop-linux image inspect --format '{{.Architecture}}' "$img")" = amd64
  docker --context desktop-linux image inspect --format '{{.Id}} {{.Architecture}}' "$img" >> "$dest/IMAGES"
done
docker --context desktop-linux image save -o "$dest/images.tar" "$@"
export COPYFILE_DISABLE=1
tar -czf "$dest/npd-pilot-amd64.tar.gz" docker-compose.yml receipts/server.yml receipts/compose.yml receipts/vds.yml receipts/Caddyfile receipts/Caddyfile.test receipts/README.md receipts/runtime/*.py receipts/runtime/prefs -C "$dest" images.tar IMAGES
echo "$dest"
cd "$dest"
tar -tzf npd-pilot-amd64.tar.gz
shasum -a 256 npd-pilot-amd64.tar.gz > SHA256SUMS
shasum -a 256 -c SHA256SUMS
