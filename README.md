# VPN Control

A self-hosted **Xray VLESS** management panel with a user portal, prepaid balance, per-device credentials, usage metering, and optional automatic restriction when a balance runs out.

Xray runs behind Caddy on **TCP 443** (VLESS + WebSocket + TLS), so the same domain serves both the web UI and the proxy. There is no WireGuard / UDP dependency.

## English

### Features

- **Xray VLESS + WS + TLS on TCP 443** — Caddy terminates TLS and reverse-proxies a random WebSocket path to Xray on `127.0.0.1:10000`; only that path is forwarded to Xray, everything else goes to the admin app.
- **Per-device credentials** — each device in the admin panel gets its own UUID and `vless://` link/QR code. A device can be disabled independently.
- **Web admin panel** — create/delete devices, assign them to users, disable/enable devices or accounts, top up balances, change prices, change the domain/currency, and restart Xray.
- **User portal** (`/user`) — users activate with a username and one-time activation code, set their own password and real name, then see each of their devices with a `vless://` QR code, link and `.txt` download, client downloads, balance, and password change.
- **Usage metering and balance** — Xray's Stats API reports per-device upload/download bytes; traffic is sampled every 10 seconds. Default price is **1.00 per 100 MB** (100 × 1024 × 1024 bytes); the currency symbol defaults to **¥** and is configurable in Admin → Global settings or with `install.sh --currency`. Price changes start a new billing period (old traffic at the old price, new traffic at the new price). Balances are deducted at 0.000001 precision.
- **Access restrictions** — a billable user with `balance <= 0` (when "auto-restrict" is enabled), a disabled account, or a disabled device is removed from the Xray client list; the client simply cannot connect. Top-up / re-enable / disabling auto-restrict restores the credential on the next refresh (clients need to reconnect). There is no captive-portal web page.
- **Client downloads** — `scripts/fetch-downloads.sh` fetches v2rayN (Windows/macOS) and v2rayNG (Android) from their official GitHub releases and verifies the 2dust PGP signatures. On iOS, free clients such as Karing, V2Box, or Streisand can import the same `vless://` link/QR code; Shadowrocket is supported too.
- **Bilingual UI** — English/Chinese based on the browser's `Accept-Language` header; `?lang=en` / `?lang=zh` overrides. The installer supports `--lang en|zh`.
- **Bilingual one-click installer** — Ubuntu/Debian, Caddy, Xray-core, Python/Flask, systemd units, and Xray config generation.

### Requirements

- Ubuntu 22.04/24.04 or Debian 12 server with systemd, root/sudo, and a public IPv4 address.
- A domain name whose DNS **A record** points to the server.
- Cloud firewall / security group allowing inbound **TCP 80 and TCP 443**.
- The installer installs Caddy (if missing), unzip, qrencode, python3-flask, python3-gunicorn, curl and gnupg. Existing services on 80/443/8097 may conflict.

### Quick install

```bash
git clone https://github.com/duhaoze2007/vpn-control.git
cd vpn-control
sudo bash install.sh --domain vpn.example.com
```

Optional flags:

```bash
sudo bash install.sh --domain vpn.example.com --currency '$' --lang en
```

After installation:

- Admin panel: `https://vpn.example.com/`
- User portal: `https://vpn.example.com/user`
- First admin password: `sudo cat /etc/vpn-admin/initial-password` (or reset with `sudo vpn-admin-passwd`).

### Clients

Create a user, create devices, and assign devices to the user. The user logs into `/user` and scans the device QR code or copies its `vless://` link.

- **iOS**: Karing, V2Box, Streisand (free; App Store) or Shadowrocket (paid).
- **Android**: v2rayNG (APK available in the user portal).
- **Windows / macOS**: v2rayN (downloads available in the user portal; the macOS package is unsigned, so run `xattr -cr /Applications/v2rayN.app` if macOS says it is damaged).
- Only one VPN can be active at a time on iOS. Free apps do not require a payment method; if an app is unavailable in your App Store region, use an Apple ID from another region.

### Billing and restrictions

