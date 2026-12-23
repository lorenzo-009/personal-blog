#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一次性迁移：现有 Markdown / JSON 文件 → MySQL"""
import io
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

POSTS = '/opt/boke-site/content/posts'
DATA = '/opt/boke-site/data'
PASS = io.open('/opt/boke-admin/db.pass', encoding='utf-8').read().strip()

import pymysql


def parse_front(text):
    data, body = {}, text
    if text.startswith('---'):
        end = text.find('\n---', 3)
        if end != -1:
            fm = text[3:end].strip('\n')
            body = text[end + 4:].lstrip('\n')
            for line in fm.split('\n'):
                if ':' not in line or line.strip().startswith('#'):
                    continue
                k, _, v = line.partition(':')
                k, v = k.strip(), v.strip()
                if not k:
                    continue
                if v.startswith('[') and v.endswith(']'):
                    inner = v[1:-1].strip()
                    data[k] = [p.strip().strip('"').strip("'") for p in inner.split(',') if p.strip()] if inner else []
                elif v.lower() in ('true', 'false'):
                    data[k] = v.lower() == 'true'
                else:
                    data[k] = v.strip('"').strip("'")
    return data, body


def norm_dt(s):
    s = (s or '').strip()
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?', s)
    if m:
        return '%s-%s-%s %s:%s:%s' % (m.group(1), m.group(2), m.group(3), m.group(4), m.group(5), m.group(6) or '00')
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
    if m:
        return '%s-%s-%s 09:00:00' % (m.group(1), m.group(2), m.group(3))
    return None


conn = pymysql.connect(host='127.0.0.1', user='boke', password=PASS, database='boke',
                       charset='utf8mb4', autocommit=True,
                       cursorclass=pymysql.cursors.DictCursor)
cur = conn.cursor()

# ---- 文章
n_post = 0
if os.path.isdir(POSTS):
    for name in sorted(os.listdir(POSTS)):
        if not name.endswith('.md') or name.startswith('_'):
            continue
        path = os.path.join(POSTS, name)
        fm, body = parse_front(io.open(path, encoding='utf-8').read())
        slug = name[:-3]
        dt = norm_dt(str(fm.get('date') or '')) or '2026-10-30 09:00:00'
        upd = norm_dt(str(fm.get('lastmod') or ''))
        cur.execute("""
            INSERT INTO posts (slug, title, body, summary, published, updated_at, draft, tags, categories, series)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE title=VALUES(title), body=VALUES(body), summary=VALUES(summary),
                published=VALUES(published), updated_at=VALUES(updated_at), draft=VALUES(draft),
                tags=VALUES(tags), categories=VALUES(categories), series=VALUES(series)
        """, (
            slug,
            str(fm.get('title') or slug),
            body,
            str(fm.get('description') or ''),
            dt,
            upd,
            1 if fm.get('draft') else 0,
            ','.join(fm.get('tags') or []),
            ','.join(fm.get('categories') or []),
            ','.join(fm.get('series') or []),
        ))
        n_post += 1

# ---- 站点设置
site_path = os.path.join(DATA, 'site.json')
if os.path.exists(site_path):
    site = json.load(io.open(site_path, encoding='utf-8'))
    for k, v in site.items():
        cur.execute("INSERT INTO settings (k, v) VALUES (%s, %s) ON DUPLICATE KEY UPDATE v=VALUES(v)",
                    (str(k), str(v or '')))
    print('设置项：', len(site))

# ---- 更新日志
cl_path = os.path.join(DATA, 'changelog.json')
n_cl = 0
if os.path.exists(cl_path):
    d = json.load(io.open(cl_path, encoding='utf-8'))
    entries = d.get('entries', []) if isinstance(d, dict) else d
    cur.execute("DELETE FROM changelog")
    for e in entries:
        cur.execute("""INSERT INTO changelog (version, released, title, changes)
                       VALUES (%s,%s,%s,%s)""",
                    (e.get('version') or '', e.get('date') or '2026-10-30',
                     e.get('title') or '',
                     json.dumps(e.get('changes') or [], ensure_ascii=False)))
        n_cl += 1

print('迁移完成：文章 %d 篇，版本 %d 条' % (n_post, n_cl))
cur.execute("SELECT COUNT(*) c FROM posts"); print('posts 表:', cur.fetchone()['c'])
cur.execute("SELECT COUNT(*) c FROM changelog"); print('changelog 表:', cur.fetchone()['c'])
cur.execute("SELECT COUNT(*) c FROM settings"); print('settings 表:', cur.fetchone()['c'])
conn.close()
