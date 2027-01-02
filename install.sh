#!/usr/bin/env bash
# VPN Control one-click installer for Ubuntu/Debian (Xray VLESS + Caddy).
# Language is selected from the system locale and can be overridden with --lang en|zh.
set -euo pipefail

APP_DIR="/opt/vpn-admin"
DATA_DIR="/etc/vpn-admin"
XRAY_DIR="/etc/xray"
XRAY_OPT="/opt/xray"
CADDY_IMPORT="/etc/caddy/vpn-admin.caddy"
DOMAIN=""
CURRENCY="¥"
LANG_CODE=""
XRAY_VERSION="${XRAY_VERSION:-v26.12.31}"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

detect_lang() {
  local loc="${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"
  case "$loc" in
    zh*|*_CN*|*_TW*|*_HK*|*_SG*|*zh_*) printf 'zh\n' ;;
    *) printf 'en\n' ;;
  esac
}

LANG_CODE="$(detect_lang)"

say() {
  if [ "$LANG_CODE" = "zh" ]; then
    printf '%s\n' "$2"
  else
    printf '%s\n' "$1"
  fi
}

die() {
  say "Error: $1" "错误：$2" >&2
  exit 1
}

usage() {
  if [ "$LANG_CODE" = "zh" ]; then
    cat <<'EOF'
用法：sudo bash install.sh [选项]

  --domain <域名>   面板与 Xray 共用的公网域名（必填；DNS A 记录需指向本机）
  --currency <符号> 计费货币符号（默认 ¥，如 $ / € / RM / USD）
  --lang en|zh      强制安装脚本语言（默认跟随系统 locale）
  -h, --help        显示帮助

Xray 入口为 TCP 443（Caddy 反代 VLESS + WebSocket + TLS），无需额外的 WireGuard UDP 端口。
示例：
  sudo bash install.sh --domain vpn.example.com
  sudo bash install.sh --domain vpn.example.com --currency '¥' --lang en
EOF
  else
    cat <<'EOF'
Usage: sudo bash install.sh [options]

  --domain <domain>  Public domain shared by the panel and Xray (required; DNS A record must point here)
  --currency <sym>   Currency symbol shown in the panel (default ¥; e.g. $ / € / RM / USD)
  --lang en|zh       Force installer language (default follows the system locale)
  -h, --help         Show this help

The Xray endpoint is TCP 443 (Caddy reverse-proxies VLESS + WebSocket + TLS); no extra WireGuard UDP port is needed.
Examples:
  sudo bash install.sh --domain vpn.example.com
  sudo bash install.sh --domain vpn.example.com --currency '¥' --lang en
EOF
  fi
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --domain)
      [ "$#" -ge 2 ] || die "--domain needs a value" "--domain 需要一个值"
      DOMAIN="$2"; shift 2 ;;
    --domain=*)
      DOMAIN="${1#*=}"; shift ;;
    --currency)
      [ "$#" -ge 2 ] || die "--currency needs a value" "--currency 需要一个值"
      CURRENCY="$2"; shift 2 ;;
    --currency=*)
      CURRENCY="${1#*=}"; shift ;;
    --lang)
      [ "$#" -ge 2 ] || die "--lang needs en or zh" "--lang 需要 en 或 zh"
      LANG_CODE="$2"; shift 2 ;;
    --lang=*)
      LANG_CODE="${1#*=}"; shift ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      die "Unknown argument: $1" "未知参数：$1" ;;
  esac
done

case "$LANG_CODE" in
  en|zh) ;;
  *) die "Unsupported language: $LANG_CODE (use en or zh)" "不支持的语言：$LANG_CODE（用 en 或 zh）" ;;
esac

[ "${EUID:-$(id -u)}" -eq 0 ] || die "Run as root, e.g. sudo bash install.sh" "请以 root 运行，例如 sudo bash install.sh"
command -v apt-get >/dev/null 2>&1 || die "This installer supports Debian/Ubuntu (apt) only." "本脚本仅支持 Debian/Ubuntu（apt）。"
command -v systemctl >/dev/null 2>&1 || die "systemd is required." "需要 systemd。"

for f in app.py vpn-admin.service xray.service vpn-admin-passwd; do
  [ -f "$REPO_DIR/$f" ] || die "Missing file: $REPO_DIR/$f" "缺少文件：$REPO_DIR/$f"
done

if [ -z "$DOMAIN" ]; then
  if [ ! -t 0 ]; then
    die "No domain supplied. Use --domain <your-domain>." "未提供域名，请使用 --domain <你的域名>。"
  fi
  while [ -z "$DOMAIN" ]; do
    read -r -p "$(say 'Panel domain (e.g. vpn.example.com): ' '面板域名（例如 vpn.example.com）：')" DOMAIN \
      || die "No domain provided." "未提供域名。"
  done
fi
DOMAIN="$(printf '%s' "$DOMAIN" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
if ! printf '%s' "$DOMAIN" | grep -Eq '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$'; then
  die "Invalid domain: $DOMAIN" "域名格式不正确：$DOMAIN"
