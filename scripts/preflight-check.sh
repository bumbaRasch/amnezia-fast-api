#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# AmneziaWG Provisioning API — Pre-flight Check Script
# Run on the target server BEFORE `docker compose up`
# ═══════════════════════════════════════════════════════════════════
set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

PASS=0
WARN=0
FAIL=0

pass()  { echo -e "  ${GREEN}✓${NC} $1"; ((PASS++)); }
warn()  { echo -e "  ${YELLOW}⚠${NC} $1"; ((WARN++)); }
fail()  { echo -e "  ${RED}✗${NC} $1"; ((FAIL++)); }

echo "══════════════════════════════════════════════════════"
echo " AmneziaWG API — Pre-flight Checks"
echo "══════════════════════════════════════════════════════"
echo ""

# ── 1. System ─────────────────────────────────────────────
echo "▸ System"

if [[ "$(uname)" == "Linux" ]]; then
    pass "Linux OS detected"
else
    fail "Not Linux ($(uname)) — only Linux is supported"
fi

if command -v docker &>/dev/null; then
    DOCKER_VER=$(docker --version | grep -oP '\d+\.\d+\.\d+')
    pass "Docker installed ($DOCKER_VER)"
else
    fail "Docker not installed"
fi

if docker compose version &>/dev/null; then
    COMPOSE_VER=$(docker compose version --short)
    pass "Docker Compose installed ($COMPOSE_VER)"
else
    fail "Docker Compose not installed"
fi

if [[ "$(sysctl -n net.ipv4.ip_forward 2>/dev/null)" == "1" ]]; then
    pass "IPv4 forwarding enabled"
else
    fail "IPv4 forwarding DISABLED — run: sudo sysctl -w net.ipv4.ip_forward=1"
fi

# ── 2. Docker Socket ────────────────────────────────────────
echo ""
echo "▸ Docker Socket"

SOCK="/var/run/docker.sock"
if [[ -S "$SOCK" ]]; then
    ACTUAL_GID=$(stat -c '%g' "$SOCK")
    pass "Docker socket exists (GID=$ACTUAL_GID)"
else
    fail "Docker socket not found at $SOCK"
    ACTUAL_GID="?"
fi

# ── 3. AWG Container ────────────────────────────────────────
echo ""
echo "▸ AmneziaWG Container"

AWG_CONTAINER="${AWG_CONTAINER_NAME:-amnezia-awg2}"
if docker inspect "$AWG_CONTAINER" &>/dev/null; then
    AWG_STATE=$(docker inspect -f '{{.State.Running}}' "$AWG_CONTAINER")
    if [[ "$AWG_STATE" == "true" ]]; then
        pass "Container '$AWG_CONTAINER' is running"
    else
        fail "Container '$AWG_CONTAINER' exists but is NOT running"
    fi
else
    fail "Container '$AWG_CONTAINER' not found — see docs/DEPLOY_FROM_SCRATCH.md §3"
fi

# Check AWG interface
if docker exec "$AWG_CONTAINER" awg show awg0 &>/dev/null 2>&1; then
    PEERS=$(docker exec "$AWG_CONTAINER" awg show awg0 peers 2>/dev/null | wc -l)
    pass "AWG interface awg0 is UP ($PEERS peers)"
else
    warn "AWG interface awg0 not found — may need: docker exec $AWG_CONTAINER awg-quick up /opt/amnezia/awg/awg0.conf"
fi

# Check server public key
if [[ -f /opt/amnezia/awg/wireguard_server_public_key.key ]]; then
    pass "Server public key file exists"
else
    warn "Server public key file not found at /opt/amnezia/awg/wireguard_server_public_key.key"
fi

# ── 4. AWG Config ───────────────────────────────────────────
echo ""
echo "▸ AWG Server Config"

