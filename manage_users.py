# -*- coding: utf-8 -*-
"""Workbench 账号管理命令行（服务器上不方便开页面时用）。

用法（先 cd 到项目目录）：
  .venv/bin/python manage_users.py list
  .venv/bin/python manage_users.py add <用户名> <密码> [--role admin|user] [--name 显示名]
  .venv/bin/python manage_users.py reset <用户名> <新密码>
  .venv/bin/python manage_users.py disable <用户名>
  .venv/bin/python manage_users.py enable <用户名>
  .venv/bin/python manage_users.py delete <用户名>
账号库路径默认 <项目>/data/auth.db，可用环境变量 WB_AUTH_DB 覆盖。
"""
import os
import sys

import wb_auth

BASE = os.path.dirname(os.path.abspath(__file__))


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0
    db_path = os.environ.get("WB_AUTH_DB", "").strip() or os.path.join(BASE, "data", "auth.db")
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    wb_auth.init_db(db_path)

    cmd = argv[1]
    if cmd == "list":
        for u in wb_auth.list_users():
            print(f"{u['id']:>3}  {u['username']:<20} {u['displayName']:<16} {u['role']:<6} {u['status']}")
        return 0

    def find_uid(username):
        for u in wb_auth.list_users():
            if u["username"] == username:
                return u["id"]
        return None

    if cmd == "add":
        if len(argv) < 4:
            print("用法: manage_users.py add <用户名> <密码> [--role admin|user] [--name 显示名]")
            return 2
        username, password = argv[2], argv[3]
        role, name = "user", ""
        rest = argv[4:]
        for i, a in enumerate(rest):
            if a == "--role" and i + 1 < len(rest): role = rest[i + 1]
            if a == "--name" and i + 1 < len(rest): name = rest[i + 1]
        res = wb_auth.create_user(username, password, name, role, actor="cli")
    elif cmd == "reset":
        if len(argv) < 4:
            print("用法: manage_users.py reset <用户名> <新密码>")
            return 2
        uid = find_uid(argv[2])
        if uid is None:
            print(f"用户不存在: {argv[2]}")
            return 1
        res = wb_auth.reset_user_password(uid, argv[3], actor="cli")
    elif cmd in ("disable", "enable"):
        if len(argv) < 3:
            print(f"用法: manage_users.py {cmd} <用户名>")
            return 2
        uid = find_uid(argv[2])
        if uid is None:
            print(f"用户不存在: {argv[2]}")
            return 1
        res = wb_auth.set_user_status(uid, "disabled" if cmd == "disable" else "active", actor="cli")
    elif cmd == "delete":
        if len(argv) < 3:
            print("用法: manage_users.py delete <用户名>")
            return 2
        uid = find_uid(argv[2])
        if uid is None:
            print(f"用户不存在: {argv[2]}")
            return 1
        res = wb_auth.delete_user(uid, actor="cli")
    else:
        print(f"未知命令: {cmd}")
        return 2

    if res.get("ok"):
        print("OK")
        return 0
    print("失败:", res.get("error"))
    return 1


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        try: _s.reconfigure(errors="replace")
        except Exception: pass
    sys.exit(main(sys.argv))