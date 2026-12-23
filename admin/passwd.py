#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""改后台密码：python3 passwd.py 新密码"""
import hashlib, io, json, sys

CFG = '/opt/boke-admin/config.json'
if len(sys.argv) < 2 or len(sys.argv[1]) < 8:
    raise SystemExit('用法: python3 passwd.py <新密码，至少 8 位>')

cfg = json.load(io.open(CFG, encoding='utf-8'))
cfg['password_hash'] = hashlib.pbkdf2_hmac(
    'sha256', sys.argv[1].encode('utf-8'), cfg['salt'].encode('utf-8'), 120000).hex()
with io.open(CFG, 'w', encoding='utf-8') as f:
    json.dump(cfg, f, indent=2)
print('密码已更新，执行 systemctl restart boke-admin 生效')
