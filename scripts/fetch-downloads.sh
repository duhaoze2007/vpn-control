#!/usr/bin/env bash
# Download the official WireGuard client packages into the panel's downloads dir.
# Files come from download.wireguard.com; hashes are generated locally.
set -euo pipefail

TARGET="${1:-/opt/vpn-admin/downloads}"
WIN_BASE="https://download.wireguard.com/windows-client"
ANDROID_BASE="https://download.wireguard.com/android-client"

mkdir -p "$TARGET"
cd "$TARGET"

fetch() {
  local name="$1" url="$2"
  curl -fsSL --retry 3 --max-time 180 -o "$name" "$url"
}

fetch wireguard-installer.exe "$WIN_BASE/wireguard-installer.exe"
fetch wireguard-amd64-1.1.1.msi "$WIN_BASE/wireguard-amd64-1.1.1.msi"
fetch wireguard-arm64-1.1.1.msi "$WIN_BASE/wireguard-arm64-1.1.1.msi"
fetch wireguard-x86-1.1.1.msi "$WIN_BASE/wireguard-x86-1.1.1.msi"
fetch com.wireguard.android-1.0.20260315.apk "$ANDROID_BASE/com.wireguard.android-1.0.20260315.apk"

chmod 644 wireguard-installer.exe wireguard-*.msi com.wireguard.android-*.apk
sha256sum wireguard-installer.exe wireguard-*.msi com.wireguard.android-*.apk > SHA256SUMS
chmod 644 SHA256SUMS
