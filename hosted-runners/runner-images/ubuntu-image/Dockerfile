# Ephemeral GitHub Actions runner image for the Fargate runner stack.
#
#   docker buildx build $(grep -E '^[A-Z_]+=' ../versions.env | sed 's/^/--build-arg /') \
#     --platform linux/amd64 -t <ecr-repo-uri>:latest --push .   # or linux/arm64
#
# Every version comes from ../versions.env, so none has a default here.
#
# The image architecture must match the stack's CpuArchitecture parameter.
# The Playwright and Claude Code images are built on this one, in
# ../playwright-image and ../claude-code-image.
ARG UBUNTU_VERSION
FROM ubuntu:${UBUNTU_VERSION} AS ubuntu

ARG TARGETARCH
ARG RUNNER_VERSION
ARG AWS_CLI_VERSION
ARG GH_CLI_VERSION

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git jq sudo unzip zip tar gzip libicu74 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -m -s /bin/bash runner \
 && echo "runner ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/runner

# Tools that GitHub-hosted runners preinstall and deploy workflows commonly call:
# AWS CLI v2 and the GitHub CLI.
RUN set -eux; \
    case "${TARGETARCH}" in amd64) aws_arch=x86_64 ;; arm64) aws_arch=aarch64 ;; *) echo "unsupported arch ${TARGETARCH}" >&2; exit 1 ;; esac; \
    curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-${aws_arch}-${AWS_CLI_VERSION:?}.zip" -o /tmp/awscli.zip; \
    unzip -q /tmp/awscli.zip -d /tmp; \
    /tmp/aws/install; \
    rm -rf /tmp/aws /tmp/awscli.zip; \
    curl -fsSL "https://github.com/cli/cli/releases/download/v${GH_CLI_VERSION:?}/gh_${GH_CLI_VERSION}_linux_${TARGETARCH}.deb" -o /tmp/gh.deb; \
    apt-get update; \
    apt-get install -y --no-install-recommends /tmp/gh.deb; \
    rm -rf /tmp/gh.deb /var/lib/apt/lists/*; \
    aws --version; gh --version

USER runner
WORKDIR /home/runner/actions-runner

RUN set -eux; \
    case "${TARGETARCH}" in amd64) arch=x64 ;; arm64) arch=arm64 ;; *) echo "unsupported arch ${TARGETARCH}" >&2; exit 1 ;; esac; \
    version="${RUNNER_VERSION:?}"; \
    curl -fsSL "https://github.com/actions/runner/releases/download/v${version}/actions-runner-linux-${arch}-${version}.tar.gz" | tar xz; \
    sudo ./bin/installdependencies.sh

# The supervisor runs as root and starts each runner as "runner". It lives
# outside the home directory, which it resets between jobs.
USER root
COPY --chmod=755 entrypoint.sh /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
