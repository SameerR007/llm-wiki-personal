#!/usr/bin/env bash
# Self-hosted Langfuse for llm-wiki-personal.
#
#   ./observability/langfuse.sh init      create observability/.env with random secrets (only if it is missing)
#   ./observability/langfuse.sh up        init + start Langfuse and wait until it answers
#   ./observability/langfuse.sh down      stop it (data is kept in Docker volumes)
#   ./observability/langfuse.sh status    show the containers
#   ./observability/langfuse.sh connect   add the 4 tracing settings to backend/.env (only those not set yet)
#   ./observability/langfuse.sh login     print the UI address, login email and password
#   ./observability/langfuse.sh wipe      stop it and DELETE all traces (removes its volumes; asks first)
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$DIR/.env"
BACKEND_ENV="$DIR/../backend/.env"
compose() { docker compose --project-directory "$DIR" -f "$DIR/docker-compose.yml" --env-file "$ENV_FILE" "$@"; }
val() { grep -E "^$1=" "$ENV_FILE" | head -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*$//; s/[[:space:]]*$//'; }

init() {
  if [[ -f "$ENV_FILE" ]]; then
    echo "observability/.env exists; keeping it."
    return
  fi
  command -v openssl >/dev/null || { echo "openssl is needed to generate secrets" >&2; exit 1; }
  umask 077
  local tmp; tmp="$(mktemp)"
  while IFS= read -r line; do
    key="${line%%=*}"
    if [[ "$line" == *=CHANGEME* ]]; then
      case "$key" in
        ENCRYPTION_KEY) v="$(openssl rand -hex 32)" ;;
        LANGFUSE_INIT_PROJECT_PUBLIC_KEY) v="pk-lf-$(openssl rand -hex 16)" ;;
        LANGFUSE_INIT_PROJECT_SECRET_KEY) v="sk-lf-$(openssl rand -hex 16)" ;;
        *) v="$(openssl rand -hex 24)" ;;
      esac
      printf '%s=%s\n' "$key" "$v" >> "$tmp"
    else
      printf '%s\n' "$line" >> "$tmp"
    fi
  done < "$DIR/.env.example"
  mv "$tmp" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "Created observability/.env with random secrets (git-ignored)."
}

up() {
  init
  compose up -d
  local port; port="$(val LANGFUSE_PORT)"; port="${port:-3100}"
  printf "Waiting for Langfuse on http://localhost:%s " "$port"
  for _ in $(seq 1 120); do
    if curl -fsS "http://localhost:$port/api/public/health" >/dev/null 2>&1; then
      echo "- ready."
      echo "Open http://localhost:$port (login: ./observability/langfuse.sh login)."
      echo "Tracing in the app: ./observability/langfuse.sh connect, then restart the backend."
      return
    fi
    printf "."; sleep 3
  done
  echo; echo "Langfuse did not answer yet; check: ./observability/langfuse.sh status" >&2; exit 1
}

connect() {
  [[ -f "$ENV_FILE" ]] || { echo "Run ./observability/langfuse.sh up first." >&2; exit 1; }
  [[ -f "$BACKEND_ENV" ]] || { echo "backend/.env not found (cp backend/.env.example backend/.env)." >&2; exit 1; }
  local port; port="$(val LANGFUSE_PORT)"; port="${port:-3100}"
  set_backend LANGFUSE_PUBLIC_KEY "$(val LANGFUSE_INIT_PROJECT_PUBLIC_KEY)"
  set_backend LANGFUSE_SECRET_KEY "$(val LANGFUSE_INIT_PROJECT_SECRET_KEY)"
  set_backend LANGFUSE_HOST "http://localhost:$port"
  set_backend APP_ENV "$(git -C "$DIR/.." rev-parse --abbrev-ref HEAD 2>/dev/null | grep -qx main && echo prod || echo preprod)"
  echo "Restart the backend to turn tracing on (GET /api/health shows \"tracing\": true)."
}

set_backend() {  # add KEY=value to backend/.env unless KEY already has a value there
  local key="$1" value="$2" current
  current="$(grep -E "^$key=" "$BACKEND_ENV" | head -1 | cut -d= -f2- | sed 's/[[:space:]]*#.*$//; s/[[:space:]]*$//' || true)"
  if [[ -n "$current" ]]; then
    echo "backend/.env: $key is already set; left unchanged."
  elif grep -qE "^$key=" "$BACKEND_ENV"; then
    local tmp; tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k && !done {print k "=" v; done=1; next} {print}' "$BACKEND_ENV" > "$tmp"
    cat "$tmp" > "$BACKEND_ENV"; rm -f "$tmp"
    echo "backend/.env: set $key."
  else
    printf '%s=%s\n' "$key" "$value" >> "$BACKEND_ENV"
    echo "backend/.env: added $key."
  fi
}

login() {
  [[ -f "$ENV_FILE" ]] || { echo "Run ./observability/langfuse.sh up first." >&2; exit 1; }
  local port; port="$(val LANGFUSE_PORT)"
  echo "URL:      http://localhost:${port:-3100}"
  echo "Email:    $(val LANGFUSE_INIT_USER_EMAIL)"
  echo "Password: $(val LANGFUSE_INIT_USER_PASSWORD)"
}

wipe() {
  read -r -p "Delete ALL Langfuse traces and its database (Docker volumes llm-wiki-langfuse_*)? [y/N] " ok
  [[ "$ok" == "y" || "$ok" == "Y" ]] || { echo "Nothing deleted."; return; }
  compose down -v
}

case "${1:-}" in
  init) init ;;
  up) up ;;
  down) compose stop ;;
  status) compose ps ;;
  connect) connect ;;
  login) login ;;
  wipe) wipe ;;
  *) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
