#!/bin/bash
# init-letsencrypt.sh
# First-time Let's Encrypt certificate provisioning.
# Run this ONCE on the server before starting the full production stack.
#
# Usage:
#   export DOMAIN=yourdomain.com
#   export EMAIL=you@example.com
#   chmod +x certbot/init-letsencrypt.sh
#   ./certbot/init-letsencrypt.sh

set -e

DOMAIN=${DOMAIN:?DOMAIN environment variable is required (e.g. export DOMAIN=yourdomain.com)}
EMAIL=${EMAIL:?EMAIL environment variable is required (e.g. export EMAIL=you@example.com)}

CERT_DIR="./certbot/conf/live/${DOMAIN}"
COMPOSE_CMD="docker compose -f docker-compose.yml -f docker-compose.prod.yml"

echo "==> Initialising Let's Encrypt for: ${DOMAIN}"

# Create required directories
mkdir -p "./certbot/www/.well-known/acme-challenge"
mkdir -p "./certbot/conf"

# ── Step 1: Bootstrap with a temporary self-signed cert ─────────────────────
# nginx won't start without certificates present in the volume. We create a
# dummy cert so nginx can come up and serve the ACME webroot challenge.
if [ ! -f "${CERT_DIR}/fullchain.pem" ]; then
    echo "==> Creating temporary self-signed certificate..."
    mkdir -p "${CERT_DIR}"
    openssl req -x509 -nodes -newkey rsa:2048 -days 1 \
        -keyout "${CERT_DIR}/privkey.pem" \
        -out    "${CERT_DIR}/fullchain.pem" \
        -subj   "/CN=${DOMAIN}" \
        2>/dev/null
fi

# ── Step 2: Start nginx so it can answer the ACME challenge ─────────────────
echo "==> Starting nginx (HTTP only)..."
${COMPOSE_CMD} up -d nginx

echo "==> Waiting for nginx to be ready..."
for i in $(seq 1 10); do
    if curl -sf "http://localhost/health" > /dev/null; then
        break
    fi
    sleep 2
done

# ── Step 3: Delete the dummy cert and request the real one ──────────────────
echo "==> Removing temporary certificate..."
rm -rf "${CERT_DIR}"

echo "==> Requesting certificate from Let's Encrypt..."
${COMPOSE_CMD} run --rm certbot \
    certonly --webroot \
    --webroot-path=/var/www/certbot \
    --email "${EMAIL}" \
    --agree-tos \
    --no-eff-email \
    -d "${DOMAIN}" \
    -d "www.${DOMAIN}"

# ── Step 4: Reload nginx with the real certificate ──────────────────────────
echo "==> Reloading nginx with real certificate..."
${COMPOSE_CMD} exec nginx nginx -s reload

echo ""
echo "==> Done! Certificate obtained for ${DOMAIN}."
echo "    The certbot service will auto-renew every 12 hours."
echo ""
echo "    Next: start the full stack with:"
echo "      ${COMPOSE_CMD} up -d"
