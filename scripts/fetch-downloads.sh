#!/usr/bin/env bash
# Download the official v2rayN / v2rayNG client packages into the panel's downloads dir.
# The v2rayN packages and the v2rayNG APK are checked against the 2dust PGP signatures
# published on the GitHub release pages; SHA-256 checksums are generated locally.
set -euo pipefail

TARGET="${1:-/opt/vpn-admin/downloads}"
V2RAYN_TAG="7.25.6"
V2RAYNG_TAG="2.3.15"
V2RAYN_BASE="https://github.com/2dust/v2rayN/releases/download/$V2RAYN_TAG"
V2RAYNG_BASE="https://github.com/2dust/v2rayNG/releases/download/$V2RAYNG_TAG"

mkdir -p "$TARGET"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"

fetch() {
  local name="$1" url="$2"
  curl -fsSL --retry 3 --max-time 900 -o "$name" "$url"
}

echo "Fetching client packages..."
fetch v2rayN-windows-64.zip "$V2RAYN_BASE/v2rayN-windows-64.zip"
fetch v2rayN-windows-64.zip.sig "$V2RAYN_BASE/v2rayN-windows-64.zip.sig"
fetch v2rayN-macos-arm64.dmg "$V2RAYN_BASE/v2rayN-macos-arm64.dmg"
fetch v2rayN-macos-arm64.dmg.sig "$V2RAYN_BASE/v2rayN-macos-arm64.dmg.sig"
fetch v2rayN-macos-64.dmg "$V2RAYN_BASE/v2rayN-macos-64.dmg"
fetch v2rayN-macos-64.dmg.sig "$V2RAYN_BASE/v2rayN-macos-64.dmg.sig"
fetch v2rayNG_2.3.15_universal.apk "$V2RAYNG_BASE/v2rayNG_2.3.15_universal.apk"
fetch v2rayNG_2.3.15_universal.apk.sig "$V2RAYNG_BASE/v2rayNG_2.3.15_universal.apk.sig"
fetch v2rayN-public-key.asc "$V2RAYN_BASE/v2rayN-public-key.asc"

if command -v gpg >/dev/null 2>&1; then
  export GNUPGHOME="$WORK/gnupg"
  mkdir -p "$GNUPGHOME"
  chmod 700 "$GNUPGHOME"
  gpg --batch --import v2rayN-public-key.asc >/dev/null 2>&1
  for f in v2rayN-windows-64.zip v2rayN-macos-arm64.dmg v2rayN-macos-64.dmg v2rayNG_2.3.15_universal.apk; do
    gpg --batch --verify "$f.sig" "$f" >/dev/null 2>&1 || {
      echo "PGP signature verification failed for $f" >&2
      exit 1
    }
  done
  echo "PGP signatures verified."
else
  echo "gpg is required for PGP signature verification." >&2
  exit 1
fi

install -m 644 v2rayN-windows-64.zip v2rayN-macos-arm64.dmg v2rayN-macos-64.dmg v2rayNG_2.3.15_universal.apk "$TARGET/"
cd "$TARGET"
rm -f SHA256SUMS
sha256sum v2rayN-windows-64.zip v2rayN-macos-arm64.dmg v2rayN-macos-64.dmg v2rayNG_2.3.15_universal.apk > SHA256SUMS
chmod 644 SHA256SUMS
echo "Saved client packages and SHA256SUMS to $TARGET"
