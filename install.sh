#!/usr/bin/env bash
# VPN Control one-click installer for Ubuntu/Debian.
# Language is selected from the system locale and can be overridden with --lang en|zh.
set -euo pipefail

APP_DIR="/opt/vpn-admin"
DATA_DIR="/etc/vpn-admin"
WG_DIR="/etc/wireguard"
CADDY_IMPORT="/etc/caddy/vpn-admin.caddy"
DOMAIN=""
PORT="51820"
CURRENCY="¥"
LANG_CODE=""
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

  --domain <域名>   面板使用的公网域名（必填；DNS A 记录需指向本机）
  --port <端口>     WireGuard UDP 监听端口（默认 51820）
  --currency <符号> 计费货币符号（默认 ¥，如 $ / € / RM / USD）
  --lang en|zh      强制安装脚本语言（默认跟随系统 locale）
  -h, --help        显示帮助

示例：
  sudo bash install.sh --domain vpn.example.com
  sudo bash install.sh --domain vpn.example.com --port 51820 --currency '¥' --lang en
EOF
  else
    cat <<'EOF'
Usage: sudo bash install.sh [options]

  --domain <domain>  Public domain for the panel (required; DNS A record must point here)
  --port <port>      WireGuard UDP listen port (default 51820)
  --currency <sym>   Currency symbol shown in the panel (default ¥; e.g. $ / € / RM / USD)
  --lang en|zh       Force installer language (default follows the system locale)
  -h, --help         Show this help

Examples:
  sudo bash install.sh --domain vpn.example.com
  sudo bash install.sh --domain vpn.example.com --port 51820 --currency '¥' --lang en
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
    --port)
      [ "$#" -ge 2 ] || die "--port needs a value" "--port 需要一个值"
      PORT="$2"; shift 2 ;;
    --port=*)
      PORT="${1#*=}"; shift ;;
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

for f in app.py portal.py vpn-admin.service vpn-portal.service vpn-admin-passwd; do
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

case "$PORT" in
  ''|*[!0-9]*) die "Invalid port: $PORT" "端口不正确：$PORT" ;;
esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "Port must be 1-65535" "端口必须在 1-65535 之间"
[ -n "$CURRENCY" ] || die "Currency symbol cannot be empty." "计费货币符号不能为空。"
case "$CURRENCY" in
  *$'\n'*|*$'\r'*|*$'\t'*) die "Invalid currency symbol." "计费货币符号格式不正确。" ;;
esac
if [ "${#CURRENCY}" -gt 8 ]; then
  die "Currency symbol is too long (max 8 characters)." "计费货币符号过长（最多 8 个字符）。"
fi

say "VPN Control installer" "VPN Control 安装程序"
say "Domain: $DOMAIN | WireGuard UDP port: $PORT | Currency: $CURRENCY" "域名：$DOMAIN | WireGuard UDP 端口：$PORT | 货币符号：$CURRENCY"
say "Make sure the DNS A record points to this server and the cloud firewall allows TCP 80, TCP 443 and UDP $PORT." \
    "请确认 DNS A 记录指向本机，并在云防火墙放行 TCP 80、TCP 443 和 UDP $PORT。"

export DEBIAN_FRONTEND=noninteractive
say "Installing dependencies..." "正在安装依赖..."
apt-get update -qq
apt-get install -y -qq wireguard-tools qrencode python3-flask python3-gunicorn iptables iptables-persistent iproute2 curl ca-certificates >/dev/null
if ! command -v caddy >/dev/null 2>&1; then
  say "Installing Caddy..." "正在安装 Caddy..."
  apt-get install -y -qq caddy >/dev/null || die "Could not install Caddy. Install it manually and re-run." "Caddy 安装失败，请手动安装后重试。"
fi

say "Deploying application files..." "正在部署程序文件..."
install -d -m 755 "$APP_DIR" "$APP_DIR/templates" "$APP_DIR/static" "$APP_DIR/downloads"
install -m 644 "$REPO_DIR/app.py" "$REPO_DIR/portal.py" "$APP_DIR/"
install -m 644 "$REPO_DIR/templates/"*.html "$APP_DIR/templates/"
install -m 644 "$REPO_DIR/static/"* "$APP_DIR/static/"
install -m 644 "$REPO_DIR/vpn-admin.service" "$REPO_DIR/vpn-portal.service" /etc/systemd/system/
install -m 755 "$REPO_DIR/vpn-admin-passwd" /usr/local/sbin/vpn-admin-passwd

