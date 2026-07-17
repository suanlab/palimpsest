#!/usr/bin/env bash
# Palimpsest uptime / health probe.
#
# Checks the live API health endpoint and the public HTTPS site. On failure
# (or on recovery after a prior failure) it optionally posts to a webhook.
# Channel-agnostic: works with Discord, Slack, or any JSON webhook that accepts
# a {"content": "..."} or {"text": "..."} body — set PALIMPSEST_WEBHOOK_URL.
#
# Exit code 0 = all healthy, 1 = something down (usable by cron/monitors too).
#
# ENV
#   PALIMPSEST_HEALTH_URL   default http://localhost:8300/api/health
#   PALIMPSEST_SITE_URL     default https://scigraph.suanlab.com/
#   PALIMPSEST_WEBHOOK_URL  optional; if set, alerts are POSTed here
#   PALIMPSEST_WEBHOOK_KIND optional; "discord"|"slack" (default: auto {"content"})
#
# CRON (every 5 min — install yourself):
#   */5 * * * * cd /home/suan/Projects/research && PALIMPSEST_WEBHOOK_URL=https://... scripts/healthcheck.sh >> /tmp/palimpsest_health.log 2>&1
#
# A state file (/tmp/palimpsest_health.state) suppresses repeat alerts: you get
# one message when it goes DOWN and one when it recovers, not one every 5 min.

set -uo pipefail

HEALTH_URL="${PALIMPSEST_HEALTH_URL:-http://localhost:8300/api/health}"
SITE_URL="${PALIMPSEST_SITE_URL:-https://scigraph.suanlab.com/}"
WEBHOOK_URL="${PALIMPSEST_WEBHOOK_URL:-}"
WEBHOOK_KIND="${PALIMPSEST_WEBHOOK_KIND:-}"
STATE_FILE="${PALIMPSEST_HEALTH_STATE:-/tmp/palimpsest_health.state}"
TS="$(date '+%Y-%m-%d %H:%M:%S %Z')"

notify() {
  local msg="$1"
  echo "[healthcheck] ${msg}"
  [[ -z "${WEBHOOK_URL}" ]] && return 0
  local payload
  case "${WEBHOOK_KIND}" in
    slack) payload="{\"text\": \"${msg}\"}" ;;
    *)     payload="{\"content\": \"${msg}\"}" ;;  # discord + generic default
  esac
  curl -sf -m 10 -H "Content-Type: application/json" \
       -d "${payload}" "${WEBHOOK_URL}" >/dev/null 2>&1 || \
       echo "[healthcheck] WARN: webhook POST failed"
}

problems=()

# 1. API health endpoint — expects {"status":"ok","neo4j":"connected"}
health_body="$(curl -sf -m 10 "${HEALTH_URL}" 2>/dev/null || echo '')"
if [[ -z "${health_body}" ]]; then
  problems+=("API unreachable at ${HEALTH_URL}")
elif ! echo "${health_body}" | grep -q '"status":"ok"'; then
  problems+=("API status not ok: ${health_body}")
elif ! echo "${health_body}" | grep -q '"neo4j":"connected"'; then
  problems+=("Neo4j not connected: ${health_body}")
fi

# 2. Public HTTPS site returns 200
site_code="$(curl -sf -m 15 -o /dev/null -w '%{http_code}' "${SITE_URL}" 2>/dev/null || echo '000')"
if [[ "${site_code}" != "200" ]]; then
  problems+=("Site ${SITE_URL} returned HTTP ${site_code}")
fi

prev_state="UP"
[[ -f "${STATE_FILE}" ]] && prev_state="$(cat "${STATE_FILE}" 2>/dev/null || echo UP)"

if [[ ${#problems[@]} -gt 0 ]]; then
  echo "DOWN" > "${STATE_FILE}"
  detail="$(printf '%s; ' "${problems[@]}")"
  if [[ "${prev_state}" != "DOWN" ]]; then
    notify "🔴 Palimpsest DOWN (${TS}): ${detail}"
  else
    echo "[healthcheck] still down (${TS}): ${detail}"
  fi
  exit 1
fi

echo "UP" > "${STATE_FILE}"
if [[ "${prev_state}" == "DOWN" ]]; then
  notify "🟢 Palimpsest RECOVERED (${TS}) — API + Neo4j + site all healthy"
fi
echo "[healthcheck] all healthy (${TS})"
exit 0
