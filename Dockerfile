# Imagen del lector y de la API. Base fijada por digest; dependencias con --require-hashes.
FROM python:3.12-slim@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54 AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# Parches de seguridad que la imagen base aún no trae (quitar cuando la base los incluya):
# - CVE-2026-85091 (zlib, HIGH): desbordamiento de heap en gz_vacate()
# - CVE-2026-124851 (zstd, HIGH): fuga de información por memoria sin inicializar
# - CVE-2026-136270 (glibc, HIGH): OUTPUT_CHARSET sin sanitizar
# - CVE-2026-107494 (OpenSSL, HIGH): denegación de servicio con tramas QUIC sin límite
# Sin versión fija a propósito: se toma el último parche de Debian; Trivy en CI verifica el resultado.
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends --only-upgrade zlib1g libzstd1 \
    libc6 libc-bin libssl3t64 openssl openssl-provider-legacy \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.lock.txt .
# ca_extra: certificado de un proxy corporativo/sandbox, solo si existe; no queda en la imagen.
RUN --mount=type=secret,id=ca_extra \
    if [ -f /run/secrets/ca_extra ]; then export PIP_CERT=/run/secrets/ca_extra; fi; \
    pip install --require-hashes --no-deps -r requirements.lock.txt

COPY finanzas/ finanzas/
RUN groupadd --system --gid 10001 finanzas \
 && useradd --system --uid 10001 --gid finanzas --no-create-home --shell /usr/sbin/nologin finanzas \
 && mkdir -p /datos /respaldos && chown finanzas:finanzas /datos /respaldos

USER 10001:10001
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import os,sys,time; sys.exit(0 if time.time()-int(open('/tmp/latido').read())<900 else 1)"]
CMD ["python", "-m", "finanzas.lector.servicio"]
