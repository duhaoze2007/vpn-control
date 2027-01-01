#!/usr/bin/env python3
"""Captive portal for restricted VPN clients.

- HTTP on 10.66.66.1:8096: serves the notice page and 302-redirects all other paths
  to the portal so OS captive-portal detection can pop up.
- DNS on 10.66.66.1:5354 (UDP+TCP): answers every A query with 10.66.66.1.

iptables only redirects restricted clients (disabled device/user or balance due
with auto_disconnect on) here; all other forwarded traffic is dropped.
"""
from __future__ import annotations

import json
import socket
import socketserver
import struct
import threading
import time
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DATA_DIR = Path("/etc/vpn-admin")
CLIENTS_FILE = DATA_DIR / "clients.json"
USERS_FILE = DATA_DIR / "users.json"
USAGE_FILE = DATA_DIR / "usage.json"

PORTAL_IP = "10.66.66.1"
HTTP_BIND = ("10.66.66.1", 8096)
DNS_BIND = ("10.66.66.1", 5354)

TEXTS = {
    "en": {
        "title": "VPN Access Restricted",
        "balance": "Insufficient balance. Please contact the administrator to top up and try again.",
        "device": "Your device has been disabled. Please contact the administrator.",
        "account": "Your account has been disabled. Please contact the administrator.",
        "default": "Network access is restricted. Please contact the administrator.",
        "hint_balance": "Reconnect or refresh this page once the top-up is credited.",
        "hint_disabled": "Reconnect or refresh this page after the administrator re-enables it.",
    },
    "zh": {
        "title": "VPN 访问受限",
        "balance": "余额不足，请先联系管理员充值再使用。",
        "device": "您的设备被停用，请联系管理员。",
        "account": "您的账户被停用，请联系管理员。",
        "default": "当前网络访问受限，请联系管理员。",
        "hint_balance": "充值到账后重新连接或刷新页面即可恢复访问。",
        "hint_disabled": "管理员解除停用后重新连接或刷新页面即可恢复访问。",
    },
}


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def reason_for_ip(ip: str) -> str:
    clients = _load_json(CLIENTS_FILE, {}).get("clients", [])
    users = _load_json(USERS_FILE, {}).get("users", {})
    usage = _load_json(USAGE_FILE, {})
    if not isinstance(clients, list) or not isinstance(users, dict):
        return ""
    auto_disconnect = bool(usage.get("auto_disconnect", False)) if isinstance(usage, dict) else False
    for client in clients:
        if not isinstance(client, dict) or client.get("address") != ip:
            continue
        if client.get("disabled"):
            return "device"
        user = users.get(client.get("owner") or "")
        if not isinstance(user, dict):
            return ""
        if user.get("disabled"):
            return "account"
        if user.get("billable") and auto_disconnect:
            try:
                balance = Decimal(str(user.get("balance", "0")))
            except InvalidOperation:
                balance = Decimal("0")
            if balance <= 0:
                return "balance"
        return ""
    return ""


def pick_lang(accept_language: str, override: str = "") -> str:
    """Pick en/zh from an explicit ?lang= value or the browser's Accept-Language."""
    override = (override or "").strip().lower()
    if override.startswith("zh"):
        return "zh"
    if override.startswith("en"):
        return "en"
    weighted = []
    for index, part in enumerate((accept_language or "").split(",")):
        pieces = [piece.strip() for piece in part.split(";") if piece.strip()]
        if not pieces or not pieces[0]:
            continue
        tag = pieces[0].lower()
        quality = 1.0
        for piece in pieces[1:]:
            if piece.lower().startswith("q="):
                try:
                    quality = float(piece[2:])
                except ValueError:
                    quality = 0.0
        weighted.append((-quality, index, tag))
    for _, _, tag in sorted(weighted):
        if tag.startswith("zh"):
            return "zh"
        if tag.startswith("en"):
            return "en"
    return "en"