if [ -f "$REPO_DIR/scripts/fetch-downloads.sh" ]; then
  say "Fetching official WireGuard client packages (optional)..." "正在下载官方 WireGuard 客户端安装包（可选）..."
  bash "$REPO_DIR/scripts/fetch-downloads.sh" "$APP_DIR/downloads" || \
    say "Warning: client package download failed or was skipped; rerun scripts/fetch-downloads.sh later." \
        "提示：客户端安装包下载失败或已跳过，稍后可重新运行 scripts/fetch-downloads.sh。"
fi

install -d -m 700 "$DATA_DIR" "$WG_DIR"

say "Writing configuration..." "正在写入配置..."
python3 - "$DATA_DIR/config.json" "$DOMAIN" "$PORT" "$CURRENCY" <<'PY'
import json
import os
import sys

path, domain, port, currency = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
cfg = {
    "endpoint": domain,
    "port": port,
    "dns": "1.1.1.1, 8.8.8.8",
    "allowed_ips": "0.0.0.0/0",
    "mtu": 1280,
    "currency": currency,
}
if os.path.exists(path):
    try:
        with open(path, encoding="utf-8") as handle:
            existing = json.load(handle)
        if isinstance(existing, dict):
            cfg.update(existing)
    except Exception:
        pass
cfg["endpoint"] = domain
cfg["port"] = port
cfg["currency"] = currency
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump(cfg, handle, indent=2)
    handle.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY

if [ ! -f "$WG_DIR/server.key" ]; then
  ( umask 077; wg genkey > "$WG_DIR/server.key" )
fi
chmod 600 "$WG_DIR/server.key"

python3 - "$APP_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import app
app.ensure_initialized()
app.write_server_config(app.load_clients())
PY

say "Configuring forwarding and firewall..." "正在配置转发和防火墙..."
printf 'net.ipv4.ip_forward=1\n' > /etc/sysctl.d/99-vpn-admin.conf
sysctl --system >/dev/null
IFACE="$(ip -4 route show default | awk '{print $5; exit}')"
[ -n "$IFACE" ] || die "Could not detect the default network interface." "无法识别默认网卡。"

ensure_ipt() {
  local table="$1"
  shift
  if ! iptables -t "$table" -C "$@" 2>/dev/null; then
    iptables -t "$table" -A "$@"
  fi
}

ensure_ipt filter INPUT -p udp --dport "$PORT" -j ACCEPT
ensure_ipt filter INPUT -i wg0 -j ACCEPT
ensure_ipt filter FORWARD -i wg0 -o "$IFACE" -j ACCEPT
ensure_ipt filter FORWARD -i "$IFACE" -o wg0 -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
ensure_ipt nat POSTROUTING -s 10.66.66.0/24 -o "$IFACE" -j MASQUERADE

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null || true
  ufw allow 443/tcp >/dev/null || true
  ufw allow "$PORT"/udp >/dev/null || true
fi

say "Configuring Caddy..." "正在配置 Caddy..."
install -d -m 755 /etc/caddy
cat > "$CADDY_IMPORT" <<EOF
$DOMAIN {
	encode zstd gzip
	header -Server
	reverse_proxy 127.0.0.1:8097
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
systemctl enable --now wg-quick@wg0
systemctl enable --now vpn-admin.service vpn-portal.service

python3 - "$APP_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import app
app.sync_portal_rules()
PY

if command -v netfilter-persistent >/dev/null 2>&1; then
  netfilter-persistent save >/dev/null
else
  install -d -m 755 /etc/iptables
  iptables-save > /etc/iptables/rules.v4
fi

say "Done." "部署完成。"
say "Admin panel:  https://$DOMAIN/" "管理页：https://$DOMAIN/"
say "User portal:  https://$DOMAIN/user" "用户端：https://$DOMAIN/user"
if [ -f "$DATA_DIR/initial-password" ]; then
  say "First admin password: sudo cat $DATA_DIR/initial-password" "首次管理员密码：sudo cat $DATA_DIR/initial-password"
else
  say "Existing admin password was kept. Reset with: sudo vpn-admin-passwd" "已保留原管理员密码。重置：sudo vpn-admin-passwd"
fi
say "First certificate issuance can take ~10-30 seconds after DNS is live." "DNS 生效后，首次签发 TLS 证书大约需要 10-30 秒。"
say "Open inbound ports in the cloud firewall: TCP 80, TCP 443, UDP $PORT." "请在云防火墙放行入站：TCP 80、TCP 443、UDP $PORT。"
say "WireGuard clients use Endpoint: $DOMAIN:$PORT" "WireGuard 客户端 Endpoint：$DOMAIN:$PORT"
