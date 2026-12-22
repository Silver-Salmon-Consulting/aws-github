# Runner image with Node.js and Playwright's Chromium, for browser tests. Jobs here
# cannot use "container:", so this takes the place of mcr.microsoft.com/playwright.
#
# It is the ubuntu image plus Chromium, so build ../ubuntu-image first and name it:
#
#   docker buildx build $(grep -E '^[A-Z_]+=' ../versions.env | sed 's/^/--build-arg /') \
#     --build-arg UBUNTU_IMAGE=<ubuntu image> --platform linux/amd64 -t <tag> .
#
# The versions come from ../versions.env, so none has a default here (PLAYWRIGHT_ALSO may
# be empty: Playwright versions to install besides PLAYWRIGHT_VERSION). Both ARGs
# precede the first FROM so that FROM ${UBUNTU_IMAGE} can use the second.
ARG NODE_VERSION
ARG UBUNTU_IMAGE
FROM node:${NODE_VERSION}-bookworm-slim AS node

FROM ${UBUNTU_IMAGE}
ARG PLAYWRIGHT_VERSION
ARG PLAYWRIGHT_ALSO=""
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
USER root
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN set -eux; \
    ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm; \
    ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx; \
    cd /tmp; \
    for v in $(echo "${PLAYWRIGHT_ALSO}" | tr "," " ") "${PLAYWRIGHT_VERSION:?}"; do \
      npx -y "playwright@${v}" install --with-deps chromium; \
    done; \
    chown -R runner:runner "$PLAYWRIGHT_BROWSERS_PATH"; \
    rm -rf /root/.npm /var/lib/apt/lists/*
