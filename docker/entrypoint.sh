#!/bin/sh
# Container entrypoint: optional readiness wait, then the Streamlit server.
#
# Environment it understands (all optional):
#   NEO4J_WAIT=false            "true" polls the configured Neo4j before starting.
#   NEO4J_WAIT_SECS=60          how long to keep polling before starting anyway.
#   APP_ENTRYPOINT=             replaces the Streamlit command (used for one-off shells).
#   STREAMLIT_SERVER_PORT=8501, STREAMLIT_SERVER_ADDRESS=0.0.0.0,
#   STREAMLIT_SERVER_HEADLESS=true, STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
#
# Deliberately not fatal: a Neo4j that is not up yet should leave a running web server
# showing its own connection banner, not a container in CrashLoopBackOff.

set -eu

log() {
    printf '[entrypoint] %s\n' "$*"
}

neo4j_is_up() {
    python scripts/smoke_connect.py >/dev/null 2>&1
}

truthy() {
    case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
        1 | true | yes | on) return 0 ;;
        *) return 1 ;;
    esac
}

if truthy "${NEO4J_WAIT:-false}"; then
    limit="${NEO4J_WAIT_SECS:-60}"
    target="${NEO4J_URI:-bolt://localhost:7687}"
    log "waiting up to ${limit}s for Neo4j at ${target}"
    deadline=$(( $(date +%s) + limit ))
    while ! neo4j_is_up; do
        now=$(date +%s)
        if [ "$now" -ge "$deadline" ]; then
            log "Neo4j did not answer within ${limit}s - starting the app anyway"
            break
        fi
        sleep 2
    done
    if neo4j_is_up; then
        log "Neo4j answered at ${target}"
    fi
fi

if [ -n "${APP_ENTRYPOINT:-}" ]; then
    log "exec: ${APP_ENTRYPOINT}"
    exec sh -c "$APP_ENTRYPOINT"
fi

log "starting Streamlit on ${STREAMLIT_SERVER_ADDRESS:-0.0.0.0}:${STREAMLIT_SERVER_PORT:-8501}"
exec streamlit run app/main.py \
    --server.address "${STREAMLIT_SERVER_ADDRESS:-0.0.0.0}" \
    --server.port "${STREAMLIT_SERVER_PORT:-8501}" \
    --server.headless "${STREAMLIT_SERVER_HEADLESS:-true}" \
    --browser.gatherUsageStats "${STREAMLIT_BROWSER_GATHER_USAGE_STATS:-false}"