def page_bytes(reason: str, lang: str = "en") -> bytes:
    if lang not in TEXTS:
        lang = "en"
    texts = TEXTS[lang]
    message = texts.get(reason, texts["default"])
    hint = texts["hint_balance"] if reason == "balance" else texts["hint_disabled"]
    html_lang = "zh-CN" if lang == "zh" else "en"
    html = f"""<!doctype html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{texts["title"]}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;
  background:#04060e;color:#e8f0ff;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif}}
body::before{{content:"";position:fixed;inset:0;pointer-events:none;
  background:radial-gradient(700px 420px at 15% 0%,rgba(62,232,255,.16),transparent 65%),
             radial-gradient(720px 500px at 90% 10%,rgba(139,124,255,.15),transparent 65%)}}
.card{{position:relative;z-index:1;width:min(460px,100%);padding:34px 28px;text-align:center;
  background:rgba(13,21,40,.88);border:1px solid rgba(80,200,255,.24);border-radius:18px;
  box-shadow:0 22px 60px rgba(0,0,0,.45)}}
.logo{{width:52px;height:52px;margin:0 auto 18px;border-radius:14px;position:relative;
  background:linear-gradient(135deg,rgba(62,232,255,.16),rgba(139,124,255,.16));
  border:1px solid rgba(80,200,255,.55);box-shadow:0 0 24px rgba(62,232,255,.22)}}
.logo::before{{content:"";position:absolute;left:50%;top:50%;width:19px;height:19px;border-radius:5px;
  transform:translate(-50%,-50%) rotate(45deg);background:linear-gradient(135deg,#6ff2ff,#8b7cff)}}
h1{{margin:0 0 12px;font-size:19px;letter-spacing:1.5px}}
.msg{{margin:0;font-size:15px;line-height:1.75;color:#d5e5ff}}
.hint{{margin:16px 0 0;font-size:12px;line-height:1.6;color:#7f8dab}}
.langsw{{margin:14px 0 0;font-size:12px}}
.langsw a{{color:#3ee8ff;text-decoration:none;margin:0 5px}}
</style>
</head>
<body>
<div class="card">
  <div class="logo"></div>
  <h1>{texts["title"]}</h1>
  <p class="msg">{message}</p>
  <p class="hint">{hint}</p>
  <p class="langsw"><a href="/?lang=zh">中文</a> · <a href="/?lang=en">English</a></p>
</div>
</body>
</html>
"""
    return html.encode("utf-8")


class PortalHandler(BaseHTTPRequestHandler):
    server_version = "VPNPortal/1.0"

    def log_message(self, fmt, *args):  # keep journal quiet
        return

    def _send(self, status: int, body: bytes = b"", headers: dict | None = None, head: bool = False):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head and body:
            self.wfile.write(body)

    def _handle(self, head: bool):
        reason = reason_for_ip(self.client_address[0])
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        override = (query.get("lang") or [""])[0]
        lang = pick_lang(self.headers.get("Accept-Language", ""), override)
        if path in ("/", "/index.html", "/portal", "/portal/"):
            self._send(
                200,
                page_bytes(reason, lang),
                {"Content-Type": "text/html; charset=utf-8"},
                head=head,
            )
        else:
            self._send(
                302,
                b"",
                {"Location": f"http://{PORTAL_IP}/", "Content-Type": "text/plain"},
                head=head,
            )

    def do_GET(self):
        self._handle(False)

    def do_HEAD(self):
        self._handle(True)

    def do_POST(self):
        self._handle(False)


def dns_response(query: bytes) -> bytes | None:
    if len(query) < 12:
        return None
    tid = query[:2]
    flags = struct.unpack("!H", query[2:4])[0]
    if flags & 0x8000:  # already a response
        return None
    pos = 12
    while pos < len(query):
        length = query[pos]
        if length == 0:
            pos += 1
            break
        if length & 0xC0:
            return None
        pos += 1 + length
    if pos + 4 > len(query):
        return None
    qtype, qclass = struct.unpack("!HH", query[pos:pos + 4])
    question = query[12:pos + 4]
    rd = flags & 0x0100
    base_flags = 0x8000 | rd | 0x0080  # QR, RD, RA, NOERROR
    answer = b""
    answers = 0
    if qtype == 1 and qclass == 1:  # A IN -> 10.66.66.1
        answer = (
            b"\xc0\x0c"
            + struct.pack("!HHIH", 1, 1, 60, 4)
            + socket.inet_aton(PORTAL_IP)
        )
        answers = 1
    header = tid + struct.pack("!HHHHH", base_flags, 1, answers, 0, 0)
    return header + question + answer


class UDPDNSServer(socketserver.ThreadingUDPServer):
    allow_reuse_address = True
    daemon_threads = True


class UDPDNSHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        response = dns_response(data)
        if response:
            try:
                sock.sendto(response, self.client_address)
            except OSError:
                pass


class TCPDNSServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class TCPDNSHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            header = self.request.recv(2)
            if len(header) < 2:
                return
            length = struct.unpack("!H", header)[0]
            if length == 0 or length > 65535:
                return
            data = b""
            while len(data) < length:
                chunk = self.request.recv(length - len(data))
                if not chunk:
                    return
                data += chunk
            response = dns_response(data)
            if response:
                self.request.sendall(struct.pack("!H", len(response)) + response)
        except OSError:
            return


class PortalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    udp = UDPDNSServer(DNS_BIND, UDPDNSHandler)
    tcp = TCPDNSServer(DNS_BIND, TCPDNSHandler)
    httpd = PortalHTTPServer(HTTP_BIND, PortalHandler)
    for name, server in (("dns-udp", udp), ("dns-tcp", tcp), ("http", httpd)):
        threading.Thread(target=server.serve_forever, name=name, daemon=True).start()
    print(
        f"vpn-portal listening http={HTTP_BIND[0]}:{HTTP_BIND[1]} "
        f"dns={DNS_BIND[0]}:{DNS_BIND[1]}",
        flush=True,
    )
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
