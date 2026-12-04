#!/usr/bin/env bash
# One-time setup of the radar's clock + API (Cloudflare Worker + Workers KV). Safe to run again.
#   bash cloud/setup.sh
# Dheepak does: Cloudflare login (browser) and pastes the GitHub token at the hidden prompt.
# The script does the rest: KV namespace, Worker secrets, deploy, GitHub secret + variable, a live check.
set -euo pipefail
cd "$(dirname "$0")/worker"
export XDG_CONFIG_HOME="$HOME/workspace/.tools/wrangler-config"     # wrangler login stays inside ~/workspace
export npm_config_cache="$HOME/workspace/.tools/npm-cache"
export GH_CONFIG_DIR="$HOME/workspace/.tools/gh-config"
GH="$HOME/workspace/.tools/bin/gh"
REPO="dheepakkaran/coop-intern-radar"
W="npx wrangler"

[ -d node_modules ] || npm install --no-audit --no-fund

echo "== 1/6 Cloudflare login"
$W whoami 2>/dev/null | grep -q "associated with the email" || $W login --device   # code flow: the localhost:8976 callback never arrived on this laptop

echo "== 2/6 KV namespace"
if grep -q 'id = "SET_BY_SETUP"' wrangler.toml; then
  id=$($W kv namespace create DATA 2>&1 | grep -oE '[0-9a-f]{32}' | head -1)
  [ -n "$id" ] || { echo "could not create the KV namespace"; exit 1; }
  sed -i "s/id = \"SET_BY_SETUP\"/id = \"$id\"/" wrangler.toml
  echo "KV namespace $id"
else
  echo "already set"
fi

echo "== 3/6 GitHub token for the clock"
echo "Make it at https://github.com/settings/personal-access-tokens/new :"
echo "  Repository access: Only select repositories -> coop-intern-radar"
echo "  Permissions: Actions -> Read and write (nothing else)   Expiration: 1 year"
read -r -s -p "Paste the token (hidden), or press Enter to keep the one already set: " tok; echo
if [ -n "$tok" ]; then printf '%s' "$tok" | $W secret put GH_TOKEN; fi
unset tok

echo "== 4/6 Publish token (random, shared by the Worker and the GitHub Actions secret)"
pub=$(openssl rand -hex 32)
printf '%s' "$pub" | $W secret put PUBLISH_TOKEN
printf '%s' "$pub" | "$GH" secret set RADAR_PUBLISH_TOKEN -R "$REPO"
unset pub

echo "== 5/6 Deploy the Worker"
url=$($W deploy 2>&1 | tee /dev/stderr | grep -oE 'https://[a-z0-9.-]+\.workers\.dev' | head -1)
[ -n "$url" ] || { echo "deploy gave no workers.dev URL"; exit 1; }
"$GH" variable set RADAR_API -R "$REPO" -b "$url"
sed -i "s#^window.RADAR_API = \"[^\"]*\";#window.RADAR_API = \"$url\";#" ../../site/data.js
echo "API: $url  (site/data.js updated: commit + push it)"

echo "== 6/6 Live check"
curl -s "$url/api/health"; echo
echo
echo "Done. Next: run update once (gh workflow run update.yml -f poll=auto), check $url/api/amazon.json,"
echo "then set RADAR_CLOCK=cloudflare (gh variable set RADAR_CLOCK -b cloudflare) so tick.yml stops itself."
