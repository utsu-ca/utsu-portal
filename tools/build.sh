#!/usr/bin/env bash
# Build the portal container image from config/portal.yaml.
#
#   tools/build.sh [--config FILE] [--tag NAME] [--version X.Y.Z] [--backends LIST] [--sql-drivers LIST] [--dev]
#
# Core is always installed. Only programs set to true in the configuration are installed, and the UI is built
# for exactly that selection (dev images build core-only static assets because the Vite container serves the live UI).
# The selection is stored on the image so tools/deploy.sh can check against it.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
config="$root/config/portal.yaml"
tag="utsu-portal:local"
version="0.2.0"
extra_deps=""
backends="firestore,sql,buckets"
sql_drivers="psycopg[binary]>=3 pymysql"
dev=0

usage() { sed -n '2,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
while [ $# -gt 0 ]; do
  case "$1" in
    --config) config="$2"; shift 2 ;;
    --tag) tag="$2"; shift 2 ;;
    --version) version="$2"; shift 2 ;;
    --backends) backends="$2"; shift 2 ;;
    --sql-drivers) sql_drivers="$2"; shift 2 ;;
    --dev) dev=1; extra_deps=",container-dev"; shift ;;  # adds tracing dependencies used by dev_tools/docker-compose-dev.yml
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

python="$root/.venv/bin/python"
[ -x "$python" ] || python="$(command -v python3)"
while IFS= read -r -d '' entry; do
  key="${entry%%=*}"
  value="${entry#*=}"
  case "$key" in
    PORTAL_PROGRAMS|PORTAL_ENABLED_PLUGINS|PORTAL_FRONTEND_COMPOSITION|PORTAL_FRONTEND_PROGRAMS|PORTAL_BRANDING_PATH|PORTAL_PLUGIN_CONFIG)
      printf -v "$key" '%s' "$value"
      ;;
    *)
      echo "unexpected configuration key: $key" >&2
      exit 2
      ;;
  esac
done < <("$python" "$root/tools/portal_config.py" --config "$config" --format nul)
wait "$!" || exit $?

ui_composition="$PORTAL_FRONTEND_COMPOSITION"
ui_programs="$PORTAL_FRONTEND_PROGRAMS"
if [ "$dev" = 1 ]; then
  ui_composition="core-only"
  ui_programs=""
fi

echo "Building $tag"
echo "  programs:  ${PORTAL_PROGRAMS:-none (core only)}"
echo "  backends:  ${backends:-none}"
echo "  frontend:  $ui_composition"

docker build "$root" \
  --tag "$tag" \
  --build-arg "PORTAL_PROGRAMS=$PORTAL_PROGRAMS" \
  --build-arg "PORTAL_BACKENDS=$backends" \
  --build-arg "PORTAL_SQL_DRIVERS=$sql_drivers" \
  --build-arg "UI_COMPOSITION=$ui_composition" \
  --build-arg "UI_PROGRAMS=$ui_programs" \
  --build-arg "PORTAL_VERSION=$version" \
  --build-arg "PORTAL_EXTRA_DEPS=$extra_deps"

echo "Built $tag. Start it with: tools/deploy.sh --image $tag"
