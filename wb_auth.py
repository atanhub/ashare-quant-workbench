# -*- coding: utf-8 -*-
"""Workbench 账号/会话/审计（仅依赖标准库）。

只依赖 Python 标准库；由 app.py 注入 SQLite 路径。
- 密码：PBKDF2-HMAC-SHA256，每用户独立盐。
- 会话：浏览器只持随机 token，库存 SHA-256 哈希。
- 内部任务：X-Internal-Token，仅允许回环地址使用。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

import wb_captcha

DB_PATH: Path | None = None
SESSION_TTL = 7 * 24 * 3600
REMEMBER_TTL = 30 * 24 * 3600
FAIL_LIMIT = 5
LOCK_SECONDS = 15 * 60
IP_FAIL_LIMIT = 5
PBKDF2_ITERATIONS = 600_000
INTERNAL_TOKEN = os.environ.get("INTERNAL_API_TOKEN", "").strip()
CAPTCHA_TTL = 5 * 60
CAPTCHA_AFTER_FAILURES = 2
CAPTCHA_IP_WINDOW = 10 * 60
_CAPTCHA_PEPPER = (os.environ.get("CAPTCHA_PEPPER", "").strip() or INTERNAL_TOKEN
                   or secrets.token_hex(32)).encode("utf-8")


def init_db(db_path: Path) -> None:
    global DB_PATH
    DB_PATH = Path(db_path)
    con = connect()
    try:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            display_name TEXT,
            role TEXT NOT NULL DEFAULT 'admin',
            status TEXT NOT NULL DEFAULT 'active',
            token_version INTEGER NOT NULL DEFAULT 1,
            fail_count INTEGER NOT NULL DEFAULT 0,
            locked_until INTEGER,
            last_login_at INTEGER,
            last_login_ip TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_sessions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            csrf_token TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            last_seen_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            ip TEXT,
            user_agent TEXT,
            revoked INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_user_sessions_user ON user_sessions(user_id);
        CREATE INDEX IF NOT EXISTS idx_user_sessions_expires ON user_sessions(expires_at);
        CREATE TABLE IF NOT EXISTS auth_audit_logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            action TEXT NOT NULL,
            ip TEXT,
            user_agent TEXT,
            detail TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_auth_audit_created ON auth_audit_logs(created_at);
        CREATE TABLE IF NOT EXISTS auth_captchas(
            id TEXT PRIMARY KEY,
            answer_hash TEXT NOT NULL,
            ip TEXT,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_auth_captchas_expires ON auth_captchas(expires_at);
        """)
        con.commit()
    finally:
        con.close()


