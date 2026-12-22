#!/bin/sh
set -eu
cd "$(dirname "$0")"
unset NPD_IMAGE
export NPD_IMAGE=npd-mac-local:secure2
case "${1:-}" in
  --soak) arch=""; export SIM_IDLE_SECONDS=2 ;;
  --amd64) arch="-f amd64.yml" ;;
  "") arch="" ;;
  *) exit 2 ;;
esac
project="npd-check-$(openssl rand -hex 6)"
compose() { docker --context desktop-linux compose --env-file /dev/null -p "$project" -f compose.yml -f test.yml $arch "$@"; }
trap 'compose down -v --timeout 5 >/dev/null 2>&1' EXIT
if [ "${1:-}" = "--soak" ]; then
  rounds=${SIM_BATCHES:-20}
  test "$rounds" -ge 2 && test "$rounds" -le 100 || exit 2
  compose up -d --wait npd-firefox
  compose exec -T npd-firefox python3 -Bu - "$rounds" < idle_probe.py &
  sampler=$!
  compose run --rm --no-deps -e SIM_BATCHES="$rounds" verify
  wait "$sampler"
  exit 0
fi
compose run --rm verify || { compose logs --tail 16 npd-firefox; exit 1; }
compose restart -t 25 npd-firefox
for n in $(seq 1 80); do
  if compose exec -T npd-firefox sh -ec 'test -S /driver/control.sock'; then
    compose run --rm --no-deps verify
    compose exec -T npd-firefox test -f /tmp/restored
    echo "OK · encrypted profile restored after restart"
    exit 0
  fi
  sleep 1
done
echo "Restore failed" >&2
exit 1
