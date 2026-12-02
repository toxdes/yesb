# syntax=docker/dockerfile:1
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY src/hello.c /src/
RUN mkdir /app && gcc -O2 -s -o /app/hello /src/hello.c

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS package
RUN apt-get update && apt-get install -y --no-install-recommends python3 dpkg rpm
ARG TARGETARCH
WORKDIR /build
COPY --from=app /app/hello ./
COPY src/ ./
COPY --from=yesb / /yesb/
RUN python3 /yesb/package.py

FROM scratch
COPY --from=package /output/ /
