#!/bin/sh
set -eu
cd /etc/nginx/proxy
mkdir -p /var/spool/proxy/body /var/spool/proxy/proxy /var/spool/proxy/acme
if [ -n "${DOMAIN:-}" ]; then
    case $DOMAIN in *[!a-zA-Z0-9.-]*) echo "Ungueltige DOMAIN" >&2; exit 1 ;; esac
    : "${ACME_EMAIL:?ACME_EMAIL fehlt}"
    envsubst '${DOMAIN} ${ACME_EMAIL}' < https.conf > /tmp/server.conf
elif [ "${BEHIND_PROXY:-}" = 1 ]; then
    cp behind.conf /tmp/server.conf
else
    cp http.conf /tmp/server.conf
fi
exec nginx -g 'daemon off;' "$@"
