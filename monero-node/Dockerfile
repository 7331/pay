# Your own Monero node: the official monerod binary (there is no official image) on distroless cc-debian13, like
# xmr-scanner. The hashes are from https://www.getmonero.org/downloads/hashes.txt, whose signature was checked on
# 2026-12-31 against binaryFate's key (81AC591FE9C4B65C5806AFC3F0AF4D462A0BDF92, utils/gpg_keys in monero-project/monero).
# A new release needs its version and both hashes here. Monero's network upgrades leave an old node behind.
FROM debian:trixie-slim AS download
ARG TARGETARCH
ARG MONERO_VERSION=v0.18.5.5
ARG SHA256_AMD64=143522112e46ff2a878e96986302da732fa51a34411e4a3a75e75c3775f82978
ARG SHA256_ARM64=c306baca2b9d7aba723ce8091f88439cb521000b7c330704fff48cacb91da47b
RUN apt-get update && apt-get install -y --no-install-recommends bzip2 ca-certificates curl
RUN set -eu; \
    case "${TARGETARCH}" in \
      amd64) platform=x64; expected_hash="${SHA256_AMD64}" ;; \
      arm64) platform=armv8; expected_hash="${SHA256_ARM64}" ;; \
      *) echo "no monerod is pinned for ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /monero.tar.bz2 "https://downloads.getmonero.org/cli/monero-linux-${platform}-${MONERO_VERSION}.tar.bz2"; \
    echo "${expected_hash}  /monero.tar.bz2" | sha256sum -c -; \
    mkdir /monero /data; \
    tar -xjf /monero.tar.bz2 -C /monero --strip-components=1

FROM gcr.io/distroless/cc-debian13:nonroot
COPY --from=download /monero/monerod /usr/local/bin/monerod
# A new named volume takes this folder's owner, so the nonroot user can write to it.
COPY --from=download --chown=nonroot:nonroot /data /data
USER nonroot
EXPOSE 18089
ENTRYPOINT ["/usr/local/bin/monerod"]
