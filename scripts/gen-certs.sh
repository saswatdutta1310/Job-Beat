#!/usr/bin/env bash
# Jobbeat dev certs: a CA, a server cert (localhost), and an agent client
# cert whose CN becomes the agent's host identity. NOT for production:
# self-signed, long-lived, no revocation.
set -euo pipefail

dir="${1:-certs}"
agent_cn="${2:-$(hostname)}"
mkdir -p "$dir"

# 1. Certificate authority
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout "$dir/ca.key" -out "$dir/ca.crt" -subj "/CN=Jobbeat Dev CA"

# 2. Server cert (CN=localhost, SAN for localhost + 127.0.0.1)
openssl req -newkey rsa:2048 -nodes \
  -keyout "$dir/server.key" -out "$dir/server.csr" -subj "/CN=localhost"
cat > "$dir/server.ext" <<EOF
subjectAltName=DNS:localhost,IP:127.0.0.1
basicConstraints=CA:FALSE
EOF
openssl x509 -req -days 825 -in "$dir/server.csr" \
  -CA "$dir/ca.crt" -CAkey "$dir/ca.key" -CAcreateserial \
  -out "$dir/server.crt" -extfile "$dir/server.ext"

# 3. Agent client cert: CN is the agent's host identity
openssl req -newkey rsa:2048 -nodes \
  -keyout "$dir/agent.key" -out "$dir/agent.csr" -subj "/CN=$agent_cn"
openssl x509 -req -days 825 -in "$dir/agent.csr" \
  -CA "$dir/ca.crt" -CAkey "$dir/ca.key" -CAcreateserial \
  -out "$dir/agent.crt"

rm -f "$dir"/*.csr "$dir"/*.ext
echo "generated in $dir/: ca.crt, server.crt/.key, agent.crt/.key (agent CN: $agent_cn)"