fi

[ -n "$CURRENCY" ] || die "Currency symbol cannot be empty." "计费货币符号不能为空。"
case "$CURRENCY" in
  *$'\n'*|*$'\r'*|*$'\t'*) die "Invalid currency symbol." "计费货币符号格式不正确。" ;;
esac
if [ "${#CURRENCY}" -gt 8 ]; then
  die "Currency symbol is too long (max 8 characters)." "计费货币符号过长（最多 8 个字符）。"
fi

say "VPN Control installer (Xray VLESS)" "VPN Control 安装程序（Xray VLESS）"
say "Domain: $DOMAIN | Xray endpoint: TCP 443 | Currency: $CURRENCY" "域名：$DOMAIN | Xray 入口：TCP 443 | 货币符号：$CURRENCY"
say "Make sure the DNS A record points to this server and the cloud firewall allows TCP 80 and TCP 443." \
    "请确认 DNS A 记录指向本机，并在云防火墙放行 TCP 80 和 TCP 443。"

export DEBIAN_FRONTEND=noninteractive
say "Installing dependencies..." "正在安装依赖..."
apt-get update -qq
apt-get install -y -qq unzip qrencode python3-flask python3-gunicorn curl ca-certificates gnupg iproute2 >/dev/null
if ! command -v caddy >/dev/null 2>&1; then
  say "Installing Caddy..." "正在安装 Caddy..."
  apt-get install -y -qq caddy >/dev/null || die "Could not install Caddy. Install it manually and re-run." "Caddy 安装失败，请手动安装后重试。"
fi

# Upgrade from the old WireGuard-based release: stop and disable its services.
systemctl stop vpn-admin 2>/dev/null || true
if systemctl list-unit-files 2>/dev/null | grep -q '^wg-quick@'; then
  systemctl disable --now wg-quick@wg0 2>/dev/null || true
fi
systemctl disable --now vpn-portal 2>/dev/null || true
rm -f /etc/systemd/system/vpn-portal.service
rm -f "$APP_DIR/portal.py"

# Best-effort cleanup of the old WireGuard forwarding/portal firewall rules.
if command -v iptables >/dev/null 2>&1; then
  igt() { iptables -t "$1" -C "${@:2}" 2>/dev/null && iptables -t "$1" -D "${@:2}" 2>/dev/null || true; }
  for _ in 1 2 3 4 5; do
    igt filter INPUT -i wg0 -j ACCEPT
    igt filter FORWARD -i wg0 -j VPN_PORTAL_FILTER
    igt filter FORWARD -i wg0 -o "$(ip -4 route show default | awk '{print $5; exit}')" -j ACCEPT
    igt filter FORWARD -i "$(ip -4 route show default | awk '{print $5; exit}')" -o wg0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
    igt nat PREROUTING -i wg0 -j VPN_PORTAL_NAT
    igt nat POSTROUTING -s 10.66.66.0/24 -o "$(ip -4 route show default | awk '{print $5; exit}')" -j MASQUERADE
  done
  iptables -F VPN_PORTAL_FILTER 2>/dev/null || true
  iptables -X VPN_PORTAL_FILTER 2>/dev/null || true
  iptables -t nat -F VPN_PORTAL_NAT 2>/dev/null || true
  iptables -t nat -X VPN_PORTAL_NAT 2>/dev/null || true
  if command -v netfilter-persistent >/dev/null 2>&1; then
    netfilter-persistent save >/dev/null 2>&1 || true
  fi
fi

say "Deploying application files..." "正在部署程序文件..."
install -d -m 755 "$APP_DIR" "$APP_DIR/templates" "$APP_DIR/static" "$APP_DIR/downloads"
install -m 644 "$REPO_DIR/app.py" "$APP_DIR/"
install -m 644 "$REPO_DIR/templates/"*.html "$APP_DIR/templates/"
install -m 644 "$REPO_DIR/static/"* "$APP_DIR/static/"
install -m 644 "$REPO_DIR/vpn-admin.service" "$REPO_DIR/xray.service" /etc/systemd/system/
install -m 755 "$REPO_DIR/vpn-admin-passwd" /usr/local/sbin/vpn-admin-passwd

say "Installing Xray-core $XRAY_VERSION..." "正在安装 Xray-core $XRAY_VERSION..."
case "$(uname -m)" in
  x86_64) XRAY_ASSET="Xray-linux-64.zip" ;;
  aarch64|arm64) XRAY_ASSET="Xray-linux-arm64-v8a.zip" ;;
  *) die "Unsupported CPU architecture: $(uname -m)" "不支持的 CPU 架构：$(uname -m)" ;;
