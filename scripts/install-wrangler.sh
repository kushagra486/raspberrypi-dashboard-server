#!/bin/sh
# Install Cloudflare's wrangler for PiDeck in its own folder (not in your home folder's npm project).
# Used by the Cloudflare panel: sign-in, Workers list, and Workers AI for JARVIS.
set -eu
DIR="$HOME/.local/share/pideck/wrangler"
mkdir -p "$DIR"
cd "$DIR"
[ -f package.json ] || printf '{"private": true}\n' > package.json
npm install --no-fund --no-audit --loglevel=error wrangler@4
"$DIR/node_modules/.bin/wrangler" --version