def connect() -> sqlite3.Connection:
    if DB_PATH is None:
        raise RuntimeError("wb_auth.DB_PATH 未初始化")
    con = sqlite3.connect(str(DB_PATH), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    return con


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, hash_hex = str(stored).split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except Exception:
        return False


def ensure_admin(username: str, password: str) -> bool:
    """仅在没有任何用户时创建首个管理员；已有用户绝不覆盖密码。"""
    username = (username or "admin").strip()[:64]
    if not username or not password:
        return False
    now = int(time.time())
    con = connect()
    try:
        n = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if n:
            return False
        con.execute("""
            INSERT INTO users(username,password_hash,display_name,role,status,
                              created_at,updated_at)
            VALUES(?,?,?,'admin','active',?,?)
        """, (username, hash_password(password), username, now, now))
        con.commit()
        audit(None, username, "admin_bootstrap", "", "", "initial admin created")
        return True
    finally:
        con.close()


def set_password(username: str, password: str) -> bool:
    now = int(time.time())
    con = connect()
    try:
        cur = con.execute(
            "UPDATE users SET password_hash=?, fail_count=0, locked_until=NULL, updated_at=? "
            "WHERE username=?",
            (hash_password(password), now, username),
        )
        con.commit()
        if cur.rowcount:
            audit(None, username, "password_reset", "", "", "cli/operator reset")
        return cur.rowcount == 1
    finally:
        con.close()


def audit(user_id, username: str, action: str, ip: str = "", ua: str = "", detail: str = "") -> None:
    try:
        con = connect()
        try:
            con.execute("""
                INSERT INTO auth_audit_logs(user_id,username,action,ip,user_agent,detail,created_at)
                VALUES(?,?,?,?,?,?,?)
            """, (user_id, str(username or "")[:64], action, ip[:64], ua[:300], detail[:300], int(time.time())))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _captcha_hash(code: str) -> str:
    return hmac.new(_CAPTCHA_PEPPER, str(code or "").strip().lower().encode("utf-8"),
                    hashlib.sha256).hexdigest()


def create_captcha_record(code: str, ip: str = "") -> str:
    """落库一条一次性验证码；答案使用带服务端 pepper 的 HMAC。"""
    captcha_id = secrets.token_urlsafe(18)
    now = int(time.time())
    con = connect()
    try:
        con.execute("DELETE FROM auth_captchas WHERE expires_at<?", (now,))
        con.execute("""
            INSERT INTO auth_captchas(id,answer_hash,ip,created_at,expires_at)
            VALUES(?,?,?,?,?)
        """, (captcha_id, _captcha_hash(code), ip[:64], now, now + CAPTCHA_TTL))
        con.commit()
    finally:
        con.close()
    return captcha_id


def issue_captcha(ip: str = "") -> dict:
    code = "".join(secrets.choice("0123456789") for _ in range(4))
    captcha_id = create_captcha_record(code, ip)
    return {
        "captchaId": captcha_id,
        "image": wb_captcha.render_data_uri(code),
        "ttl": CAPTCHA_TTL,
    }


def consume_captcha(captcha_id: str, code: str) -> bool:
    """无论答案对错，取出后立即删除，防止同一验证码反复猜。"""
    captcha_id = str(captcha_id or "").strip()
    if not captcha_id or not str(code or "").strip():
        return False
    now = int(time.time())
    con = connect()
    try:
        row = con.execute(
            "SELECT answer_hash,expires_at FROM auth_captchas WHERE id=?",
            (captcha_id,),
        ).fetchone()
        con.execute("DELETE FROM auth_captchas WHERE id=?", (captcha_id,))
        con.commit()
        if not row or row["expires_at"] < now:
            return False
        return hmac.compare_digest(row["answer_hash"], _captcha_hash(code))
    finally:
        con.close()


def _ip_failure_since(con: sqlite3.Connection, ip: str, now: int, window_seconds: int) -> int:
    since = now - window_seconds
    row = con.execute("""
        SELECT MAX(created_at) FROM auth_audit_logs
        WHERE ip=? AND action='login_success' AND created_at>?
    """, (ip[:64], since)).fetchone()
    if row and row[0]:
        since = max(since, int(row[0]))
    return since


def recent_ip_failures(ip: str, window_seconds: int = CAPTCHA_IP_WINDOW) -> int:
    ip = str(ip or "").strip()
    if not ip:
        return 0
    now = int(time.time())
    con = connect()
    try:
        since = _ip_failure_since(con, ip, now, window_seconds)
        return con.execute("""
            SELECT COUNT(*) FROM auth_audit_logs
            WHERE ip=? AND action='login_failed' AND created_at>=?
        """, (ip[:64], since)).fetchone()[0]
    finally:
        con.close()


def ip_lock_remaining(ip: str, window_seconds: int = LOCK_SECONDS,
                      limit: int = IP_FAIL_LIMIT) -> int:
    """同一 IP 在窗口内连续失败达到阈值后的剩余锁定秒数。

    最近一次登录成功会清空成功时间之前的失败计数，避免用户本人输错后
    即使登录成功，也被历史失败长期拖累。
    """
    ip = str(ip or "").strip()
    if not ip or limit <= 0:
        return 0
    now = int(time.time())
    con = connect()
    try:
        since = _ip_failure_since(con, ip, now, window_seconds)
        row = con.execute("""
            SELECT COUNT(*), MAX(created_at) FROM auth_audit_logs
            WHERE ip=? AND action='login_failed' AND created_at>=?
        """, (ip[:64], since)).fetchone()
        count, latest = int(row[0] or 0), row[1]
        if count < limit or not latest:
            return 0
        return max(0, window_seconds - (now - int(latest)))
    finally:
        con.close()


def captcha_required(username: str, ip: str, mode: str = "fail") -> bool:
    mode = (mode or "fail").strip().lower()
    if mode == "always":
        return True
    if mode == "off":
        return False
    if recent_ip_failures(ip) >= CAPTCHA_AFTER_FAILURES:
        return True
    username = str(username or "").strip()[:64]
    if not username:
        return False
    con = connect()
    try:
        row = con.execute(
            "SELECT fail_count FROM users WHERE username=?", (username,)
        ).fetchone()
        return bool(row and int(row["fail_count"] or 0) >= CAPTCHA_AFTER_FAILURES)
    finally:
        con.close()


def public_user(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "displayName": row["display_name"] or row["username"],
        "role": row["role"],
        "status": row["status"],
    }


def login(username: str, password: str, ip: str = "", ua: str = "", remember: bool = True) -> dict:
    username = str(username or "").strip()[:64]
    now = int(time.time())
    ip_retry = ip_lock_remaining(ip)
    if ip_retry > 0:
        audit(None, username, "login_locked", ip, ua, "ip locked")
        return {"ok": False, "error": "当前网络登录失败次数过多，请稍后再试",
                "code": "locked", "scope": "ip", "retryAfter": ip_retry}
    con = connect()
    try:
        row = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            # 即使无此用户也做一次 KDF，降低用户名枚举的时间差。
            verify_password(password or "", hash_password("dummy-password"))
            audit(None, username, "login_failed", ip, ua, "unknown user")
            ip_retry = ip_lock_remaining(ip)
            if ip_retry > 0:
                audit(None, username, "login_locked", ip, ua, "ip locked")
                return {"ok": False, "error": "当前网络登录失败次数过多，已临时锁定 15 分钟",
                        "code": "locked", "scope": "ip", "retryAfter": ip_retry}
            return {"ok": False, "error": "用户名或密码错误", "code": "bad_credentials"}

        if row["status"] != "active":
            audit(row["id"], username, "login_blocked", ip, ua, f"status={row['status']}")
            return {"ok": False, "error": "账号已停用", "code": "disabled"}

        locked_until = row["locked_until"] or 0
        if locked_until > now:
            audit(row["id"], username, "login_locked", ip, ua)
            return {"ok": False, "error": "失败次数过多，请稍后再试", "code": "locked",
                    "retryAfter": locked_until - now}

        if not verify_password(password or "", row["password_hash"]):
            fails = int(row["fail_count"] or 0) + 1
            locked_until = now + LOCK_SECONDS if fails >= FAIL_LIMIT else None
            con.execute("""
                UPDATE users SET fail_count=?, locked_until=?, updated_at=? WHERE id=?
            """, (fails, locked_until, now, row["id"]))
            con.commit()
            audit(row["id"], username, "login_failed", ip, ua,
                  f"fails={fails}" + ("; locked" if locked_until else ""))
            ip_retry = ip_lock_remaining(ip)
            if locked_until or ip_retry:
                retry_after = max(LOCK_SECONDS if locked_until else 0, ip_retry)
                scope = "account" if locked_until else "ip"
                message = ("失败次数过多，账号已临时锁定 15 分钟" if locked_until
                           else "当前网络登录失败次数过多，已临时锁定 15 分钟")
                return {"ok": False, "error": message, "code": "locked",
                        "scope": scope, "retryAfter": retry_after}
            return {"ok": False, "error": "用户名或密码错误", "code": "bad_credentials"}

        ttl = REMEMBER_TTL if remember else SESSION_TTL
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        con.execute("""
            INSERT INTO user_sessions(user_id,token_hash,csrf_token,created_at,last_seen_at,
                                      expires_at,ip,user_agent)
            VALUES(?,?,?,?,?,?,?,?)
        """, (row["id"], token_hash, csrf, now, now, now + ttl, ip[:64], ua[:300]))
        con.execute("""
            UPDATE users SET fail_count=0, locked_until=NULL, last_login_at=?,
                             last_login_ip=?, updated_at=? WHERE id=?
        """, (now, ip[:64], now, row["id"]))
        con.commit()
        audit(row["id"], username, "login_success", ip, ua)
        user = public_user(row)
        return {"ok": True, "user": user, "token": token, "csrf": csrf, "ttl": ttl}
    finally:
        con.close()


def _hash_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode()).hexdigest()


