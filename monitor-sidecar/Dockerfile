ARG BASE_IMAGE=registry.nysupport.wiki/wecube/monitor-exporter-sidecar:v1.1.0
FROM ${BASE_IMAGE}

ARG ELK_CA_TRUSTED_SHA256=
USER root
RUN apk add --no-cache curl aws-cli
RUN if [ -n "$ELK_CA_TRUSTED_SHA256" ]; then \
        printf '%s\n' "$ELK_CA_TRUSTED_SHA256" > /etc/monitor-sidecar-elk-ca.sha256; \
    fi
COPY --chmod=755 entrypoint.sh /bin/sidecar-entrypoint

USER 65534:65534
