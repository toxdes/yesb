# syntax=docker/dockerfile:1
# Build from the repository root: docker buildx build -f docker/apt-helper.Dockerfile .
ARG DEBIAN_BASE=debian:trixie-slim@sha256:f6b08b09a05725f9431502d3b5714f5c4576e82c1a84fa1debe0c24a7e0c3ec4
FROM ${DEBIAN_BASE}
RUN apt-get update && apt-get install -y --no-install-recommends python3 dpkg lintian \
    && rm -rf /var/lib/apt/lists/*
COPY src/yesb /opt/yesb/yesb
ENV PYTHONPATH=/opt/yesb PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "-m", "yesb.helpers.runner"]
