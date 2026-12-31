#!/usr/bin/env bash
set -euo pipefail

sudo chown "$(id -u):$(id -g)" /home/vscode/.cache/pip /home/vscode/.npm web/node_modules
python -m venv /home/vscode/.venvs/portal
/home/vscode/.venvs/portal/bin/python -m pip install -e '.[dev,authsvc,buckets,firestore,observability,payments,sql]' 'psycopg[binary]>=3' pymysql

npm --prefix web ci