AWG_CONF="/opt/amnezia/awg/awg0.conf"
if [[ -f "$AWG_CONF" ]]; then
    pass "awg0.conf exists"
    
    # Check obfuscation params (S1-S4, Jc/Jmin/Jmax, H1-H4)
    for PARAM in Jc Jmin Jmax S1 S2 S3 S4 H1 H2 H3 H4; do
        if grep -qiP "^${PARAM}\s*=" "$AWG_CONF"; then
            VAL=$(grep -iP "^${PARAM}\s*=" "$AWG_CONF" | head -1 | cut -d= -f2 | tr -d ' ')
            pass "$PARAM = $VAL"
        else
            warn "$PARAM not set in awg0.conf (AWG will treat as 0 = standard WireGuard!)"
        fi
    done
    
    # AWG 2.0 CPS params (I1-I5) — client-side only, but may be in server conf
    for PARAM in I1 I2 I3 I4 I5; do
        if grep -qiP "^${PARAM}\s*=" "$AWG_CONF"; then
            VAL=$(grep -iP "^${PARAM}\s*=" "$AWG_CONF" | head -1 | cut -d= -f2 | tr -d ' ')
            pass "$PARAM = $VAL (CPS active)"
        fi
    done
    
    # Check ListenPort
    LP=$(grep -iP "^ListenPort\s*=" "$AWG_CONF" | head -1 | cut -d= -f2 | tr -d ' ')
    if [[ "$LP" == "443" ]]; then
        pass "ListenPort = 443 (QUIC port, good for Russia)"
    elif [[ -n "$LP" ]]; then
        warn "ListenPort = $LP (recommended: 443 for QUIC mimicry in Russia)"
    else
        warn "ListenPort not set in awg0.conf"
    fi
else
    fail "awg0.conf not found at $AWG_CONF"
fi

# ── 5. Clients directory ───────────────────────────────────
echo ""
echo "▸ Clients Directory"

CLIENTS_DIR="/opt/amnezia/awg/clients"
if [[ -d "$CLIENTS_DIR" ]]; then
    CNT=$(find "$CLIENTS_DIR" -name '*.conf' 2>/dev/null | wc -l)
    pass "Clients dir exists ($CNT configs)"
else
    warn "Clients dir $CLIENTS_DIR does not exist — will be created on first issue"
fi

# ── 6. .env File ───────────────────────────────────────────
echo ""
echo "▸ .env Configuration"

ENV_FILE=".env"
if [[ ! -f "$ENV_FILE" ]]; then
    ENV_FILE="/opt/amnezia-api/.env"
fi
if [[ ! -f "$ENV_FILE" ]]; then
    fail ".env file not found (run: cp .env.example .env and configure it)"