def get_session(token: str, ip: str = "", ua: str = "") -> dict | None:
    if not token:
        return None
    now = int(time.time())
    con = connect()
    try:
        row = con.execute("""
            SELECT s.*, u.username, u.display_name, u.role, u.status
            FROM user_sessions s JOIN users u ON u.id=s.user_id
            WHERE s.token_hash=? AND s.revoked=0 AND s.expires_at>?
        """, (_hash_token(token), now)).fetchone()
        if not row or row["status"] != "active":
            return None
        con.execute("UPDATE user_sessions SET last_seen_at=? WHERE id=?", (now, row["id"]))
        con.commit()
        return {
            "id": row["user_id"],
            "username": row["username"],
            "displayName": row["display_name"] or row["username"],
            "role": row["role"],
            "session_id": row["id"],
            "csrf": row["csrf_token"],
        }
    finally:
        con.close()


def logout(token: str) -> None:
    if not token:
        return
    con = connect()
    try:
        row = con.execute("SELECT user_id FROM user_sessions WHERE token_hash=?",
                          (_hash_token(token),)).fetchone()
        con.execute("UPDATE user_sessions SET revoked=1 WHERE token_hash=?", (_hash_token(token),))
        con.commit()
        if row:
            audit(row["user_id"], "", "logout")
    finally:
        con.close()


