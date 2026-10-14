#!/bin/zsh
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DIR="${JARVIS_SIGNING_DIR:-$ROOT/.signing}"
KC="$DIR/jarvis-dev.keychain-db"
NAME="Jarvis Local Dev"
PASS="jarvis"

if [[ -f "$KC" ]]; then
  echo "Signing identity already set up in $KC"
  exit 0
fi

mkdir -p "$DIR"
chmod 700 "$DIR"
cd "$DIR"

cat > cert.cnf <<EOF
[ req ]
distinguished_name = dn
x509_extensions = ext
prompt = no
[ dn ]
CN = $NAME
[ ext ]
basicConstraints = critical,CA:false
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
EOF

/usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config cert.cnf -keyout key.pem -out cert.pem 2>/dev/null
/usr/bin/openssl pkcs12 -export -inkey key.pem -in cert.pem -name "$NAME" -out id.p12 -passout "pass:$PASS"
chmod 600 key.pem id.p12

security create-keychain -p "$PASS" "$KC"
security set-keychain-settings "$KC"
security unlock-keychain -p "$PASS" "$KC"
security import id.p12 -k "$KC" -P "$PASS" -T /usr/bin/codesign >/dev/null
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$PASS" "$KC" >/dev/null

echo "Created a local code-signing identity \"$NAME\" in $KC"
echo "It never leaves this Mac. It keeps macOS permissions (Accessibility, Screen Recording, Automation) across rebuilds."
