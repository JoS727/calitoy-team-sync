#!/usr/bin/env bash
# core8_inventory.sh — run this ON the core8 VPS (OVH team side).
# Deploy to: $CORE8_REMOTE_DIR/core8_inventory.sh  (default /root/team-sync/core8_inventory.sh)
# Make executable: chmod +x core8_inventory.sh
# The SuperComputer runs it over SSH each sync and ingests the JSON it prints.
# Pure bash + standard tools, no dependencies.
set -euo pipefail

json_array() { # turn newline list on stdin into a JSON array
  local first=1; printf '['
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    [ $first -eq 0 ] && printf ','; first=0
    printf '%s' "$line" | sed 's/\\/\\\\/g; s/"/\\"/g' | awk '{printf "\"%s\"", $0}'
  done; printf ']'
}

SERVICES=$(systemctl list-units --type=service --state=running --no-legend --no-pager 2>/dev/null \
  | awk '{print $1}' | grep -E '\.service$' \
  | grep -viE '^(systemd|dbus|cron|ssh|rsyslog|snapd|polkit|accounts|networkd|resolved|udev|getty|user@|unattended)' || true)

DOMAINS=$( { grep -rhoE 'server_name[[:space:]]+[^;]+;' /etc/nginx/ 2>/dev/null \
  | sed -E 's/server_name|;//g' | tr ' ' '\n' | grep -vE '^$|^_$|localhost'; } | sort -u || true)

PORTS=$(ss -ltnH 2>/dev/null | grep -oE ':[0-9]+' | tr -d ':' | sort -un || true)

PROJECTS=""
for d in /root/* /home/*/* ; do
  [ -d "$d/.git" ] || continue
  PROJECTS+="$(basename "$d")\n"
done

printf '{'
printf '"machine":"core8",'
printf '"role":"OVH VPS (core8)",'
printf '"hostname":"%s",' "$(hostname)"
printf '"generated_at":"%s",' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf '"services":%s,' "$(printf '%s\n' "$SERVICES" | json_array)"
printf '"nginx_domains":%s,' "$(printf '%s\n' "$DOMAINS" | json_array)"
printf '"public_hostnames":[],'
printf '"listening_ports":[%s],' "$(printf '%s' "$PORTS" | paste -sd, -)"
printf '"projects":%s' "$(printf '%b' "$PROJECTS" | json_array | sed 's/\"\([^\"]*\)\"/{\"name\":\"\1\"}/g')"
printf '}'