def change_password(user_id: int, old_password: str, new_password: str, ip: str = "", ua: str = "",
                    except_token: str = "") -> dict:
    if len(new_password or "") < 8:
        return {"ok": False, "error": "新密码至少 8 位"}
    con = connect()
    try:
        row = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "用户不存在"}
        if not verify_password(old_password or "", row["password_hash"]):
            audit(user_id, row["username"], "password_change_failed", ip, ua)
            return {"ok": False, "error": "原密码错误"}
        now = int(time.time())
        con.execute("UPDATE users SET password_hash=?, updated_at=? WHERE id=?",
                    (hash_password(new_password), now, user_id))
        # 改密后吊销其他会话；当前会话由调用方保留或重新登录。
        con.execute("UPDATE user_sessions SET revoked=1 WHERE user_id=? AND token_hash<>?",
                    (user_id, _hash_token(except_token)))
        con.commit()
        audit(user_id, row["username"], "password_changed", ip, ua)
        return {"ok": True}
    finally:
        con.close()


def revoke_all_sessions(user_id: int, except_token: str = "") -> None:
    con = connect()
    try:
        if except_token:
            con.execute(
                "UPDATE user_sessions SET revoked=1 WHERE user_id=? AND token_hash<>?",
                (user_id, _hash_token(except_token)),
            )
        else:
            con.execute("UPDATE user_sessions SET revoked=1 WHERE user_id=?", (user_id,))
        con.commit()
    finally:
        con.close()


def is_loopback(client_ip: str) -> bool:
    return client_ip in ("127.0.0.1", "::1", "localhost")


def internal_authorized(token: str, client_ip: str) -> bool:
    return bool(INTERNAL_TOKEN and token and is_loopback(client_ip)
                and hmac.compare_digest(token, INTERNAL_TOKEN))