- Traffic = sum of Xray Stats API `uplink + downlink` per device, attributed to the device owner.
- Sampling runs every 10 seconds in the `vpn-admin` service (`VPN_ADMIN_SAMPLER=1`). Xray counter resets (service restart) are handled like other counter resets; at most one sampling interval of traffic can be lost around a restart.
- Default price: 1.00 / 100 MB. The currency symbol is display-only.
- When "auto-restrict" is enabled, a billable user's devices are removed from the Xray config when balance reaches 0. Disabled devices/accounts are also removed. Restoring the account re-adds the credentials; clients must reconnect.
- Admin panel shows per-period usage and charges; balances are authoritative.

### Upgrade from the WireGuard release

Run the installer again from the new checkout. It will:

- stop and disable `wg-quick@wg0` and `vpn-portal` if they exist, remove the old portal service and `portal.py`;
- best-effort remove the old WireGuard/portal firewall rules;
- reuse `/etc/vpn-admin/users.json` and `clients.json`, assign a new Xray UUID to each existing device, and leave `/etc/wireguard` data on disk (unused);
- overwrite the Caddy site file with the new Xray route.

Users' old WireGuard configs stop working; they must log into `/user` and import the new per-device `vless://` config. Back up `/etc/vpn-admin` and `/etc/wireguard` first if you need a rollback.

### Security notes

- Xray listens only on `127.0.0.1:10000`; the Stats API listens only on `127.0.0.1:10085`. Caddy exposes only the random WebSocket path to Xray and the web UI on the same domain.
- `/etc/xray/config.json` (640 root:xray), `/etc/vpn-admin/*` (600 root), and the WA/WS path/UUIDs are credentials. Do not publish them.
- The admin panel runs as root via systemd (`vpn-admin.service`), so the host should be dedicated to this service.

### Repository layout

```
app.py                  Flask app (admin + user portal, Xray config sync, billing sampler)
templates/              Bilingual HTML templates
static/                 Icons
xray.service            Xray systemd unit
vpn-admin.service       Flask/gunicorn systemd unit
scripts/fetch-downloads.sh  Fetch v2rayN/v2rayNG packages + verify PGP signatures
install.sh              Bilingual Ubuntu/Debian installer
vpn-admin-passwd        Reset admin password
```

## 中文

自建 **Xray VLESS** 管理面板，带用户门户、预付费余额、按设备凭据、流量计费，以及余额不足时的自动限制。

Xray 通过 Caddy 运行在 **TCP 443**（VLESS + WebSocket + TLS），同一个域名同时提供网页和代理服务；不依赖 WireGuard / UDP。

### 功能

- **Xray VLESS + WS + TLS（TCP 443）**：Caddy 终止 TLS，把随机 WebSocket 路径反代到 `127.0.0.1:10000` 的 Xray；只有这个路径走 Xray，其他请求都进管理程序。
- **每台设备独立凭据**：管理面板里每台设备有自己的 UUID、`vless://` 链接和二维码；设备可以单独停用。
- **管理面板**：新建/删除设备、分配所属用户、停用/启用设备或账号、加余额、改价格、改域名/货币符号、重启 Xray。
- **用户门户（`/user`）**：用户用用户名 + 激活码首次激活，自行设置密码和真名；登录后看到名下每台设备的 `vless://` 二维码、链接、`.txt` 下载，客户端下载、余额和改密码。
- **流量计量与余额**：通过 Xray Stats API 取每台设备的上下行字节，每 10 秒采样。默认 **1.00 元 / 100 MB**（100 × 1024 × 1024 字节）；货币符号默认 **¥**，可在管理页全局设置或 `install.sh --currency` 修改。改价会开启新价格周期（旧流量按旧价、新流量按新价）；余额按 0.000001 元精度扣减。
- **访问限制**：开启自动限制后，计费用户余额 ≤ 0、账号停用或设备停用时，对应设备会从 Xray 配置中移除，客户端直接连不上；充值、解除停用或关闭自动限制后，下一次刷新/采样会恢复凭据（客户端需要重连）。没有强制门户提示页。
- **客户端下载**：`scripts/fetch-downloads.sh` 从官方 GitHub 发布下载 v2rayN（Windows/macOS）和 v2rayNG（Android），并校验 2dust 的 PGP 签名。iOS 可以用 Karing、V2Box、Streisand 等免费客户端导入同一个 `vless://` 链接/二维码，也支持 Shadowrocket。
- **中英双语界面**：按浏览器 `Accept-Language` 自动切换，支持 `?lang=en` / `?lang=zh`；安装脚本支持 `--lang en|zh`。
- **双语一键安装**：Ubuntu/Debian、Caddy、Xray-core、Python/Flask、systemd 单元和 Xray 配置自动生成。

