#!/bin/zsh
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DIR="${JARVIS_SIGNING_DIR:-$ROOT/.signing}"
KC="$DIR/jarvis-dev.keychain-db"
PASSFILE="$DIR/keychain-pass"
NAME="Jarvis Local Dev"

if [[ -f "$KC" ]]; then
  if [[ ! -f "$PASSFILE" ]]; then
    NEW=$(/usr/bin/openssl rand -hex 24)
    security set-keychain-password -o jarvis -p "$NEW" "$KC"
    (umask 077; print -r -- "$NEW" > "$PASSFILE")
    echo "Gave the signing keychain its own random password (saved in $PASSFILE)"
  fi
  exit 0
fi

mkdir -p "$DIR"
chmod 700 "$DIR"
cd "$DIR"
PASS=$(/usr/bin/openssl rand -hex 24)
(umask 077; print -r -- "$PASS" > "$PASSFILE")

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

(umask 077; /usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -config cert.cnf -keyout key.pem -out cert.pem 2>/dev/null)
(umask 077; /usr/bin/openssl pkcs12 -export -inkey key.pem -in cert.pem -name "$NAME" -out id.p12 -passout "file:$PASSFILE")

security create-keychain -p "$PASS" "$KC"
security set-keychain-settings "$KC"
security unlock-keychain -p "$PASS" "$KC"
security import id.p12 -k "$KC" -P "$PASS" -T /usr/bin/codesign >/dev/null
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$PASS" "$KC" >/dev/null
rm -f key.pem id.p12 cert.cnf

echo "Created a local code-signing identity \"$NAME\" in $KC"
echo "It never leaves this Mac. It keeps macOS permissions (Accessibility, Screen Recording, Automation) across rebuilds."
