#!/usr/bin/env bash
set -euo pipefail

python -m venv /home/vscode/.venvs/portal
/home/vscode/.venvs/portal/bin/python -m pip install -e '.[dev,authsvc,buckets,firestore,observability,payments,sql]' 'psycopg[binary]>=3' pymysql

sudo chown "$(id -u):$(id -g)" web/node_modules
npm --prefix web ci
