#!/usr/bin/env python3
"""VPN Control - a small self-hosted WireGuard management panel.

Runs behind Caddy on 127.0.0.1:8097. Manages /etc/wireguard/wg0.conf and
/etc/vpn-admin/*.json. Single-user, password protected.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    flash,
    has_request_context,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)

WG_IFACE = "wg0"
WG_DIR = Path("/etc/wireguard")
WG_CONF = WG_DIR / "wg0.conf"
SERVER_KEY = WG_DIR / "server.key"
CLIENTS_DIR = WG_DIR / "clients"
DOWNLOADS_DIR = Path("/opt/vpn-admin/downloads")
STATIC_DIR = Path("/opt/vpn-admin/static")

DATA_DIR = Path("/etc/vpn-admin")
CONFIG_FILE = DATA_DIR / "config.json"
CLIENTS_FILE = DATA_DIR / "clients.json"
AUTH_FILE = DATA_DIR / "auth.json"
SECRET_FILE = DATA_DIR / "secret.key"
INITIAL_PASSWORD_FILE = DATA_DIR / "initial-password"
USERS_FILE = DATA_DIR / "users.json"
USAGE_FILE = DATA_DIR / "usage.json"

UNIT_BYTES = 100 * 1024 * 1024  # 计费单位：100 MB（1024 进制）
DEFAULT_PRICE = "1.00"          # 元 / 100 MB
BALANCE_QUANT = Decimal("0.000001")  # 余额内部精度：0.000001 元
PORTAL_DNS_PORT = 5354          # 受限客户端 DNS 重定向到本机 127.0.0.1:5354
PORTAL_HTTP_PORT = 8096         # 受限客户端 HTTP(S) 重定向到本机 127.0.0.1:8096

DEFAULT_CONFIG = {
    "endpoint": "vpn.example.com",
    "port": 51820,
    "dns": "1.1.1.1, 8.8.8.8",
    "allowed_ips": "0.0.0.0/0",
    "mtu": 1280,
    "currency": "¥",
}

# 官方安装包（下载到 /opt/vpn-admin/downloads，来源 wireguard.com）
DOWNLOADS = [
    {
        "slug": "windows-installer",
        "file": "wireguard-installer.exe",
        "platform": "Windows",
        "title": "官方安装器",
        "note_en": "10 / 11 / Server; selects and verifies the right architecture automatically",
        "note_zh": "10 / 11 / Server，自动匹配架构并校验",
    },
    {
        "slug": "windows-amd64",
        "file": "wireguard-amd64-1.1.1.msi",
        "platform": "Windows x64",
        "title": "MSI 安装包",
        "note_en": "Version 1.1.1",
        "note_zh": "版本 1.1.1",
    },
    {
        "slug": "windows-arm64",
        "file": "wireguard-arm64-1.1.1.msi",
        "platform": "Windows ARM64",
        "title": "MSI 安装包",
        "note_en": "Version 1.1.1",
        "note_zh": "版本 1.1.1",
    },
    {
        "slug": "windows-x86",
        "file": "wireguard-x86-1.1.1.msi",
        "platform": "Windows x86",
        "title": "MSI 安装包",
        "note_en": "Version 1.1.1",
        "note_zh": "版本 1.1.1",
    },
    {
        "slug": "android-apk",
        "file": "com.wireguard.android-1.0.20260315.apk",
        "platform": "Android",
        "title": "官方 APK",
        "note_en": "Version 1.0.20260315; signature verified",
        "note_zh": "版本 1.0.20260315，签名已校验",
    },
    {
        "slug": "checksums",
        "file": "SHA256SUMS",
        "platform": "校验值",
        "title": "SHA256SUMS",
        "note_en": "SHA-256 checksums for all packages",
        "note_zh": "全部安装包的 SHA-256",
    },
]
DOWNLOAD_BY_SLUG = {item["slug"]: item for item in DOWNLOADS}

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
HOST_RE = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)

LOCK = threading.RLock()
AUTH_LOCK = threading.Lock()
LOGIN_FAILURES: dict[str, tuple[int, float]] = {}
USER_LOGIN_FAILURES: dict[str, tuple[int, float]] = {}


# ───────────────────────────── file helpers ─────────────────────────────


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def _run(cmd, input_text: str | None = None, timeout: int = 20) -> str:
    try:
        result = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{' '.join(cmd)}: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"{' '.join(cmd)}: {detail or 'failed'}")
    return result.stdout


# ───────────────────────────── auth ─────────────────────────────


def _hash_password(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32
    ).hex()


def _write_auth(password: str) -> None:
    salt = os.urandom(16)
    record = {
        "algo": "scrypt",
        "n": 16384,
        "r": 8,
        "p": 1,
        "salt": salt.hex(),
        "hash": _hash_password(password, salt),
    }
    _atomic_write(AUTH_FILE, json.dumps(record, indent=2) + "\n")


def verify_password(password: str) -> bool:
    record = _read_json(AUTH_FILE, None)
    if not record:
        return False
    try:
        salt = bytes.fromhex(record["salt"])
        expected = record["hash"]
    except (KeyError, TypeError, ValueError):
        return False
    return hmac.compare_digest(_hash_password(password, salt), expected)


def set_password(password: str) -> None:
    with AUTH_LOCK:
        _write_auth(password)
        try:
            INITIAL_PASSWORD_FILE.unlink()
        except FileNotFoundError:
            pass


def ensure_initialized() -> None:
    WG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    CLIENTS_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not CONFIG_FILE.exists():
        _atomic_write(CONFIG_FILE, json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
    if not CLIENTS_FILE.exists():
        _atomic_write(CLIENTS_FILE, json.dumps({"clients": []}, indent=2) + "\n")
    if not SECRET_FILE.exists():
        _atomic_write(SECRET_FILE, secrets.token_hex(32) + "\n")
    if not AUTH_FILE.exists():
        initial = secrets.token_urlsafe(12)
        _atomic_write(INITIAL_PASSWORD_FILE, initial + "\n")
        _write_auth(initial)
    if not USERS_FILE.exists():
        _atomic_write(USERS_FILE, json.dumps({"users": {}}, indent=2) + "\n")
    if not USAGE_FILE.exists():
        initial_state = {
            "peers": {},
            "periods": [{"start": int(time.time()), "price": DEFAULT_PRICE}],
            "usage": {},
            "auto_disconnect": False,
        }
        _atomic_write(USAGE_FILE, json.dumps(initial_state, indent=2) + "\n")


# ───────────────────────────── users ─────────────────────────────


def normalize_username(name: str) -> str:
    return (name or "").strip().lower()


def _new_activation_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(10))


def _password_record(password: str) -> dict:
    salt = os.urandom(16)
    return {
        "algo": "scrypt",
        "n": 16384,
        "r": 8,
        "p": 1,
        "salt": salt.hex(),
        "hash": _hash_password(password, salt),
    }


def _check_password_record(record: dict | None, password: str) -> bool:
    if not isinstance(record, dict):
        return False
    try:
        salt = bytes.fromhex(record["salt"])
        expected = record["hash"]
    except (KeyError, TypeError, ValueError):
        return False
    return hmac.compare_digest(_hash_password(password, salt), expected)


def load_users() -> dict:
    data = _read_json(USERS_FILE, {"users": {}})
    users = data.get("users") if isinstance(data, dict) else None
    return users if isinstance(users, dict) else {}


def save_users(users: dict) -> None:
    _atomic_write(
        USERS_FILE,
        json.dumps({"users": users}, indent=2, ensure_ascii=False) + "\n",
    )


def create_user(username: str, billable: bool = True) -> dict:
    name = normalize_username(username)
    if not USERNAME_RE.match(name):
        raise ValueError(_t(
            "Username may contain lowercase letters, digits, - and _, 1-32 characters, starting with a letter or digit.",
            "用户名只能包含小写字母、数字、- 和 _，1-32 位，且以字母或数字开头",
        ))
    with LOCK:
        users = load_users()
        if name in users:
            raise ValueError(_t("Username already exists.", "用户名已存在"))
        user = {
            "username": name,
            "real_name": "",
            "activated": False,
            "activation_code": _new_activation_code(),
            "password": None,
            "billable": bool(billable),
            "balance": "0.000000",
            "balance_log": [],
            "disabled": False,
            "created": int(time.time()),
        }
        users[name] = user
        save_users(users)
        return user


def activate_user(username: str, code: str, password: str, real_name: str) -> dict:
    name = normalize_username(username)
    code = (code or "").strip().upper()
    real_name = (real_name or "").strip()
    if not real_name:
        raise ValueError(_t("Please enter your real name.", "请填写真实姓名"))
    if len(real_name) > 40 or any(ch in real_name for ch in "\r\n\t"):
        raise ValueError(_t("Invalid real name (1-40 characters).", "真实姓名格式不正确（1-40 个字符）"))
    if len(password or "") < 8:
        raise ValueError(_t("Password must be at least 8 characters.", "密码至少 8 位"))
    with LOCK:
        users = load_users()
        user = users.get(name)
        if not user:
            raise ValueError(_t("Username not found.", "用户名不存在"))
        if user.get("activated"):
            raise ValueError(_t("Account is already activated; please log in.", "账号已激活，请直接登录"))
        expected = str(user.get("activation_code") or "").upper()
        if not expected or not hmac.compare_digest(code, expected):
            raise ValueError(_t("Invalid activation code.", "激活码不正确"))
        user["password"] = _password_record(password)
        user["real_name"] = real_name
        user["activated"] = True
        user["activation_code"] = ""
        save_users(users)
        return user


def verify_user_password(username: str, password: str) -> bool:
    user = load_users().get(normalize_username(username))
    if not user or not user.get("activated"):
        return False
    return _check_password_record(user.get("password"), password)


def set_user_password(username: str, password: str) -> None:
    with LOCK:
        users = load_users()
        user = users.get(normalize_username(username))
        if not user:
            raise ValueError(_t("User not found.", "用户不存在"))
        user["password"] = _password_record(password)
        save_users(users)


def reset_user_activation(username: str) -> dict:
    with LOCK:
        users = load_users()
        user = users.get(normalize_username(username))
        if not user:
            raise ValueError(_t("User not found.", "用户不存在"))
        user.update(
            {
                "activated": False,
                "password": None,
                "real_name": "",
                "activation_code": _new_activation_code(),
            }
        )
        save_users(users)
        return user


def delete_user(username: str) -> None:
    name = normalize_username(username)
    with LOCK:
        users = load_users()
        if name not in users:
            raise ValueError(_t("User not found.", "用户不存在"))
        sample_usage()
        clients = load_clients()
        changed = False
        for client in clients:
            if client.get("owner") == name:
                client["owner"] = ""
                changed = True
        if changed:
            save_clients(clients)
        del users[name]
        save_users(users)
        state = load_usage_state()
        if name in state.get("usage", {}):
            del state["usage"][name]
            save_usage_state(state)
        _best_effort_refresh()


def set_user_billing(username: str, billable: bool) -> None:
    name = normalize_username(username)
    with LOCK:
        sample_usage()
        users = load_users()
        user = users.get(name)
        if not user:
            raise ValueError(_t("User not found.", "用户不存在"))
        user["billable"] = bool(billable)
        save_users(users)
        _best_effort_refresh()


def set_user_disabled(username: str, disabled: bool) -> None:
    name = normalize_username(username)
    with LOCK:
        users = load_users()
        user = users.get(name)
        if not user:
            raise ValueError(_t("User not found.", "用户不存在"))
        user["disabled"] = bool(disabled)
        save_users(users)
        _best_effort_refresh()


def set_client_disabled(client_name: str, disabled: bool) -> None:
    with LOCK:
        clients = load_clients()
        target = next((item for item in clients if item.get("name") == client_name), None)
        if not target:
            raise ValueError(_t("Client not found.", "客户端不存在"))
        target["disabled"] = bool(disabled)
        save_clients(clients)
        _best_effort_refresh()


# ───────────────────────────── wireguard ─────────────────────────────


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    stored = _read_json(CONFIG_FILE, {})
    if isinstance(stored, dict):
        cfg.update(stored)
    cfg["port"] = int(cfg["port"])
    return cfg


def save_config(cfg: dict) -> None:
    _atomic_write(CONFIG_FILE, json.dumps(cfg, indent=2) + "\n")


def load_clients() -> list[dict]:
    data = _read_json(CLIENTS_FILE, {"clients": []})
    clients = data.get("clients") if isinstance(data, dict) else None
    return clients if isinstance(clients, list) else []


def save_clients(clients: list[dict]) -> None:
    _atomic_write(CLIENTS_FILE, json.dumps({"clients": clients}, indent=2) + "\n")


def find_client(name: str) -> dict | None:
    for client in load_clients():
        if client.get("name") == name:
            return client
    return None


def server_private_key() -> str:
    return SERVER_KEY.read_text(encoding="utf-8").strip()


def server_public_key() -> str:
    return _run(["wg", "pubkey"], input_text=server_private_key()).strip()


def client_config_text(client: dict, cfg: dict | None = None) -> str:
    cfg = cfg or load_config()
    lines = [
        "[Interface]",
        f"PrivateKey = {client['private_key']}",
        f"Address = {client['address']}/32",
    ]
    mtu = int(cfg.get("mtu") or 0)
    if mtu > 0:
        lines.append(f"MTU = {mtu}")
    dns = str(cfg.get("dns", "")).strip()
    if dns:
        lines.append(f"DNS = {dns}")
    lines += [
        "",
        "[Peer]",
        f"PublicKey = {server_public_key()}",
        f"Endpoint = {cfg['endpoint']}:{cfg['port']}",
        f"AllowedIPs = {cfg['allowed_ips']}",
        "PersistentKeepalive = 25",
        "",
    ]
    return "\n".join(lines)


def write_server_config(clients: list[dict]) -> None:
    cfg = load_config()
    lines = [
        "[Interface]",
        "Address = 10.66.66.1/24",
        f"ListenPort = {cfg['port']}",
        f"PrivateKey = {server_private_key()}",
        "MTU = 1420",
        "",
    ]
    for client in clients:
        lines += [
            "[Peer]",
            f"# name: {client['name']}",
            f"PublicKey = {client['public_key']}",
            f"AllowedIPs = {client['address']}/32",
            "",
        ]
    _atomic_write(WG_CONF, "\n".join(lines))


def sync_client_files(clients: list[dict]) -> None:
    cfg = load_config()
    wanted = set()
    for client in clients:
        filename = f"{client['name']}.conf"
        wanted.add(filename)
        _atomic_write(CLIENTS_DIR / filename, client_config_text(client, cfg))
    for path in CLIENTS_DIR.glob("*.conf"):
        if path.name not in wanted:
            try:
                path.unlink()
            except FileNotFoundError:
                pass


def wg_apply() -> None:
    if subprocess.run(["wg", "show", WG_IFACE], capture_output=True).returncode != 0:
        _run(["systemctl", "start", "wg-quick@wg0"], timeout=25)
    stripped = _run(["wg-quick", "strip", WG_IFACE])
    fd, tmp = tempfile.mkstemp(prefix="vpn-wg-", suffix=".conf")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(stripped)
        os.chmod(tmp, 0o600)
        _run(["wg", "syncconf", WG_IFACE, tmp])
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def _next_address(clients: list[dict]) -> str:
    used = {client.get("address") for client in clients}
    for last in range(2, 255):
        address = f"10.66.66.{last}"
        if address not in used:
            return address
    raise ValueError(_t("Address pool is full (max 253 clients).", "地址池已满（最多 253 个客户端）"))


def add_client(name: str) -> dict:
    name = (name or "").strip()
    if not NAME_RE.match(name):
        raise ValueError(_t(
            "Name may contain letters, digits, - and _, 1-32 characters, starting with a letter or digit.",
            "名称只能包含字母、数字、- 和 _，1-32 位，且以字母或数字开头",
        ))
    with LOCK:
        clients = load_clients()
        if any(client.get("name", "").lower() == name.lower() for client in clients):
            raise ValueError(_t("A client with this name already exists.", "已存在同名客户端"))
        address = _next_address(clients)
        private_key = _run(["wg", "genkey"]).strip()
        public_key = _run(["wg", "pubkey"], input_text=private_key).strip()
        client = {
            "name": name,
            "address": address,
            "private_key": private_key,
            "public_key": public_key,
            "created": int(time.time()),
            "owner": "",
            "disabled": False,
        }
        old_clients = [dict(item) for item in clients]
        old_conf = WG_CONF.read_text(encoding="utf-8") if WG_CONF.exists() else None
        clients.append(client)
        save_clients(clients)
        try:
            write_server_config(clients)
            sync_client_files(clients)
            wg_apply()
        except Exception:
            save_clients(old_clients)
            if old_conf is not None:
                _atomic_write(WG_CONF, old_conf)
            try:
                wg_apply()
            except Exception:
                pass
            raise
        try:
            sample_usage()
        except Exception:
            pass
        return client


def delete_client(name: str) -> None:
    with LOCK:
        try:
            sample_usage()
        except Exception:
            pass
        clients = load_clients()
        target = next((c for c in clients if c.get("name") == name), None)
        if not target:
            raise ValueError(_t("Client not found.", "客户端不存在"))
        old_clients = [dict(item) for item in clients]
        old_conf = WG_CONF.read_text(encoding="utf-8") if WG_CONF.exists() else None
        remaining = [c for c in clients if c.get("name") != name]
        save_clients(remaining)
        try:
            write_server_config(remaining)
            sync_client_files(remaining)
            wg_apply()
        except Exception:
            save_clients(old_clients)
            if old_conf is not None:
                _atomic_write(WG_CONF, old_conf)
            try:
                wg_apply()
            except Exception:
                pass
            raise
        _best_effort_refresh()


def wg_runtime() -> dict:
    try:
        output = _run(["wg", "show", WG_IFACE, "dump"])
    except RuntimeError as exc:
        return {"up": False, "error": str(exc), "listen_port": None, "peers": {}}
    lines = [line for line in output.splitlines() if line.strip()]
    if not lines:
        return {"up": False, "error": "no interface", "listen_port": None, "peers": {}}
    iface = lines[0].split("\t")
    listen_port = iface[2] if len(iface) > 2 else ""
    peers: dict[str, dict] = {}
    for line in lines[1:]:
        fields = line.split("\t")
        if len(fields) < 8:
            continue
        peers[fields[0]] = {
            "endpoint": "" if fields[2] == "(none)" else fields[2],
            "allowed_ips": fields[3],
            "handshake": int(fields[4] or 0),
            "rx": int(fields[5] or 0),
            "tx": int(fields[6] or 0),
        }
    return {"up": True, "error": "", "listen_port": listen_port, "peers": peers}


# ───────────────────────────── usage / billing ─────────────────────────────


def load_usage_state() -> dict:
    state = _read_json(USAGE_FILE, None)
    if not isinstance(state, dict):
        state = {
            "peers": {},
            "periods": [{"start": int(time.time()), "price": DEFAULT_PRICE}],
            "usage": {},
        }
        save_usage_state(state)
        return state
    if not isinstance(state.get("peers"), dict):
        state["peers"] = {}
    if not isinstance(state.get("usage"), dict):
        state["usage"] = {}
    periods = state.get("periods")
    if not isinstance(periods, list) or not periods:
        state["periods"] = [{"start": int(time.time()), "price": DEFAULT_PRICE}]
    if not isinstance(state.get("auto_disconnect"), bool):
        state["auto_disconnect"] = False
    return state


def save_usage_state(state: dict) -> None:
    _atomic_write(USAGE_FILE, json.dumps(state, indent=2) + "\n")


def sample_usage() -> None:
    """Account WireGuard byte counters, deduct balances, sync portal firewall rules."""
    with LOCK:
        state = load_usage_state()
        users = load_users()
        clients = load_clients()
        runtime = wg_runtime()
        if not runtime.get("up"):
            _best_effort_refresh()
            return
        peers = runtime.get("peers", {})
        owners = {client.get("public_key"): client.get("owner") for client in clients}
        current_period = str(len(state["periods"]) - 1)
        price = _dec(state["periods"][-1].get("price", DEFAULT_PRICE))
        changed = False
        users_changed = False
        for pubkey, peer in peers.items():
            rx = int(peer.get("rx", 0) or 0)
            tx = int(peer.get("tx", 0) or 0)
            prev = state["peers"].get(pubkey)
            if not isinstance(prev, dict):
                state["peers"][pubkey] = {"rx": rx, "tx": tx}
                changed = True
                continue
            prev_rx = int(prev.get("rx", 0) or 0)
            prev_tx = int(prev.get("tx", 0) or 0)
            if rx == prev_rx and tx == prev_tx:
                continue
            delta_rx = rx - prev_rx if rx >= prev_rx else rx
            delta_tx = tx - prev_tx if tx >= prev_tx else tx
            state["peers"][pubkey] = {"rx": rx, "tx": tx}
            changed = True
            delta = delta_rx + delta_tx
            owner = owners.get(pubkey)
            if delta <= 0 or not owner:
                continue
            user = users.get(owner)
            if not user or not user.get("billable"):
                continue
            per_user = state["usage"].setdefault(owner, {})
            per_user[current_period] = int(per_user.get(current_period, 0)) + delta
            cost = (
                _dec(delta) / _dec(UNIT_BYTES) * price
            ).quantize(BALANCE_QUANT, rounding=ROUND_HALF_UP)
            balance = get_balance(user) - cost
            user["balance"] = f"{balance:.6f}"
            users_changed = True
        live = {client.get("public_key") for client in clients}
        for pubkey in list(state["peers"].keys()):
            if pubkey not in live:
                del state["peers"][pubkey]
                changed = True
        if changed:
            save_usage_state(state)
        if users_changed:
            save_users(users)
        _best_effort_refresh()


def _usage_loop() -> None:
    while True:
        try:
            sample_usage()
        except Exception as exc:  # noqa: BLE001 - keep the sampler alive
            print(f"[usage-sampler] {exc}", file=sys.stderr, flush=True)
        time.sleep(10)


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def format_mb(num_bytes: int) -> str:
    return f"{_dec(int(num_bytes or 0)) / Decimal(1024 * 1024):.2f}"


def get_balance(user: dict) -> Decimal:
    return _dec(user.get("balance", "0"))


def format_balance(value) -> str:
    amount = _dec(value)
    if amount == 0:
        return "0.00"
    if abs(amount) < Decimal("0.01"):
        return f"{amount:.4f}"
    return f"{amount:.2f}"


def user_is_suspended(
    username: str, users: dict | None = None, state: dict | None = None
) -> bool:
    """余额受限条件：自动断开开关开启、用户计费开启、余额 <= 0。"""
    if not username:
        return False
    if state is None:
        state = load_usage_state()
    if not state.get("auto_disconnect", False):
        return False
    if users is None:
        users = load_users()
    user = users.get(username)
    if not user or not user.get("billable"):
        return False
    return get_balance(user) <= 0


def client_restriction_reason(client: dict, users: dict, state: dict) -> str:
    """返回受限原因：device / account / balance；空字符串表示放行。"""
    if client.get("disabled"):
        return "device"
    owner = client.get("owner") or ""
    user = users.get(owner)
    if not user:
        return ""
    if user.get("disabled"):
        return "account"
    if (
        user.get("billable")
        and state.get("auto_disconnect", False)
        and get_balance(user) <= 0
    ):
        return "balance"
    return ""


def _iptables(args: list[str], check: bool = False):
    try:
        result = subprocess.run(
            ["iptables", *args], capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"iptables {' '.join(args)}: {exc}") from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"iptables {' '.join(args)}: {detail or 'failed'}")
    return result


def restricted_client_addresses() -> list[str]:
    users = load_users()
    state = load_usage_state()
    clients = load_clients()
    addresses: set[str] = set()
    for client in clients:
        if client_restriction_reason(client, users, state):
            address = client.get("address")
            if address:
                addresses.add(address)
    return sorted(addresses)


def sync_portal_rules() -> None:
    """保持 VPN_PORTAL_FILTER / VPN_PORTAL_NAT 与当前受限设备一致。

    受限设备仍保留在 wg0 里，但转发流量被 DROP；DNS/HTTP(S) 被重定向到本机门户。
    """
    with LOCK:
        addresses = restricted_client_addresses()
        _iptables(["-N", "VPN_PORTAL_FILTER"])
        if _iptables(
            ["-C", "FORWARD", "-i", "wg0", "-j", "VPN_PORTAL_FILTER"]
        ).returncode != 0:
            _iptables(
                ["-I", "FORWARD", "1", "-i", "wg0", "-j", "VPN_PORTAL_FILTER"],
                check=True,
            )
        _iptables(["-t", "nat", "-N", "VPN_PORTAL_NAT"])
        if _iptables(
            ["-t", "nat", "-C", "PREROUTING", "-i", "wg0", "-j", "VPN_PORTAL_NAT"]
        ).returncode != 0:
            _iptables(
                ["-t", "nat", "-I", "PREROUTING", "1", "-i", "wg0", "-j", "VPN_PORTAL_NAT"],
                check=True,
            )

        filter_out = _iptables(["-S", "VPN_PORTAL_FILTER"])
        if filter_out.returncode != 0:
            raise RuntimeError(
                (filter_out.stderr or filter_out.stdout or "iptables chain missing").strip()
            )
        current_filter: list[str] = []
        for line in filter_out.stdout.splitlines():
            if (
                line.startswith("-A VPN_PORTAL_FILTER ")
                and " -s " in line
                and " -j DROP" in line
            ):
                try:
                    current_filter.append(
                        line.split(" -s ", 1)[1].split()[0].split("/")[0]
                    )
                except IndexError:
                    pass

        nat_out = _iptables(["-t", "nat", "-S", "VPN_PORTAL_NAT"])
        if nat_out.returncode != 0:
            raise RuntimeError(
                (nat_out.stderr or nat_out.stdout or "iptables nat chain missing").strip()
            )
        nat_counts: dict[str, int] = {}
        for line in nat_out.stdout.splitlines():
            if line.startswith("-A VPN_PORTAL_NAT ") and " -s " in line:
                try:
                    ip = line.split(" -s ", 1)[1].split()[0].split("/")[0]
                except IndexError:
                    continue
                nat_counts[ip] = nat_counts.get(ip, 0) + 1

        if (
            sorted(current_filter) == addresses
            and set(nat_counts.keys()) == set(addresses)
            and all(count == 4 for count in nat_counts.values())
        ):
            return

        _iptables(["-F", "VPN_PORTAL_FILTER"], check=True)
        _iptables(["-t", "nat", "-F", "VPN_PORTAL_NAT"], check=True)
        for address in addresses:
            _iptables(["-A", "VPN_PORTAL_FILTER", "-s", address, "-j", "DROP"], check=True)
            _iptables(
                ["-t", "nat", "-A", "VPN_PORTAL_NAT", "-s", address, "-p", "udp",
                 "--dport", "53", "-j", "REDIRECT", "--to-ports", str(PORTAL_DNS_PORT)],
                check=True,
            )
            _iptables(
                ["-t", "nat", "-A", "VPN_PORTAL_NAT", "-s", address, "-p", "tcp",
                 "--dport", "53", "-j", "REDIRECT", "--to-ports", str(PORTAL_DNS_PORT)],
                check=True,
            )
            _iptables(
                ["-t", "nat", "-A", "VPN_PORTAL_NAT", "-s", address, "-p", "tcp",
                 "--dport", "80", "-j", "REDIRECT", "--to-ports", str(PORTAL_HTTP_PORT)],
                check=True,
            )
            _iptables(
                ["-t", "nat", "-A", "VPN_PORTAL_NAT", "-s", address, "-p", "tcp",
                 "--dport", "443", "-j", "REDIRECT", "--to-ports", str(PORTAL_HTTP_PORT)],
                check=True,
            )


def _best_effort_refresh() -> None:
    try:
        sync_portal_rules()
    except Exception as exc:  # noqa: BLE001
        print(f"[vpn-admin] portal firewall sync failed: {exc}", file=sys.stderr, flush=True)


def top_up_user(username: str, amount_text: str) -> dict:
    text = (amount_text or "").strip()
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(_t("Invalid amount.", "金额格式不正确")) from exc
    if not amount.is_finite() or amount <= 0:
        raise ValueError(_t("Top-up amount must be greater than 0.", "充值金额必须大于 0"))
    if amount > Decimal("100000"):
        raise ValueError(_t("Top-up amount is too large.", "单次充值金额过大"))
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError(_t("Amount may have at most 2 decimal places.", "金额最多保留两位小数"))
    amount = amount.quantize(Decimal("0.01"))
    with LOCK:
        sample_usage()
        users = load_users()
        user = users.get(normalize_username(username))
        if not user:
            raise ValueError(_t("User not found.", "用户不存在"))
        balance = get_balance(user) + amount
        user["balance"] = f"{balance:.6f}"
        log = user.setdefault("balance_log", [])
        if not isinstance(log, list):
            log = []
            user["balance_log"] = log
        log.append({"ts": int(time.time()), "amount": f"{amount:.2f}", "type": "topup"})
        if len(log) > 200:
            user["balance_log"] = log[-200:]
        save_users(users)
        _best_effort_refresh()
        return {"amount": f"{amount:.2f}", "balance": user["balance"]}


def set_auto_disconnect(enabled: bool) -> None:
    with LOCK:
        sample_usage()
        state = load_usage_state()
        if bool(state.get("auto_disconnect", False)) != bool(enabled):
            state["auto_disconnect"] = bool(enabled)
            save_usage_state(state)
        _best_effort_refresh()


def user_billing(username: str) -> dict:
    state = load_usage_state()
    usage = state.get("usage", {}).get(username, {})
    total_bytes = sum(int(value or 0) for value in usage.values())
    total_charge = Decimal("0.00")
    rows = []
    periods = state["periods"]
    for index, period in enumerate(periods):
        used = int(usage.get(str(index), 0) or 0)
        if used <= 0:
            continue
        price = _dec(period.get("price", DEFAULT_PRICE))
        charge = (
            _dec(used) / _dec(UNIT_BYTES) * price
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        total_charge += charge
        rows.append(
            {
                "start": int(period.get("start", 0)),
                "end": int(periods[index + 1]["start"]) if index + 1 < len(periods) else None,
                "price": f"{price:.2f}",
                "bytes": used,
                "mb": format_mb(used),
                "charge": f"{charge:.2f}",
            }
        )
    return {
        "bytes": total_bytes,
        "mb": format_mb(total_bytes),
        "charge": f"{total_charge:.2f}",
        "rows": rows,
    }


def price_periods_overview() -> list[dict]:
    state = load_usage_state()
    periods = state["periods"]
    overview = []
    for index, period in enumerate(periods):
        price = _dec(period.get("price", DEFAULT_PRICE))
        total_bytes = 0
        total_charge = Decimal("0.00")
        for per_user in state.get("usage", {}).values():
            used = int(per_user.get(str(index), 0) or 0)
            if used <= 0:
                continue
            total_bytes += used
            total_charge += (
                _dec(used) / _dec(UNIT_BYTES) * price
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        overview.append(
            {
                "index": index,
                "start": int(period.get("start", 0)),
                "end": int(periods[index + 1]["start"]) if index + 1 < len(periods) else None,
                "price": f"{price:.2f}",
                "bytes": total_bytes,
                "mb": format_mb(total_bytes),
                "charge": f"{total_charge:.2f}",
                "current": index == len(periods) - 1,
            }
        )
    return list(reversed(overview))


def current_price() -> str:
    state = load_usage_state()
    return f"{_dec(state['periods'][-1].get('price', DEFAULT_PRICE)):.2f}"


def update_price(new_price_raw: str) -> tuple[bool, str]:
    text = (new_price_raw or "").strip()
    try:
        price = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(_t("Invalid price.", "价格格式不正确")) from exc
    if not price.is_finite() or price < 0:
        raise ValueError(_t("Price must be a non-negative number.", "价格必须是非负数字"))
    if price > Decimal("100000"):
        raise ValueError(_t("Price is too large.", "价格过大"))
    if price != price.quantize(Decimal("0.01")):
        raise ValueError(_t("Price may have at most 2 decimal places.", "价格最多保留两位小数"))
    canonical = f"{price:.2f}"
    with LOCK:
        sample_usage()
        state = load_usage_state()
        existing = f"{_dec(state['periods'][-1].get('price', DEFAULT_PRICE)):.2f}"
        if canonical == existing:
            return False, existing
        state["periods"].append({"start": int(time.time()), "price": canonical})
        save_usage_state(state)
        return True, canonical


def set_client_owner(client_name: str, owner: str) -> None:
    target_owner = normalize_username(owner)
    with LOCK:
        sample_usage()
        users = load_users()
        if target_owner and target_owner not in users:
            raise ValueError(_t("User not found.", "用户不存在"))
        clients = load_clients()
        target = next((item for item in clients if item.get("name") == client_name), None)
        if not target:
            raise ValueError(_t("Client not found.", "客户端不存在"))
        target["owner"] = target_owner
        save_clients(clients)
        _best_effort_refresh()


# ───────────────────────────── validation ─────────────────────────────


def validate_endpoint(value: str) -> None:
    if not value:
        raise ValueError(_t("Endpoint is required.", "Endpoint 不能为空"))
    try:
        ipaddress.ip_address(value)
        return
    except ValueError:
        pass
    if not HOST_RE.match(value):
        raise ValueError(_t("Endpoint must be a valid hostname or IP.", "Endpoint 不是合法的主机名或 IP"))


def validate_dns(value: str) -> None:
    if not value:
        return
    for part in value.split(","):
        part = part.strip()
        if not part:
            raise ValueError(_t("Invalid DNS format.", "DNS 格式不正确"))
        try:
            ipaddress.ip_address(part)
        except ValueError as exc:
            raise ValueError(_t(f"DNS {part} is not a valid IP.", f"DNS {part} 不是合法 IP")) from exc


def validate_allowed_ips(value: str) -> None:
    if not value:
        raise ValueError(_t("AllowedIPs is required.", "AllowedIPs 不能为空"))
    for part in value.split(","):
        part = part.strip()
        try:
            ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise ValueError(_t(f"AllowedIPs {part} is not a valid network.", f"AllowedIPs {part} 不是合法网段")) from exc


def validate_currency(value: str) -> None:
    if not value:
        raise ValueError(_t("Currency symbol is required.", "计费货币符号不能为空"))
    if len(value) > 8 or any(ch in value for ch in "\r\n\t"):
        raise ValueError(_t("Invalid currency symbol (1-8 characters).", "计费货币符号格式不正确（1-8 个字符）"))


# ───────────────────────────── flask app ─────────────────────────────

ensure_initialized()
app = Flask(__name__)
app.secret_key = SECRET_FILE.read_text(encoding="utf-8").strip()
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=64 * 1024,
)


def human_bytes(value: int) -> str:
    number = float(value or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if number < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(number)} B"
            return f"{number:.1f} {unit}"
        number /= 1024
    return f"{int(value)} B"


app.jinja_env.filters["bytes"] = human_bytes


def _pick_lang(accept_language: str, override: str = "") -> str:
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


def get_lang() -> str:
    if not has_request_context():
        return "en"
    explicit = (request.args.get("lang") or "").strip().lower()
    if explicit.startswith("zh"):
        session["lang"] = "zh"
        return "zh"
    if explicit.startswith("en"):
        session["lang"] = "en"
        return "en"
    saved = session.get("lang")
    if saved in ("en", "zh"):
        return saved
    return _pick_lang(request.headers.get("Accept-Language", ""))


def _t(en: str, zh: str) -> str:
    return zh if get_lang() == "zh" else en


@app.context_processor
def inject_i18n():
    lang = get_lang()

    def t(en: str, zh: str) -> str:
        return zh if lang == "zh" else en

    return {"lang": lang, "t": t}


def csrf_token() -> str:
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        session["_csrf"] = token
    return token


app.jinja_env.globals["csrf_token"] = csrf_token


def _csrf_ok() -> bool:
    sent = request.form.get("csrf_token", "")
    held = session.get("_csrf", "")
    return bool(held) and hmac.compare_digest(sent, held)


@app.before_request
def _guard_csrf():
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _csrf_ok():
        abort(400)


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("auth"):
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapper


def user_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        username = session.get("user")
        if not username:
            return redirect(url_for("user_page"))
        user = load_users().get(username)
        if not user or not user.get("activated"):
            session.pop("user", None)
            return redirect(url_for("user_page"))
        return view(*args, **kwargs)

    return wrapper


def any_login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not (session.get("auth") or session.get("user")):
            return redirect(url_for("user_page"))
        return view(*args, **kwargs)

    return wrapper


def _client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


@app.after_request
def _headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'",
    )
    if request.path != "/healthz":
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.route("/healthz")
def healthz():
    return Response("ok\n", mimetype="text/plain")


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(STATIC_DIR, "favicon.ico", mimetype="image/x-icon")


@app.route("/favicon.svg")
def favicon_svg():
    return send_from_directory(STATIC_DIR, "favicon.svg", mimetype="image/svg+xml")


@app.route("/favicon-32.png")
def favicon_32():
    return send_from_directory(STATIC_DIR, "favicon-32.png", mimetype="image/png")


@app.route("/apple-touch-icon.png")
def apple_touch_icon():
    return send_from_directory(STATIC_DIR, "apple-touch-icon.png", mimetype="image/png")


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("auth"):
        return redirect(url_for("index"))
    next_url = request.form.get("next") or request.args.get("next") or ""
    if request.method == "POST":
        ip = _client_ip()
        now = time.time()
        with AUTH_LOCK:
            failures, locked_until = LOGIN_FAILURES.get(ip, (0, 0.0))
            if locked_until > now:
                flash(_t("Too many attempts. Please try again later.", "尝试次数过多，请稍后再试。"), "error")
                return render_template("login.html", next_url=next_url), 429
        password = request.form.get("password", "")
        if verify_password(password):
            with AUTH_LOCK:
                LOGIN_FAILURES.pop(ip, None)
            saved_lang = session.get("lang")
            session.clear()
            session.permanent = True
            if saved_lang in ("en", "zh"):
                session["lang"] = saved_lang
            session["auth"] = True
            session["_csrf"] = secrets.token_urlsafe(24)
            if next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(url_for("index"))
        with AUTH_LOCK:
            failures += 1
            if failures >= 5:
                LOGIN_FAILURES[ip] = (0, now + 300)
            else:
                LOGIN_FAILURES[ip] = (failures, 0.0)
        flash(_t("Incorrect password.", "密码不正确。"), "error")
    return render_template("login.html", next_url=next_url)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    sample_usage()
    cfg = load_config()
    clients = load_clients()
    runtime = wg_runtime()
    users = load_users()
    state = load_usage_state()
    now = int(time.time())
    rows = []
    online = 0
    for client in sorted(clients, key=lambda item: item.get("created", 0)):
        peer = runtime["peers"].get(client.get("public_key", ""), {})
        handshake = int(peer.get("handshake", 0))
        is_online = handshake > 0 and now - handshake < 180
        if is_online:
            online += 1
        rows.append(
            {
                **client,
                "owner": client.get("owner", ""),
                "disabled": bool(client.get("disabled", False)),
                "endpoint": peer.get("endpoint", ""),
                "handshake": handshake,
                "online": is_online,
                "rx": int(peer.get("rx", 0)),
                "tx": int(peer.get("tx", 0)),
            }
        )
    user_rows = []
    for name in sorted(users.keys()):
        user = users[name]
        devices = [client for client in clients if client.get("owner") == name]
        log = user.get("balance_log", [])
        user_rows.append(
            {
                **user,
                "devices": devices,
                "billing": user_billing(name),
                "balance_display": format_balance(get_balance(user)),
                "balance_log": log if isinstance(log, list) else [],
                "suspended": user_is_suspended(name, users, state),
                "disabled": bool(user.get("disabled", False)),
            }
        )
    return render_template(
        "index.html",
        cfg=cfg,
        rows=rows,
        runtime=runtime,
        online=online,
        user_rows=user_rows,
        user_names=sorted(users.keys()),
        current_price=current_price(),
        price_history=price_periods_overview(),
        auto_disconnect=bool(state.get("auto_disconnect", False)),
    )


@app.route("/clients", methods=["POST"])
@login_required
def add_client_route():
    name = (request.form.get("name") or "").strip()
    try:
        client = add_client(name)
        flash(
            _t(
                f"Client {client['name']} created ({client['address']}).",
                f"客户端 {client['name']} 已创建（{client['address']}）。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001 - surface the message to the admin
        flash(_t(f"Creation failed: {exc}", f"创建失败：{exc}"), "error")
    return redirect(url_for("index"))


@app.route("/clients/<name>/delete", methods=["POST"])
@login_required
def delete_client_route(name: str):
    try:
        delete_client(name)
        flash(_t(f"Client {name} deleted.", f"客户端 {name} 已删除。"), "ok")
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Delete failed: {exc}", f"删除失败：{exc}"), "error")
    return redirect(url_for("index"))


@app.route("/clients/<name>/owner", methods=["POST"])
@login_required
def set_client_owner_route(name: str):
    owner = request.form.get("owner") or ""
    try:
        set_client_owner(name, owner)
        if normalize_username(owner):
            flash(
                _t(
                    f"Client {name} assigned to user {normalize_username(owner)}.",
                    f"客户端 {name} 已关联到用户 {normalize_username(owner)}。",
                ),
                "ok",
            )
        else:
            flash(_t(f"Client {name} unassigned.", f"客户端 {name} 已取消关联。"), "ok")
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Assignment failed: {exc}", f"关联失败：{exc}"), "error")
    return redirect(url_for("index"))


@app.route("/clients/<name>/disabled", methods=["POST"])
@login_required
def set_client_disabled_route(name: str):
    disabled = request.form.get("disabled") == "1"
    try:
        set_client_disabled(name, disabled)
        flash(
            _t(
                f"Device {name} {'disabled' if disabled else 'enabled'} (VPN access will show the disabled notice page).",
                f"设备 {name} 已{'停用' if disabled else '启用'}（VPN 访问将显示停用提示页）。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Operation failed: {exc}", f"操作失败：{exc}"), "error")
    return redirect(url_for("index"))


@app.route("/clients/<name>/config")
@login_required
def client_config(name: str):
    client = find_client(name)
    if not client:
        abort(404)
    text = client_config_text(client)
    return Response(
        text,
        mimetype="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.conf"',
            "Cache-Control": "no-store",
        },
    )


def qr_png(client: dict) -> bytes:
    text = client_config_text(client)
    try:
        result = subprocess.run(
            ["qrencode", "-t", "PNG", "-o", "-", "-s", "6", "-m", "2", "-l", "M"],
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        abort(500)
    if result.returncode != 0 or not result.stdout:
        abort(500)
    return result.stdout


@app.route("/clients/<name>/qr.png")
@login_required
def client_qr(name: str):
    client = find_client(name)
    if not client:
        abort(404)
    return send_file(
        io.BytesIO(qr_png(client)),
        mimetype="image/png",
        download_name=f"{name}-vpn.png",
        max_age=0,
    )


@app.route("/downloads/<slug>")
@any_login_required
def download(slug: str):
    item = DOWNLOAD_BY_SLUG.get(slug)
    if not item:
        abort(404)
    path = DOWNLOADS_DIR / item["file"]
    if not path.is_file():
        abort(404)
    return send_from_directory(
        DOWNLOADS_DIR, item["file"], as_attachment=True, download_name=item["file"]
    )


@app.route("/users", methods=["POST"])
@login_required
def create_user_route():
    username = request.form.get("username") or ""
    billable = request.form.get("billable") in ("1", "on", "true", "yes")
    try:
        user = create_user(username, billable)
        flash(
            _t(
                f"User {user['username']} created; activation code {user['activation_code']} (give it to the user for first activation).",
                f"用户 {user['username']} 已创建；激活码 {user['activation_code']}（交给用户完成首次激活）。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Creation failed: {exc}", f"创建失败：{exc}"), "error")
    return redirect(url_for("index") + "#users")


@app.route("/users/<name>/billing", methods=["POST"])
@login_required
def user_billing_route(name: str):
    billable = request.form.get("billable") == "1"
    try:
        set_user_billing(name, billable)
        flash(
            _t(
                f"Billing {'enabled' if billable else 'disabled'} for user {name}.",
                f"用户 {name} 已{'开启' if billable else '关闭'}计费。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Operation failed: {exc}", f"操作失败：{exc}"), "error")
    return redirect(url_for("index") + "#users")


@app.route("/users/<name>/topup", methods=["POST"])
@login_required
def user_topup_route(name: str):
    try:
        result = top_up_user(name, request.form.get("amount") or "")
        currency = load_config().get("currency", "¥")
        flash(
            _t(
                f"Added {currency}{result['amount']} to user {name}; current balance {currency}{format_balance(result['balance'])}.",
                f"已为用户 {name} 增加 {currency}{result['amount']}，当前余额 {currency}{format_balance(result['balance'])}。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Top-up failed: {exc}", f"加余额失败：{exc}"), "error")
    return redirect(url_for("index") + "#users")


@app.route("/users/<name>/disabled", methods=["POST"])
@login_required
def user_disabled_route(name: str):
    disabled = request.form.get("disabled") == "1"
    try:
        set_user_disabled(name, disabled)
        flash(
            _t(
                f"User {name} {'disabled' if disabled else 'enabled'} (their devices will show the disabled notice page).",
                f"用户 {name} 已{'停用' if disabled else '启用'}（名下设备将显示停用提示页）。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Operation failed: {exc}", f"操作失败：{exc}"), "error")
    return redirect(url_for("index") + "#users")


@app.route("/users/<name>/reset", methods=["POST"])
@login_required
def user_reset_route(name: str):
    try:
        user = reset_user_activation(name)
        flash(
            _t(
                f"User {name} reset; reactivation required. New activation code: {user['activation_code']}.",
                f"用户 {name} 已重置，需要重新激活；新激活码 {user['activation_code']}。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Reset failed: {exc}", f"重置失败：{exc}"), "error")
    return redirect(url_for("index") + "#users")


@app.route("/users/<name>/delete", methods=["POST"])
@login_required
def user_delete_route(name: str):
    try:
        delete_user(name)
        flash(
            _t(f"User {name} deleted; their devices were unassigned.", f"用户 {name} 已删除，名下设备已取消关联。"),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Delete failed: {exc}", f"删除失败：{exc}"), "error")
    return redirect(url_for("index") + "#users")


@app.route("/billing/price", methods=["POST"])
@login_required
def update_price_route():
    try:
        changed, value = update_price(request.form.get("price") or "")
        currency = load_config().get("currency", "¥")
        if changed:
            flash(
                _t(
                    f"Price updated to {currency}{value} / 100 MB; earlier traffic is still billed at the old price.",
                    f"价格已更新为 {currency}{value} / 100 MB；之前的流量仍按旧价计费。",
                ),
                "ok",
            )
        else:
            flash(
                _t(
                    f"Price unchanged (current {currency}{value} / 100 MB).",
                    f"价格未变化（当前 {currency}{value} / 100 MB）。",
                ),
                "ok",
            )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Price update failed: {exc}", f"改价失败：{exc}"), "error")
    return redirect(url_for("index") + "#billing")


@app.route("/billing/auto-disconnect", methods=["POST"])
@login_required
def auto_disconnect_route():
    enabled = request.form.get("enabled") == "1"
    try:
        set_auto_disconnect(enabled)
        flash(
            _t(
                f"Auto-restriction for insufficient balance {'enabled' if enabled else 'disabled'}.",
                f"余额不足自动断开已{'开启' if enabled else '关闭'}。",
            ),
            "ok",
        )
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Setting failed: {exc}", f"设置失败：{exc}"), "error")
    return redirect(url_for("index") + "#billing")


# ───────────────────────────── user portal ─────────────────────────────


def _downloads_context() -> dict:
    downloads = {}
    for item in DOWNLOADS:
        path = DOWNLOADS_DIR / item["file"]
        if path.is_file():
            downloads[item["slug"]] = {**item, "size": path.stat().st_size}
    return downloads


@app.route("/user")
def user_page():
    username = session.get("user")
    if username:
        user = load_users().get(username)
        if user and user.get("activated"):
            sample_usage()
            cfg = load_config()
            clients = [
                client
                for client in load_clients()
                if client.get("owner") == username
            ]
            runtime = wg_runtime()
            now = int(time.time())
            devices = []
            for client in sorted(clients, key=lambda item: item.get("created", 0)):
                peer = runtime["peers"].get(client.get("public_key", ""), {})
                handshake = int(peer.get("handshake", 0))
                devices.append(
                    {
                        **client,
                        "disabled": bool(client.get("disabled", False)),
                        "handshake": handshake,
                        "online": handshake > 0 and now - handshake < 180,
                        "rx": int(peer.get("rx", 0)),
                        "tx": int(peer.get("tx", 0)),
                        "qr_data": "data:image/png;base64,"
                        + base64.b64encode(qr_png(client)).decode("ascii"),
                    }
                )
            return render_template(
                "user.html",
                user=user,
                cfg=cfg,
                devices=devices,
                downloads=_downloads_context(),
                balance_display=format_balance(get_balance(user)),
                suspended=user_is_suspended(username),
                account_disabled=bool(user.get("disabled", False)),
            )
        session.pop("user", None)
    return render_template("user_login.html")


@app.route("/user/login", methods=["POST"])
def user_login():
    username = normalize_username(request.form.get("username"))
    password = request.form.get("password") or ""
    ip = _client_ip()
    now = time.time()
    with AUTH_LOCK:
        failures, locked_until = USER_LOGIN_FAILURES.get(ip, (0, 0.0))
        if locked_until > now:
            flash(_t("Too many attempts. Please try again later.", "尝试次数过多，请稍后再试。"), "error")
            return render_template("user_login.html"), 429
    if verify_user_password(username, password):
        with AUTH_LOCK:
            USER_LOGIN_FAILURES.pop(ip, None)
        session["user"] = username
        session.permanent = True
        return redirect(url_for("user_page"))
    with AUTH_LOCK:
        failures += 1
        USER_LOGIN_FAILURES[ip] = (0, now + 300) if failures >= 5 else (failures, 0.0)
    flash(
        _t(
            "Incorrect username or password; unactivated accounts must activate first.",
            "用户名或密码不正确；未激活的账号请先完成首次激活。",
        ),
        "error",
    )
    return render_template("user_login.html")


@app.route("/user/activate", methods=["POST"])
def user_activate():
    username = normalize_username(request.form.get("username"))
    code = request.form.get("code") or ""
    real_name = request.form.get("real_name") or ""
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password") or ""
    if password != confirm:
        flash(_t("Passwords do not match.", "两次输入的密码不一致。"), "error")
        return render_template("user_login.html")
    try:
        activate_user(username, code, password, real_name)
    except ValueError as exc:
        flash(str(exc), "error")
        return render_template("user_login.html")
    session["user"] = username
    session.permanent = True
    flash(_t("Account activated. Welcome.", "账号已激活，欢迎使用。"), "ok")
    return redirect(url_for("user_page"))


@app.route("/user/logout", methods=["POST"])
def user_logout():
    session.pop("user", None)
    return redirect(url_for("user_page"))


@app.route("/user/password", methods=["POST"])
@user_required
def user_change_password():
    username = session.get("user")
    old = request.form.get("old_password") or ""
    new = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""
    if not verify_user_password(username, old):
        flash(_t("Current password is incorrect.", "当前密码不正确。"), "error")
    elif len(new) < 8:
        flash(_t("New password must be at least 8 characters.", "新密码至少 8 位。"), "error")
    elif new != confirm:
        flash(_t("The new passwords do not match.", "两次输入的新密码不一致。"), "error")
    else:
        set_user_password(username, new)
        flash(_t("Password updated.", "密码已更新。"), "ok")
    return redirect(url_for("user_page") + "#account")


def _owned_device(name: str) -> dict:
    username = session.get("user")
    client = find_client(name)
    if not client or client.get("owner") != username:
        abort(404)
    return client


@app.route("/user/devices/<name>/config")
@user_required
def user_device_config(name: str):
    client = _owned_device(name)
    text = client_config_text(client)
    return Response(
        text,
        mimetype="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.conf"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/settings", methods=["POST"])
@login_required
def update_settings():
    endpoint = (request.form.get("endpoint") or "").strip().lower()
    dns = (request.form.get("dns") or "").strip()
    allowed_ips = (request.form.get("allowed_ips") or "").strip()
    currency_field = request.form.get("currency")
    currency = (
        currency_field
        if currency_field is not None
        else load_config().get("currency", "¥")
    ).strip()
    try:
        validate_endpoint(endpoint)
        validate_dns(dns)
        validate_allowed_ips(allowed_ips)
        validate_currency(currency)
    except ValueError as exc:
        flash(_t(f"Settings not saved: {exc}", f"设置未保存：{exc}"), "error")
        return redirect(url_for("index") + "#settings")
    with LOCK:
        cfg = load_config()
        cfg["endpoint"] = endpoint
        cfg["dns"] = dns
        cfg["allowed_ips"] = allowed_ips
        cfg["currency"] = currency
        save_config(cfg)
        sync_client_files(load_clients())
    flash(
        _t(
            "Settings saved. Endpoint/DNS/AllowedIPs changes require re-exporting and re-importing client configs; the currency symbol applies immediately.",
            "设置已保存。Endpoint/DNS/AllowedIPs 变更需重新导出并导入设备配置；计费货币符号立即生效。",
        ),
        "ok",
    )
    return redirect(url_for("index") + "#settings")


@app.route("/password", methods=["POST"])
@login_required
def change_password():
    old_password = request.form.get("old_password") or ""
    new_password = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""
    if not verify_password(old_password):
        flash(_t("Current password is incorrect.", "原密码不正确。"), "error")
    elif len(new_password) < 8:
        flash(_t("New password must be at least 8 characters.", "新密码至少 8 位。"), "error")
    elif new_password != confirm:
        flash(_t("The new passwords do not match.", "两次输入的新密码不一致。"), "error")
    else:
        set_password(new_password)
        flash(_t("Admin password updated.", "管理员密码已更新。"), "ok")
    return redirect(url_for("index") + "#security")


@app.route("/service/restart", methods=["POST"])
@login_required
def restart_service():
    try:
        _run(["systemctl", "restart", "wg-quick@wg0"], timeout=25)
        flash(_t("WireGuard service restarted.", "WireGuard 服务已重启。"), "ok")
    except Exception as exc:  # noqa: BLE001
        flash(_t(f"Restart failed: {exc}", f"重启失败：{exc}"), "error")
    return redirect(url_for("index"))


if os.environ.get("VPN_ADMIN_SAMPLER") == "1":
    threading.Thread(
        target=_usage_loop, name="vpn-usage-sampler", daemon=True
    ).start()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8097, debug=False)
