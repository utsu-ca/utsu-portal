# Production Deployment

All production deployment manifests, Compose configuration, and runbooks live under `deploy/`.
Developer tooling and local dev Compose files live under [`dev-tools/`](../dev-tools/README.md).

## Layout

```text
deploy/
  README.md                  This index
  docker-compose.yml         Single-app production Compose stack (Postgres, Redis, Portal)
  nginx.conf                 Reverse proxy config
  DEPLOYMENT-CHEATSHEET.md   Quick production commands
  MICROSERVICES-README.md    Split auth / microservices notes
  gcp/deploy.sh              Cloud Run + Firestore deployment script
  k8s/                       Kubernetes manifests (portal, auth, redis, ingress, cronjob)
```

## Quick commands

Run from the repository root:

```sh
# Build the universal image (or pass --backends / --sql-drivers to slim it down)
tools/build.sh --tag utsu-portal:local

# Start production-style local stack
tools/deploy.sh --image utsu-portal:local

# Stop the stack
tools/deploy.sh --down
```

For local development (live mounts, Vite dev server, mail sink, optional observability & bucket-test profiles), see [`dev-tools/README.md`](../dev-tools/README.md).

