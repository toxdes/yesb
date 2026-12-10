# syntax=docker/dockerfile:1
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS app
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY src/greet.c /src/
RUN mkdir /app && gcc -O2 -static-pie -s -o /app/greet /src/greet.c

FROM scratch AS greet
COPY --from=app /app/greet /usr/bin/greet
COPY --chmod=0755 src/greet-shout /usr/bin/greet-shout
COPY src/greet.1 src/greet-shout.1 /usr/share/man/man1/
COPY src/LICENSE /usr/share/licenses/greet/LICENSE
