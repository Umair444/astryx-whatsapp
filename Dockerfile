# astryx-whatsapp: wacli (pinned by commit) + the MCP adapter, on a base pinned by digest.
FROM golang:1.27.4-alpine@sha256:0a5f7fe796599ff487605987432e7619ae45beeb2fba4c2ce0b907879932aebf AS build
# v0.28.0. Never a fork: what this plugin needs of wacli goes to wacli as a pull request
ARG WACLI_GIT=https://github.com/openclaw/wacli
ARG WACLI_COMMIT=60ba4e5dcc70c884b970ff3d0661cfd1553c0163
RUN apk add --no-cache build-base ca-certificates git
RUN git clone --quiet --no-checkout "$WACLI_GIT" /src && cd /src && git checkout --quiet --detach "$WACLI_COMMIT" \
    && test "$(git rev-parse HEAD)" = "$WACLI_COMMIT"
WORKDIR /src
RUN CGO_ENABLED=1 CGO_CFLAGS="-Wno-error=missing-braces" GOOS=linux \
    go build -tags sqlite_fts5 -trimpath -ldflags="-s -w" -o /out/wacli ./cmd/wacli

FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
RUN apk add --no-cache ca-certificates ffmpeg tzdata python3 \
    && python3 -m venv /app/venv
# every package, transitive ones included, pinned by hash (requirements.lock: uv pip compile --generate-hashes)
COPY requirements.lock /app/requirements.lock
RUN /app/venv/bin/pip install --no-cache-dir --require-hashes -r /app/requirements.lock
COPY --from=build /out/wacli /usr/local/bin/wacli
COPY adapter /app/adapter
# wacli's store is the plugin's own /data (its only writable mount; the container is read-only)
ENV HOME=/data/home WACLI_STORE_DIR=/data/store XDG_STATE_HOME=/data/state XDG_CONFIG_HOME=/data/config \
    XDG_CACHE_HOME=/data/cache PYTHONDONTWRITEBYTECODE=1
WORKDIR /data
ENTRYPOINT ["/app/venv/bin/python", "/app/adapter/server.py"]
