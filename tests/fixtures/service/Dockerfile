# syntax=docker/dockerfile:1
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY src/hello.c /src/
RUN mkdir /app && gcc -O2 -s -o /app/hello /src/hello.c

FROM scratch AS hello
COPY --from=app /app/hello /usr/bin/hello
COPY src/hello.1 /usr/share/man/man1/
COPY src/hello.service /usr/lib/systemd/system/
COPY src/sysusers.conf /usr/lib/sysusers.d/hello.conf
COPY src/tmpfiles.conf /usr/lib/tmpfiles.d/hello.conf
COPY src/hello.conf /etc/hello/
COPY src/LICENSE /usr/share/licenses/hello/LICENSE
