FROM golang:1.26-trixie@sha256:d4ca7b1da911392371dfaa6475e733b7a6426da36ab8d28ccc7b0899c8191cf9 AS builder
WORKDIR /src
# CGO is disabled: neither kernel headers, C toolchains nor an SSH client are
# needed to build this HTTPS-only module graph. Remove them before compilation.
RUN apt-get update \
    && apt-get purge --auto-remove -y linux-libc-dev openssh-client gcc g++ make dpkg-dev \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY main.go ./
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOMAXPROCS=1 GOMEMLIMIT=768MiB
RUN version=$(go list -m -f '{{.Version}}' github.com/caddyserver/caddy/v2) \
    && go build -p=1 -mod=readonly -trimpath -ldflags="-s -w -X github.com/caddyserver/caddy/v2.CustomVersion=$version" -o /out/caddy . \
    && rm -rf /go/pkg/mod /root/.cache/go-build
FROM scratch AS runtime
COPY --from=builder /out/caddy /caddy
USER 10001:10001
ENTRYPOINT ["/caddy"]
