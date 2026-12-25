#!/bin/bash
set -euo pipefail
id=$1
deb=$2
port=$(dpkg-deb --field "$deb" Aircast-Manifest | jq '.port // empty')
needs=$(dpkg-deb --field "$deb" Depends | sed -E 's/(^|, *)aircastd( \([^)]*\))?//; s/^, *//')

[ -z "$needs" ] || apt-get satisfy -y -q "$needs"
dpkg --ignore-depends=aircastd -i "$deb"
timeout 15 journalctl -f -n 20 -u "$id" || true
systemctl is-active "$id"
restarts=$(systemctl show -P NRestarts "$id")
[ "$restarts" = 0 ] || { echo "Refused: $id crashed $restarts times in 15 seconds"; exit 1; }
[ -z "$port" ] || curl -fsS -o /dev/null -w "page on port $port: %{http_code}\n" --retry 5 --retry-connrefused "http://127.0.0.1:$port/"

dpkg --purge "$id"
if systemctl is-active --quiet "$id"; then echo "Refused: $id still runs after uninstall"; exit 1; fi
[ ! -e "/usr/lib/$id" ]
[ ! -e "/etc/aircast/extensions/$id.json" ]
echo "$id installs, runs and uninstalls"