esac
XRAY_TMP="$(mktemp -d)"
XRAY_BASE="https://github.com/XTLS/Xray-core/releases/download/$XRAY_VERSION"
curl -fsSL --retry 3 --max-time 300 -o "$XRAY_TMP/xray.zip" "$XRAY_BASE/$XRAY_ASSET"
curl -fsSL --retry 3 --max-time 60 -o "$XRAY_TMP/xray.zip.dgst" "$XRAY_BASE/$XRAY_ASSET.dgst"
XRAY_WANT="$(sed -n 's/^SHA2-256= //p' "$XRAY_TMP/xray.zip.dgst" | head -n1 | tr -d ' \r\n')"
XRAY_GOT="$(sha256sum "$XRAY_TMP/xray.zip" | awk '{print $1}')"
[ -n "$XRAY_WANT" ] && [ "$XRAY_WANT" = "$XRAY_GOT" ] || die "Xray archive checksum failed." "Xray 安装包校验失败。"
unzip -q "$XRAY_TMP/xray.zip" -d "$XRAY_TMP/out"
install -d -m 755 "$XRAY_OPT"
install -m 755 "$XRAY_TMP/out/xray" "$XRAY_OPT/xray"
for f in geoip.dat geosite.dat; do
  [ -f "$XRAY_TMP/out/$f" ] && install -m 644 "$XRAY_TMP/out/$f" "$XRAY_OPT/$f"
done
rm -rf "$XRAY_TMP"
id xray >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin xray
install -d -m 750 -o root -g xray "$XRAY_DIR"

install -d -m 700 "$DATA_DIR"
say "Writing configuration..." "正在写入配置..."
python3 - "$DATA_DIR/config.json" "$DOMAIN" "$CURRENCY" <<'PY'
import json
import sys

path, domain, currency = sys.argv[1], sys.argv[2], sys.argv[3]
cfg = {"endpoint": domain, "currency": currency}
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump(cfg, handle, indent=2)
    handle.write("\n")
import os
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY

if [ -f "$REPO_DIR/scripts/fetch-downloads.sh" ]; then
  say "Fetching Xray client packages (v2rayN / v2rayNG, optional)..." "正在下载 Xray 客户端安装包（v2rayN / v2rayNG，可选）..."
  bash "$REPO_DIR/scripts/fetch-downloads.sh" "$APP_DIR/downloads" || \
    say "Warning: client package download failed or was skipped; rerun scripts/fetch-downloads.sh later." \
        "提示：客户端安装包下载失败或已跳过，稍后可重新运行 scripts/fetch-downloads.sh。"
fi

WS_PATH="$(python3 - "$APP_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import app
app.ensure_initialized()
path = app.xray_ws_path() or app._new_xray_path()
text = app._build_xray_config(
    app.load_clients(), app.load_users(), app.load_usage_state(), path
)
app._atomic_write_xray(text)
print(path)
PY
)"
[ -n "$WS_PATH" ] || die "Could not generate the Xray WebSocket path." "无法生成 Xray WebSocket 路径。"
chmod 750 "$XRAY_DIR"
chmod 640 "$XRAY_DIR/config.json"

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null || true
  ufw allow 443/tcp >/dev/null || true
fi

say "Configuring Caddy..." "正在配置 Caddy..."
install -d -m 755 /etc/caddy
cat > "$CADDY_IMPORT" <<EOF
$DOMAIN {
	handle ${WS_PATH}* {
		reverse_proxy 127.0.0.1:10000
	}
	handle {
		encode zstd gzip
		header -Server
		reverse_proxy 127.0.0.1:8097
	}
}
EOF
chmod 644 "$CADDY_IMPORT"
if [ ! -f /etc/caddy/Caddyfile ]; then
  printf 'import %s\n' "$CADDY_IMPORT" > /etc/caddy/Caddyfile
fi
if ! grep -Fq "import $CADDY_IMPORT" /etc/caddy/Caddyfile; then
  printf '\nimport %s\n' "$CADDY_IMPORT" >> /etc/caddy/Caddyfile
fi
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl enable --now caddy
systemctl reload caddy 2>/dev/null || systemctl restart caddy

say "Starting services..." "正在启动服务..."
systemctl daemon-reload
systemctl enable xray.service
systemctl restart xray.service
systemctl enable vpn-admin.service
systemctl restart vpn-admin.service

say "Done." "部署完成。"
say "Admin panel:  https://$DOMAIN/" "管理页：https://$DOMAIN/"
say "User portal:  https://$DOMAIN/user" "用户端：https://$DOMAIN/user"
if [ -f "$DATA_DIR/initial-password" ]; then
  say "First admin password: sudo cat $DATA_DIR/initial-password" "首次管理员密码：sudo cat $DATA_DIR/initial-password"
else
  say "Existing admin password was kept. Reset with: sudo vpn-admin-passwd" "已保留原管理员密码。重置：sudo vpn-admin-passwd"
fi
say "First certificate issuance can take ~10-30 seconds after DNS is live." "DNS 生效后，首次签发 TLS 证书大约需要 10-30 秒。"
say "Open inbound ports in the cloud firewall: TCP 80 and TCP 443." "请在云防火墙放行入站：TCP 80、TCP 443。"
say "Users import their per-device vless:// link/QR from the user portal (Karing / v2rayN / v2rayNG)." \
    "用户从用户门户获取每台设备各自的 vless:// 链接/二维码（Karing / v2rayN / v2rayNG）。"
