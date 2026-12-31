# Portal image: runs on Cloud Run, Azure Container Apps, Fly, Kubernetes, or plain Docker. Pick the database at run time
# with PORTAL_STORE (see wiki/Deployment.md); PostgreSQL and MySQL SQL drivers are included, while Firestore is
# installed through the firestore extra and Azure SQL/ODBC remains a derived-image customization.
#
# Build it with tools/build.sh, which reads config/portal.yaml and passes PORTAL_PROGRAMS and the frontend
# UI_COMPOSITION and UI_PROGRAMS below. Core is always installed; programs are installed only when listed.

# Stage 1: build the frontends. The core-only bundle ships inside the core wheel; the bundle that is served is built
# for exactly the selected programs.
FROM node:22-bookworm-slim AS frontend
WORKDIR /repo
COPY web/package.json web/package-lock.json /repo/web/
RUN --mount=type=cache,target=/root/.npm npm --prefix web ci
# Copy only frontend inputs so Python-only changes under src/ do not invalidate the Vite build cache.
COPY src/agm/frontend ./src/agm/frontend
COPY src/chat/frontend ./src/chat/frontend
COPY src/clubs/frontend ./src/clubs/frontend
COPY src/sabp/frontend ./src/sabp/frontend
COPY src/senate/frontend ./src/senate/frontend
COPY src/voting/frontend ./src/voting/frontend
COPY config/conversion_tables/wfni_weights.csv ./config/conversion_tables/wfni_weights.csv
COPY web ./web
# Named so that they are not exported to Vite, which reads PORTAL_FRONTEND_COMPOSITION and PORTAL_FRONTEND_PROGRAMS.
ARG UI_COMPOSITION=full
ARG UI_PROGRAMS=
RUN npm --prefix web run build:core \
 && npm --prefix web run build \
 && case "${UI_COMPOSITION}" in \
      core-only) cp -r web/.core-dist /repo/served ;; \
      full) cp -r web/.dist /repo/served ;; \
      selected) PORTAL_FRONTEND_PROGRAMS="${UI_PROGRAMS}" npm --prefix web run build:subset \
                && cp -r web/.subset-dist /repo/served ;; \
      *) echo "unknown UI_COMPOSITION=${UI_COMPOSITION}" >&2; exit 1 ;; \
    esac

# Stage 2: build the split Python wheels so setuptools/wheel and source files stay out of the runtime image.
FROM python:3.12-slim AS builder
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY tools ./tools
COPY --from=frontend /repo/web/.core-dist /tmp/core-dist
COPY --from=frontend /repo/web/.dist /build/web/.dist
ARG PORTAL_VERSION=0.2.0
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install setuptools wheel \
 && python tools/build_split_distributions.py --version "${PORTAL_VERSION}" --out-dir /tmp/wheels --core-static-dir /tmp/core-dist

# Stage 3: clean runtime image containing only core plus the selected programs and static bundle.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=frontend /repo/served /opt/portal-static
ARG PORTAL_EXTRA_DEPS=""
ARG PORTAL_BACKENDS="firestore,sql,buckets"
ARG PORTAL_SQL_DRIVERS="psycopg[binary]>=3 pymysql"
ARG PORTAL_VERSION=0.2.0
ARG PORTAL_PROGRAMS="agm,sabp,clubs,senate,chat,voting"
# Extras belong to utsu-core, so they are requested from it directly. Branding is a separate distribution that is
# always installed; the theme actually shown comes from PORTAL_BRANDING_DIR when one is mounted.
RUN --mount=type=bind,from=builder,source=/tmp/wheels,target=/tmp/wheels \
    --mount=type=cache,target=/root/.cache/pip \
    extras="$(printf 'portal,%s%s' "${PORTAL_BACKENDS}" "${PORTAL_EXTRA_DEPS}" | sed 's/,,*/,/g; s/,$//')" \
 && programs="$(echo "${PORTAL_PROGRAMS}" | tr ',' '\n' | grep -v '^$' | sed "s/.*/utsu-program-&==${PORTAL_VERSION}/" | tr '\n' ' ')" \
 && pip install --find-links /tmp/wheels \
      "utsu-core[${extras}]==${PORTAL_VERSION}" "utsu-branding==${PORTAL_VERSION}" \
      ${programs} ${PORTAL_SQL_DRIVERS}
RUN useradd --system --no-create-home --uid 10001 app
USER 10001
LABEL ca.utsu.portal.programs="${PORTAL_PROGRAMS}"
ENV PORT=8080 PORTAL_APP=core:create_app PORTAL_STATIC_DIR=/opt/portal-static
# PORTAL_APP=core.authsvc:create_auth_app runs the standalone authentication service from the same image
CMD ["sh", "-c", "exec uvicorn --factory ${PORTAL_APP} --host 0.0.0.0 --port ${PORT} --no-server-header --proxy-headers --forwarded-allow-ips='*'"]
