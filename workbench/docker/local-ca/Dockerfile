# Local builds only: the office environment's Debian base plus a proxy's CA
# certificate.
#
# A TLS-intercepting corporate proxy re-signs every HTTPS download in
# the build, and the build's pip, uv, git and npm reject it. `build.sh` builds this
# image and hands it to the office environment's Dockerfile as its
# `debian:trixie-slim` through a named build context, so the Dockerfile itself
# stays untouched (07 §1). The certificate comes in through the `ca` context and
# is never committed. An image built this way carries the certificate: never
# push or publish it (09 §7.3).
FROM debian:trixie-slim

# The office environment's first step installs ca-certificates and runs
# update-ca-certificates, which folds everything here into
# /etc/ssl/certs/ca-certificates.crt.
COPY --from=ca extra-ca.crt /usr/local/share/ca-certificates/extra-ca.crt

# Debian's pip and git read the system store. uv and npm bring their own roots.
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    NODE_EXTRA_CA_CERTS=/usr/local/share/ca-certificates/extra-ca.crt

LABEL org.opencontainers.image.description="Local build base with an extra CA. Never publish."

# A base layer only: it runs nothing to check.
HEALTHCHECK NONE