def parse_cookies(header: str) -> dict:
    out = {}
    for part in str(header or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def cookie_header(name: str, value: str, ttl: int, secure: bool = True,
                  http_only: bool = True) -> str:
    bits = [
        f"{name}={value}",
        "Path=/",
        f"Max-Age={ttl}",
        "SameSite=Lax",
    ]
    if http_only:
        bits.append("HttpOnly")
    if secure:
        bits.append("Secure")
    return "; ".join(bits)


def clear_cookie_header(name: str, secure: bool = True, http_only: bool = True) -> str:
    bits = [f"{name}=", "Path=/", "Max-Age=0", "SameSite=Lax"]
    if http_only:
        bits.append("HttpOnly")
    if secure:
        bits.append("Secure")
    return "; ".join(bits)

def has_users() -> bool:
    """库里是否已有账号（存在账号即启用登录鉴权）。"""
    if DB_PATH is None:
        return False
    con = connect()
    try:
        return con.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0
    finally:
        con.close()

# ---------------- 多用户管理（管理员使用；本地 CLI 与 Web 管理面板共用） ----------------
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
_ROLES = ("admin", "user")
_STATUSES = ("active", "disabled")


def list_users() -> list[dict]:
    con = connect()
    try:
        rows = con.execute("""
            SELECT id,username,display_name,role,status,fail_count,locked_until,
                   last_login_at,last_login_ip,created_at
            FROM users ORDER BY id
        """).fetchall()
        return [{
            "id": r["id"], "username": r["username"],
            "displayName": r["display_name"] or r["username"],
            "role": r["role"], "status": r["status"],
            "failCount": int(r["fail_count"] or 0),
            "lockedUntil": r["locked_until"],
            "lastLoginAt": r["last_login_at"],
            "lastLoginIp": r["last_login_ip"] or "",
            "createdAt": r["created_at"],
        } for r in rows]
    finally:
        con.close()


def _user_row(con: sqlite3.Connection, user_id: int):
    return con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()


def _active_admin_count(con: sqlite3.Connection, exclude_id: int = 0) -> int:
    return con.execute(
        "SELECT COUNT(*) FROM users WHERE role='admin' AND status='active' AND id<>?",
        (exclude_id,),
    ).fetchone()[0]


def create_user(username: str, password: str, display_name: str = "",
                role: str = "user", actor: str = "") -> dict:
    username = str(username or "").strip()[:64]
    if not _USERNAME_RE.match(username):
        return {"ok": False, "error": "用户名需为 2-32 位字母、数字、下划线、点或短横线"}
    if len(password or "") < 8:
        return {"ok": False, "error": "密码至少 8 位"}
    role = role if role in _ROLES else "user"
    display_name = str(display_name or "").strip()[:64] or username
    now = int(time.time())
    con = connect()
    try:
        if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            return {"ok": False, "error": "用户名已存在"}
        cur = con.execute("""
            INSERT INTO users(username,password_hash,display_name,role,status,created_at,updated_at)
            VALUES(?,?,?,?, 'active', ?, ?)
        """, (username, hash_password(password), display_name, role, now, now))
        con.commit()
        audit(None, username, "user_created", detail=f"by={actor}; role={role}")
        return {"ok": True, "id": cur.lastrowid, "user": {"username": username, "displayName": display_name, "role": role}}
    finally:
        con.close()


def reset_user_password(user_id: int, new_password: str, actor: str = "") -> dict:
    if len(new_password or "") < 8:
        return {"ok": False, "error": "新密码至少 8 位"}
    now = int(time.time())
    con = connect()
    try:
        row = _user_row(con, user_id)
        if not row:
            return {"ok": False, "error": "用户不存在"}
        con.execute(
            "UPDATE users SET password_hash=?, fail_count=0, locked_until=NULL, updated_at=? WHERE id=?",
            (hash_password(new_password), now, user_id),
        )
        # 重置密码后吊销该用户全部会话，强制重新登录
        con.execute("UPDATE user_sessions SET revoked=1 WHERE user_id=?", (user_id,))
        con.commit()
        audit(user_id, row["username"], "password_reset", detail=f"by={actor}")
        return {"ok": True}
    finally:
        con.close()


def set_user_status(user_id: int, status: str, actor: str = "") -> dict:
    status = str(status or "").strip().lower()
    if status not in _STATUSES:
        return {"ok": False, "error": "状态只能是 active 或 disabled"}
    now = int(time.time())
    con = connect()
    try:
        row = _user_row(con, user_id)
        if not row:
            return {"ok": False, "error": "用户不存在"}
        if status == "disabled" and row["role"] == "admin" and _active_admin_count(con, user_id) == 0:
            return {"ok": False, "error": "不能停用最后一个可用的管理员账号"}
        con.execute("UPDATE users SET status=?, updated_at=? WHERE id=?", (status, now, user_id))
        if status == "disabled":
            con.execute("UPDATE user_sessions SET revoked=1 WHERE user_id=?", (user_id,))
        con.commit()
        audit(user_id, row["username"], "user_status_changed", detail=f"by={actor}; status={status}")
        return {"ok": True}
    finally:
        con.close()


def delete_user(user_id: int, actor: str = "") -> dict:
    con = connect()
    try:
        row = _user_row(con, user_id)
        if not row:
            return {"ok": False, "error": "用户不存在"}
        if row["role"] == "admin" and row["status"] == "active" and _active_admin_count(con, user_id) == 0:
            return {"ok": False, "error": "不能删除最后一个可用的管理员账号"}
        con.execute("DELETE FROM user_sessions WHERE user_id=?", (user_id,))
        con.execute("DELETE FROM users WHERE id=?", (user_id,))
        con.commit()
        audit(user_id, row["username"], "user_deleted", detail=f"by={actor}")
        return {"ok": True}
    finally:
        con.close()
