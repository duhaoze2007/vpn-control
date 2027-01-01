# VPN Control

A self-hosted WireGuard management panel with a user portal, prepaid balance, usage metering, and a captive-portal notice page for disabled accounts/devices or exhausted balances.

## English

### Features

- **Web admin panel** — create/delete WireGuard clients, download `.conf` files, show QR codes, view online/last-handshake/traffic status, and manage global settings (endpoint, DNS, AllowedIPs, MTU, WireGuard restart).
- **User portal** (`/user`) — users log in with a username and password. On first login they activate with a username and one-time activation code, set their own password, and enter their real name. The portal shows all devices assigned to the account with QR codes and config downloads, client downloads, balance, and password change.
- **Usage metering and balance** — traffic is measured as per-peer `rx + tx` in 10-second samples. Default price is **1.00 per 100 MB** (100 × 1024 × 1024 bytes); the currency symbol defaults to **¥** and is configurable in Admin → Global settings or with `install.sh --currency` (e.g. `$`, `€`, `RM`, `USD`). Changing the symbol only changes display; existing values are not converted. Price changes create new billing periods: traffic before the change is charged at the old price and traffic after it at the new price. The admin can top up any user's balance.
- **Access restrictions** — disable a device or an account at any time, or toggle automatic restriction when a billable user's balance reaches zero. Restricted devices keep their WireGuard peer and existing config (no need to reissue configs); other forwarded traffic is dropped and DNS/HTTP traffic is redirected to a notice page.
- **Captive portal page** — a small HTTP/DNS service serves a dark-themed notice page with reason-specific text:
  - Device disabled: “Your device has been disabled. Please contact the administrator.”
  - Account disabled: “Your account has been disabled. Please contact the administrator.”
  - Insufficient balance: “Insufficient balance. Please contact the administrator to top up and try again.”
  - The captive-portal page and the admin/user web UI are **bilingual (English/Chinese)** and automatically follow the browser's `Accept-Language` header (`?lang=en` / `?lang=zh` can override). Language switch links are shown in the pages.
- **Optional official client downloads** — `scripts/fetch-downloads.sh` mirrors official WireGuard installers for Windows and Android from `download.wireguard.com`.
- **Bilingual one-click installer** — `install.sh` detects the system locale (`zh*` → Chinese, otherwise English) and can be forced with `--lang en|zh`.

### Requirements

- A fresh Ubuntu 22.04/24.04 or Debian 12 server with systemd, root/sudo, and a public IPv4 address.
- A domain name whose DNS **A record** points to the server.
- Cloud firewall/security group allowing inbound **TCP 80, TCP 443, and UDP 51820** (or the UDP port you choose).
- Caddy and WireGuard are installed by the script through apt. Existing services on ports 80/443/8097 may conflict.

### Quick install

```bash
git clone https://github.com/duhaoze2007/vpn-control.git
cd vpn-control
sudo bash install.sh --domain vpn.example.com
```

Replace `vpn.example.com` with your own domain. Optional flags:

```bash
sudo bash install.sh --domain vpn.example.com --port 51820 --currency '$' --lang en
```

The installer:

