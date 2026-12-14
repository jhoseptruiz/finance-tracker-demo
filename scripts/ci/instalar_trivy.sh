#!/usr/bin/env bash
# Instala Trivy verificando el sha256 del binario (no usamos aquasecurity/trivy-action:
# tras el incidente de cadena de suministro de Trivy en 2026 se retiraron las versiones
# <= 0.69 y no podemos confirmar que el SHA de la action que fijamos sea confiable).
set -euo pipefail
VERSION="0.70.0"
SHA256="8b4376d5d6befe5c24d503f10ff136d9e0c49f9127a4279fd110b727929a5aa9"
dir="$(mktemp -d)"
curl -fsSL -o "$dir/trivy.tgz" \
  "https://github.com/aquasecurity/trivy/releases/download/v${VERSION}/trivy_${VERSION}_Linux-64bit.tar.gz"
echo "${SHA256}  $dir/trivy.tgz" | sha256sum -c -
tar -xzf "$dir/trivy.tgz" -C "$dir" trivy
install -m 0755 "$dir/trivy" "${1:-$HOME/.local/bin}/trivy"
"${1:-$HOME/.local/bin}/trivy" --version | head -1
