# syntax=docker/dockerfile:1
# Build from the repository root: docker buildx build -f docker/rpm-helper.Dockerfile .
ARG FEDORA_BASE=fedora:44@sha256:43b29f65a41eb9c35e1cd5323e3bdf3b655c2357a9f4f1ff2f9c2798e5045d80
FROM ${FEDORA_BASE}
RUN dnf install -y python3 rpm-build rpm-sign createrepo_c rpmlint && dnf clean all
COPY src/yesb /opt/yesb/yesb
ENV PYTHONPATH=/opt/yesb PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "-m", "yesb.helpers.runner"]