1. installs `wireguard-tools`, `qrencode`, Flask, Gunicorn, iptables-persistent, Caddy and utilities;
2. deploys the app to `/opt/vpn-admin` and creates `/etc/vpn-admin` + `/etc/wireguard`;
3. writes `/etc/wireguard/wg0.conf` with `10.66.66.1/24` and a generated server key;
4. enables IPv4 forwarding and installs NAT/forwarding rules;
5. configures Caddy to reverse-proxy the panel over HTTPS (automatic Let's Encrypt certificate);
6. enables and starts `wg-quick@wg0`, `vpn-admin`, `vpn-portal`, and Caddy;
7. attempts to download official WireGuard client packages (optional; failures do not stop installation).

After installation:

- Admin panel: `https://<your-domain>/`
- User portal: `https://<your-domain>/user`
- First admin password (fresh install only): `sudo cat /etc/vpn-admin/initial-password`
- Reset admin password: `sudo vpn-admin-passwd`

DNS and cloud firewall changes may take a short while; the first TLS certificate usually issues 10–30 seconds after DNS is live.

### Using the panel

1. Log in to the admin panel.
2. In **Clients**, create a WireGuard client for each device and assign it to a user via the owner dropdown.
3. In **Users**, create a user (the system generates a 10-digit activation code) and choose whether the user is billed. Give the username + activation code to the user.
4. The user visits `/user`, completes first activation (sets password + real name), then sees QR codes and `.conf` downloads for their devices.
5. In **Billing**, set the price (per 100 MB) and add balance to users. The currency symbol can be changed in **Global settings**. Turn on **auto restriction** if you want billable users with balance ≤ 0 to be placed behind the notice page. Use **Disable device** / **Disable account** in the respective tables for manual restrictions.
6. A non-billable user (`Billing` off) is treated as unlimited (gold ∞), never charged, and not restricted for balance. Account/device disable still applies.

### How metering and restrictions work

- Every 10 seconds `vpn-admin` reads `wg show wg0 dump`, records the byte delta per peer into the current price period, and deducts `delta / UNIT_BYTES × price` from the balance at 0.000001 currency-unit precision for billable users.
- Price periods are stored in `/etc/vpn-admin/usage.json`. Existing periods keep their original price when the price changes.
- For a restricted device, iptables chain `VPN_PORTAL_FILTER` drops forwarded traffic from that device's tunnel IP, while `VPN_PORTAL_NAT` redirects UDP/TCP port 53 to `10.66.66.1:5354` and TCP 80/443 to `10.66.66.1:8096`.
- `portal.py` (service `vpn-portal.service`) answers all DNS A queries with `10.66.66.1` and serves the notice page. Paths other than `/` return HTTP 302 to `http://10.66.66.1/`, which can trigger the operating system's captive-portal prompt.
- The WireGuard peer is not removed, so the client can still complete a handshake and receive the notice page without downloading a new config.
- **HTTPS limitation:** third-party HTTPS sites cannot show our notice page — they will show certificate/TLS errors. Only HTTP requests (and our own portal URL) are intercepted. Captive-portal auto-popups are OS-dependent and are not guaranteed over a VPN; a restricted user can always open `http://10.66.66.1/` manually while the tunnel is up.

### Files and operations

| Path | Purpose |
|---|---|
| `/opt/vpn-admin/` | application (`app.py`, `portal.py`, templates, static, downloads) |
| `/etc/vpn-admin/config.json` | endpoint, port, DNS, AllowedIPs, MTU |
| `/etc/vpn-admin/clients.json` | devices (contains private keys; keep 0600/root only) |
| `/etc/vpn-admin/users.json` | accounts, password hashes, activation codes, balances, disabled flags |
| `/etc/vpn-admin/usage.json` | traffic baselines, price periods, per-user usage |
| `/etc/vpn-admin/auth.json` | admin password hash |
| `/etc/wireguard/wg0.conf` | generated WireGuard server config |
| `/etc/wireguard/clients/*.conf` | generated client configs |

Useful commands:

```bash
sudo wg show
sudo systemctl status vpn-admin vpn-portal wg-quick@wg0 caddy
sudo journalctl -u vpn-admin -f
sudo systemctl restart vpn-admin
sudo vpn-admin-passwd
sudo bash scripts/fetch-downloads.sh
```

Back up `/etc/vpn-admin/` and `/etc/wireguard/` together (they contain private keys). Never commit those directories or their contents to Git.

### Security notes

- The web app runs as root because it manages WireGuard and iptables. It binds only to `127.0.0.1:8097`; expose it only through Caddy with HTTPS.
- Change the first admin password immediately. Use a long, unique password.
- The portal DNS/HTTP service listens only on the WireGuard address `10.66.66.1` (ports 5354 and 8096); do not expose those ports publicly.
- Keep the server and packages updated, and restrict cloud firewall rules to the ports you actually need.
- The project is provided as-is under the MIT License; test in your own environment before production use.

---

## 中文

### 项目简介

自建 WireGuard 管理面板，带用户端、预付费余额、流量计费，以及余额不足/设备停用/账户停用时显示的强制门户提示页。

### 功能

- **网页管理端** — 创建/删除 WireGuard 客户端、下载 `.conf`、查看二维码、查看在线/最近握手/流量状态，以及全局设置（Endpoint、DNS、AllowedIPs、MTU、重启 WireGuard）。
- **用户端**（`/user`）— 用户用用户名和密码登录；首次通过「用户名 + 激活码」自行设置密码并填写真名。登录后可看到名下所有设备的二维码和配置下载、客户端安装包下载、余额和修改密码。
- **流量计量与余额** — 每 10 秒按 peer 的 `rx + tx` 采样计费。默认单价 **1.00 / 100 MB**（100 × 1024 × 1024 字节）；货币符号默认 **¥**，可在管理页「全局设置」或安装参数 `--currency` 自定义（如 `$`、`€`、`RM`、`USD`）。只改显示符号，不会换算已有数值。改价会开启新计费周期，之前流量按旧价、之后按新价。管理员可给任意用户充值余额。
- **访问限制** — 可随时停用设备或账户；对计费用户也可开启「余额 ≤ 0 自动限制」。受限设备保留 WireGuard peer 和现有配置，**不需要重新下发配置**，其他转发流量被丢弃，DNS/HTTP 被引导到提示页。
- **强制门户提示页** — HTTP/DNS 小服务提供深色主题提示页，按原因显示：
  - 设备停用：您的设备被停用，请联系管理员。
  - 账户停用：您的账户被停用，请联系管理员。
  - 余额不足：余额不足，请先联系管理员充值再使用。
  - 提示页、管理端和用户端界面均为中英双语，按浏览器 `Accept-Language` 自动切换（也可用 `?lang=en` / `?lang=zh` 手动指定），页面内也有语言切换链接。
- **可选官方客户端安装包镜像** — `scripts/fetch-downloads.sh` 从 `download.wireguard.com` 下载官方 Windows/Android 安装包。
- **中英双语一键部署脚本** — `install.sh` 按系统 locale 自动选择中文/英文（`zh*` 选中文，其余英文），也可用 `--lang en|zh` 强制指定。

### 环境要求

- Ubuntu 22.04/24.04 或 Debian 12，systemd，root/sudo，有公网 IPv4。
- 一个 DNS **A 记录**指向本机的域名。
- 云防火墙/安全组放行入站 **TCP 80、TCP 443、UDP 51820**（或你选择的 UDP 端口）。
- Caddy 与 WireGuard 由脚本通过 apt 安装；如果 80/443/8097 已被其他服务占用会冲突。

### 一键部署

```bash
git clone https://github.com/duhaoze2007/vpn-control.git
cd vpn-control
sudo bash install.sh --domain vpn.example.com
```

把 `vpn.example.com` 换成你自己的域名。可选参数：

```bash
sudo bash install.sh --domain vpn.example.com --port 51820 --currency '¥' --lang zh
```

脚本会：

1. 安装 `wireguard-tools`、`qrencode`、Flask、Gunicorn、iptables-persistent、Caddy 等依赖；
2. 把程序部署到 `/opt/vpn-admin`，创建 `/etc/vpn-admin` 和 `/etc/wireguard`；
3. 生成服务端密钥并写入 `/etc/wireguard/wg0.conf`（`10.66.66.1/24`）；
4. 开启 IPv4 转发，配置 NAT/转发规则；
5. 配置 Caddy HTTPS 反向代理（自动申请 Let's Encrypt 证书）；
6. 启用并启动 `wg-quick@wg0`、`vpn-admin`、`vpn-portal` 和 Caddy；
7. 顺手下载官方 WireGuard 客户端安装包（可选，失败不影响安装）。

安装完成后：

- 管理页：`https://<你的域名>/`
- 用户端：`https://<你的域名>/user`
- 首次管理员密码（仅全新安装）：`sudo cat /etc/vpn-admin/initial-password`
- 重置管理员密码：`sudo vpn-admin-passwd`

DNS 和云防火墙生效可能需要一点时间；DNS 生效后首次签发 TLS 证书通常需要 10–30 秒。

### 使用流程

1. 登录管理页。
2. 在「客户端」里为每台设备创建 WireGuard 客户端，并用「所属用户」下拉把它关联到用户。
3. 在「用户管理」创建用户名（自动生成 10 位激活码），选择是否计费。把用户名和激活码交给用户。
4. 用户打开 `/user` 完成首次激活（设置密码 + 填写真名），之后即可看到设备二维码和 `.conf` 下载。
5. 在「计费」里设置单价（每 100 MB）、给用户加余额；货币符号可在「全局设置」里修改。需要时开启「余额不足自动限制」。要手动限制时在对应表格点「停用设备」或「停用账号」。
6. 不计费用户（关闭计费）按无限（金色 ∞）处理，不扣款也不因余额受限；但账号/设备停用仍然生效。

### 计费与限制说明

- 后台每 10 秒读取 `wg show wg0 dump`，把每个 peer 的字节差记入当前价格周期；对计费用户按 `流量 / 单位字节 × 单价` 以 0.000001 个货币单位精度扣余额。
- 价格周期存在 `/etc/vpn-admin/usage.json`；改价后旧周期保留原价。
- 受限设备：iptables `VPN_PORTAL_FILTER` 丢弃该设备源 IP 的转发流量；`VPN_PORTAL_NAT` 把 UDP/TCP 53 重定向到 `10.66.66.1:5354`，把 TCP 80/443 重定向到 `10.66.66.1:8096`。
- `portal.py`（`vpn-portal.service`）把所有 DNS A 查询回答为 `10.66.66.1`，并返回提示页；除 `/` 外的路径返回 302 到 `http://10.66.66.1/`，用于触发系统强制门户提示。
- WireGuard peer 不会被移除，所以客户端还能完成握手并拿到提示页，不需要重新下载配置。
- **HTTPS 限制**：第三方 HTTPS 网站无法显示我们的提示页，只会报 TLS/证书错误；只有 HTTP 请求和门户地址本身能被拦截。系统自动弹窗取决于操作系统，在 VPN 上不保证成功；受限用户可在连接 VPN 时手动打开 `http://10.66.66.1/` 查看提示。

### 文件与运维

| 路径 | 说明 |
|---|---|
| `/opt/vpn-admin/` | 程序（`app.py`、`portal.py`、模板、静态资源、安装包） |
| `/etc/vpn-admin/config.json` | Endpoint、端口、DNS、AllowedIPs、MTU |
| `/etc/vpn-admin/clients.json` | 设备（含私钥，仅 root 0600） |
| `/etc/vpn-admin/users.json` | 用户、密码哈希、激活码、余额、停用标记 |
| `/etc/vpn-admin/usage.json` | 流量基线、价格周期、用户用量 |
| `/etc/vpn-admin/auth.json` | 管理员密码哈希 |
| `/etc/wireguard/wg0.conf` | 生成的 WireGuard 服务端配置 |
| `/etc/wireguard/clients/*.conf` | 生成的客户端配置 |

常用命令：

```bash
sudo wg show
sudo systemctl status vpn-admin vpn-portal wg-quick@wg0 caddy
sudo journalctl -u vpn-admin -f
sudo systemctl restart vpn-admin
sudo vpn-admin-passwd
sudo bash scripts/fetch-downloads.sh
```

备份时请一起备份 `/etc/vpn-admin/` 和 `/etc/wireguard/`（包含私钥）。不要把这两个目录或其中的内容提交到 Git。

### 安全提示

- Web 程序以 root 运行（需要操作 WireGuard 和 iptables），只监听 `127.0.0.1:8097`，请只通过 Caddy 的 HTTPS 暴露。
- 安装后请立即修改首次管理员密码，使用足够长且唯一的密码。
- 门户 DNS/HTTP 服务只监听 WireGuard 地址 `10.66.66.1`（端口 5354、8096），不要把这两个端口暴露到公网。
- 及时更新系统和软件包，云防火墙只放行真正需要的端口。
- 项目按 MIT License 提供，使用前请在自己的环境验证。

### License

MIT — see [LICENSE](LICENSE).
