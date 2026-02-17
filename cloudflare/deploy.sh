#!/bin/bash
# Google Home Task Relay - Cloudflare Worker Deployment Helper
#
# Deploys the cloud fulfillment proxy worker to Cloudflare.
# Run this from the cloudflare/ directory.

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

success() { echo -e "${GREEN}✓${NC} $1"; }
warn() { echo -e "${YELLOW}!${NC} $1"; }
error() { echo -e "${RED}✗${NC} $1"; }

echo "========================================"
echo "Google Home Task Relay - Worker Deploy"
echo "========================================"
echo ""

# Check for wrangler
if ! command -v wrangler &> /dev/null; then
    error "wrangler CLI not found"
    echo "  Install with: npm install -g wrangler"
    echo "  Then login:   wrangler login"
    exit 1
fi
success "wrangler CLI found"

# Check wrangler is authenticated
if ! wrangler whoami &> /dev/null 2>&1; then
    warn "Not logged in to Cloudflare"
    echo "  Running: wrangler login"
    wrangler login
fi
success "Cloudflare authenticated"

echo ""
echo "Setting Cloudflare Worker secrets..."
echo ""

# Prompt for Tailscale Funnel URL
echo "Your Tailscale Funnel URL exposes the Pi to Google's cloud."
echo "Find it with: tailscale funnel status"
echo ""
read -p "Tailscale Funnel URL (e.g., https://pi.tail1234.ts.net): " TUNNEL_URL
if [ -n "$TUNNEL_URL" ]; then
    echo "$TUNNEL_URL" | wrangler secret put PI_TUNNEL_URL
    success "PI_TUNNEL_URL set"
else
    warn "Skipped PI_TUNNEL_URL (set manually: wrangler secret put PI_TUNNEL_URL)"
fi

echo ""

# Prompt for PI_TOKEN
echo "The PI_TOKEN must match the token in your Pi's .env file."
echo ""
read -p "PI_TOKEN: " PI_TOKEN_VAL
if [ -n "$PI_TOKEN_VAL" ]; then
    echo "$PI_TOKEN_VAL" | wrangler secret put PI_TOKEN
    success "PI_TOKEN set"
else
    warn "Skipped PI_TOKEN (set manually: wrangler secret put PI_TOKEN)"
fi

echo ""
echo "Deploying worker..."
wrangler deploy

echo ""
success "Deployment complete!"
echo ""
echo "Your worker URL will be shown above."
echo "Use it as the Cloud fulfillment URL in Google Home Developer Console."
echo ""
