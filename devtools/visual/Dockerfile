FROM node:22-bookworm-slim

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
WORKDIR /runner

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts \
    && npx --no-install playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* /root/.npm

COPY midscene.config.mjs portal.mjs portal.test.mjs ./
COPY cases/ ./cases/
RUN npm run check \
    && mkdir -p /runner/midscene_run \
    && chown node:node /runner/midscene_run

ENV HOME=/tmp \
    NPM_CONFIG_CACHE=/tmp/npm \
    MIDSCENE_RUN_DIR=/runner/midscene_run
USER node
CMD ["npm", "test"]