### 环境要求

- Ubuntu 22.04/24.04 或 Debian 12，systemd、root/sudo、公网 IPv4。
- 一个 DNS **A 记录**指向本机的域名。
- 云防火墙/安全组放行入站 **TCP 80、TCP 443**。
- 安装脚本会安装 Caddy（如未安装）、unzip、qrencode、python3-flask、python3-gunicorn、curl、gnupg。80/443/8097 端口上的已有服务可能冲突。

### 快速安装

```bash
git clone https://github.com/duhaoze2007/vpn-control.git
cd vpn-control
sudo bash install.sh --domain vpn.example.com
```

可选参数：

```bash
sudo bash install.sh --domain vpn.example.com --currency '$' --lang zh
```

安装后：

- 管理页：`https://vpn.example.com/`
- 用户端：`https://vpn.example.com/user`
- 首次管理员密码：`sudo cat /etc/vpn-admin/initial-password`（或 `sudo vpn-admin-passwd` 重置）。

### 客户端

创建用户、创建设备，并把设备分配给用户。用户登录 `/user` 后扫描设备二维码或复制 `vless://` 链接。

- **iOS**：Karing、V2Box、Streisand（免费，App Store）或 Shadowrocket（付费）。
- **Android**：v2rayNG（APK 在用户端提供）。
- **Windows / macOS**：v2rayN（安装包在用户端提供；macOS 包未签名，首次打开若提示损坏需执行 `xattr -cr /Applications/v2rayN.app`）。
- iPhone 同时只能开一个 VPN。免费应用不需要绑定支付方式；如果当前 App Store 区搜不到，需要换外区 Apple ID。

### 计费与限制

- 流量 = Xray Stats API 每台设备的 `uplink + downlink` 之和，归属到设备 owner。
- `vpn-admin` 服务（`VPN_ADMIN_SAMPLER=1`）每 10 秒采样一次。Xray 进程重启导致计数清零时按归零处理；重启前后最多损失一个采样周期的流量。
- 默认单价：1.00 元 / 100 MB；货币符号只影响显示。
- 开启「自动断开」后，计费用户余额到 0 时名下设备会从 Xray 配置移除；设备/账号停用同样移除。恢复后重新写回，客户端需重连。
- 管理页显示各价格周期用量与金额；余额扣减为准。

### 从 WireGuard 版本升级

用新版代码重新运行安装脚本，会：

- 停用并禁用已有的 `wg-quick@wg0`、`vpn-portal`，移除旧 `vpn-portal.service` 和 `portal.py`；
- 尽力清理旧的 WireGuard / 门户防火墙规则；
- 保留 `/etc/vpn-admin/users.json` 和 `clients.json`，给每台既有设备补一个 Xray UUID；`/etc/wireguard` 数据留在磁盘但不再使用；
- 用新的 Xray 站点块覆盖 Caddy 站点文件。

用户旧的 WireGuard 配置会失效，需要重新登录 `/user` 导入新的每设备 `vless://` 配置。回滚前请备份 `/etc/vpn-admin` 和 `/etc/wireguard`。

### 安全说明

- Xray 入站只监听 `127.0.0.1:10000`，Stats API 只监听 `127.0.0.1:10085`；Caddy 仅把随机 WebSocket 路径暴露给 Xray，同一域名也提供管理页。
- `/etc/xray/config.json`（640 root:xray）、`/etc/vpn-admin/*`（600 root）、WS path 和 UUID 都是凭据，不要公开。
- 管理程序通过 systemd（`vpn-admin.service`）以 root 运行，主机应专用于此服务。

### 仓库结构

```
app.py                  Flask 应用（管理端 + 用户门户、Xray 配置同步、计费采样）
templates/              中英双语 HTML 模板
static/                 图标
xray.service            Xray systemd 单元
vpn-admin.service       Flask/gunicorn systemd 单元
scripts/fetch-downloads.sh  下载 v2rayN/v2rayNG 安装包并校验 PGP 签名
install.sh              Ubuntu/Debian 双语安装脚本
vpn-admin-passwd        重置管理员密码
```

## License

See [`LICENSE`](LICENSE).