else
    pass ".env file exists"
    
    # Check critical vars
    source_env() {
        # Read .env without executing shell expansions
        grep -v '^\s*#' "$ENV_FILE" | grep -v '^\s*$' | while IFS='=' read -r key value; do
            key=$(echo "$key" | xargs)
            echo "$key=$value"
        done
    }
    
    get_val() {
        grep -P "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d'=' -f2-
    }
    
    # API_BEARER_TOKEN
    TOKEN=$(get_val API_BEARER_TOKEN)
    if [[ -z "$TOKEN" || "$TOKEN" == "CHANGE_ME"* ]]; then
        fail "API_BEARER_TOKEN not configured (still default)"
    elif [[ ${#TOKEN} -lt 32 ]]; then
        fail "API_BEARER_TOKEN too short (${#TOKEN} chars, need ≥32)"
    else
        pass "API_BEARER_TOKEN set (${#TOKEN} chars)"
    fi
    
    # DATABASE_URL
    DB_URL=$(get_val DATABASE_URL)
    if [[ -z "$DB_URL" ]]; then
        fail "DATABASE_URL not set"
    elif [[ "$DB_URL" == *'${PG_'* ]]; then
        fail "DATABASE_URL uses \${PG_*} variable expansion — Docker env_file won't expand this! Use a literal URL."
    elif [[ "$DB_URL" == *"changeme"* || "$DB_URL" == *"CHANGE_ME"* ]]; then
        fail "DATABASE_URL contains default password — change it!"
    else
        pass "DATABASE_URL configured"
    fi
    
    # AWG_ENDPOINT
    ENDPOINT=$(get_val AWG_ENDPOINT)
    if [[ -z "$ENDPOINT" || "$ENDPOINT" == "vpn.example.com"* ]]; then
        fail "AWG_ENDPOINT not configured (still placeholder)"
    else
        pass "AWG_ENDPOINT = $ENDPOINT"
    fi
    
    # DOCKER_GID
    ENV_GID=$(get_val DOCKER_GID)
    if [[ -n "$ACTUAL_GID" && "$ACTUAL_GID" != "?" && "$ENV_GID" != "$ACTUAL_GID" ]]; then
        fail "DOCKER_GID=$ENV_GID but actual socket GID=$ACTUAL_GID — fix .env!"
    elif [[ -n "$ENV_GID" ]]; then
        pass "DOCKER_GID=$ENV_GID (matches socket)"
    fi
    
    # REDIS_URL
    REDIS=$(get_val REDIS_URL)
    if [[ -z "$REDIS" ]]; then
        warn "REDIS_URL not set (will use default: redis://localhost:6379/0)"
    else
        pass "REDIS_URL = $REDIS"
    fi
    
    # Check AWG params match awg0.conf
    if [[ -f "$AWG_CONF" ]]; then
        echo ""
        echo "▸ AWG Params Sync (.env vs awg0.conf)"
        
        for PARAM in JC JMIN JMAX S1 S2 S3 S4 H1 H2 H3 H4; do
            ENV_V=$(get_val "AWG_${PARAM}")
            PARAM_LOWER=$(echo "$PARAM" | tr '[:upper:]' '[:lower:]')
            CONF_V=$(grep -iP "^${PARAM_LOWER}\s*=" "$AWG_CONF" 2>/dev/null | head -1 | cut -d= -f2 | tr -d ' ')
            
            if [[ -z "$ENV_V" ]]; then
                warn "AWG_${PARAM} not in .env"
            elif [[ -z "$CONF_V" ]]; then
                warn "${PARAM} not in awg0.conf"
            elif [[ "$ENV_V" == "$CONF_V" ]]; then
                pass "AWG_${PARAM}=$ENV_V ✓ (matches)"
            else
                fail "AWG_${PARAM}=$ENV_V in .env BUT ${PARAM_LOWER}=$CONF_V in awg0.conf — MISMATCH!"
            fi
        done
    fi
fi

# ── 7. Network ─────────────────────────────────────────────
echo ""
echo "▸ Network"

# Check if port 443/udp is not already in use by something else
if ss -ulnp | grep -q ':443 '; then
    PROC=$(ss -ulnp | grep ':443 ' | head -1)
    if echo "$PROC" | grep -q docker; then
        pass "Port 443/UDP bound (Docker/AWG)"
    else
        warn "Port 443/UDP already in use by another process: $PROC"
    fi
else
    warn "Port 443/UDP not yet bound (AWG may not be listening)"
fi

# Check external connectivity
if curl -so /dev/null -w "%{http_code}" --max-time 5 https://api.ipify.org 2>/dev/null | grep -q 200; then
    EXT_IP=$(curl -s --max-time 5 https://api.ipify.org 2>/dev/null)
    pass "External connectivity OK (IP: $EXT_IP)"
else
    warn "Cannot reach external internet (may be fine if behind NAT)"
fi

# ── Summary ─────────────────────────────────────────────────
echo ""
echo "══════════════════════════════════════════════════════"
echo -e " Results: ${GREEN}${PASS} passed${NC}, ${YELLOW}${WARN} warnings${NC}, ${RED}${FAIL} failures${NC}"
echo "══════════════════════════════════════════════════════"

if [[ $FAIL -gt 0 ]]; then
    echo ""
    echo -e " ${RED}Fix failures above before running 'docker compose up -d --build'${NC}"
    exit 1
elif [[ $WARN -gt 0 ]]; then
    echo ""
    echo -e " ${YELLOW}Warnings present — review before deploying${NC}"
    exit 0
else
    echo ""
    echo -e " ${GREEN}All checks passed! Ready to deploy.${NC}"
    echo "  Run: docker compose up -d --build"
    exit 0
fi
