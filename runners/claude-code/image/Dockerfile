# Claude Code for the claude-code ECS task (../claude-code.yaml). No GitHub Actions
# runner in it: the workflow starts the task with run-task, and entrypoint.sh runs Claude.
#
#   docker buildx build $(grep -E '^[A-Z_]+=' ../versions.env | sed 's/^/--build-arg /') \
#     --platform linux/amd64 -t <ecr-repo-uri>:latest --push .   # or linux/arm64
#
# Every version comes from ../versions.env, so none has a default here. The image
# architecture must match the stack's CpuArchitecture parameter. No credentials are built in.
ARG NODE_VERSION
FROM node:${NODE_VERSION}-bookworm-slim

ARG TARGETARCH
ARG AWS_CLI_VERSION
ARG CLAUDE_CODE_VERSION
# The version stays the one built into the image.
ENV DISABLE_AUTOUPDATER=1

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl git jq unzip; \
    case "${TARGETARCH:?}" in amd64) a=x86_64 ;; arm64) a=aarch64 ;; *) exit 1 ;; esac; \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${a}-${AWS_CLI_VERSION:?}.zip" -o /tmp/awscli.zip; \
    unzip -q /tmp/awscli.zip -d /tmp; /tmp/aws/install; \
    rm -rf /tmp/aws /tmp/awscli.zip /var/lib/apt/lists/*; \
    npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION:?}"; \
    claude --version; aws --version; \
    useradd -m -s /bin/bash claude

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh
USER claude
WORKDIR /home/claude
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
