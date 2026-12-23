#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
层的后台 —— 单文件、零依赖（Python 3.6+ 标准库）
侧边栏布局：仪表盘 / 文章 / 媒体库 / 站点资料 / 站点设置
"""

import base64
import cgi
import gzip
import hashlib
import hmac
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import urlopen

import pymysql

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, 'config.json')
STATIC = os.path.join(BASE, 'static')

SITE = '/opt/boke-site'
POSTS = os.path.join(SITE, 'content', 'posts')
DATA = os.path.join(SITE, 'data')
SITE_JSON = os.path.join(DATA, 'site.json')
PUBLIC = '/var/www/boke'
HUGO = '/usr/local/bin/hugo'
UPLOADS = os.path.join(SITE, 'static', 'uploads')
CHANGELOG = os.path.join(DATA, 'changelog.json')
SYNC_FILE = os.path.join(BASE, 'sync.json')
BACKUP_DIR = '/opt/boke-backups'
PROJECTS_DIR = os.path.join(SITE, 'content', 'projects')
AUDIT = os.path.join(BASE, 'audit.log')

# 网盘：文件存放在站点目录之外，只能通过带计数的接口下载
PAN_DIR = '/opt/boke-pan'
PAN_TMP = os.path.join(PAN_DIR, '.tmp')
PAN_QUOTA = 12 * 1024 * 1024 * 1024   # 12GB 总配额

DB_PASS = ''
_p = os.path.join(BASE, 'db.pass')
if os.path.exists(_p):
    DB_PASS = io.open(_p, encoding='utf-8').read().strip()

DB_CONF = dict(host='127.0.0.1', user='boke', password=DB_PASS, database='boke',
               charset='utf8mb4', autocommit=True,
               cursorclass=pymysql.cursors.DictCursor)


def db():
    return pymysql.connect(**DB_CONF)


def split_csv(v):
    return [x.strip() for x in str(v or '').split(',') if x.strip()]


def parse_dt(text):
    """宽松解析日期：只取年月日时分，忽略时区写法（服务器就是 +08:00）"""
    t = (text or '').strip()
    m = re.match(r'(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2}))?)?', t)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        int(m.group(4) or 9), int(m.group(5) or 0), int(m.group(6) or 0))
    except ValueError:
        return None


TTL = 60 * 60 * 24 * 7
SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9\-]{0,80}$')
IMAGE_EXT = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.avif', '.svg')


# ---------------------------------------------------------------- 配置

def hash_pwd(pwd, salt):
    return hashlib.pbkdf2_hmac('sha256', pwd.encode('utf-8'), salt.encode('utf-8'), 120000).hex()


def new_salt():
    return base64.b32encode(os.urandom(8)).decode('ascii').lower()


def load_config():
    if os.path.exists(CONFIG):
        with io.open(CONFIG, 'r', encoding='utf-8') as f:
            return json.load(f)

    pwd = base64.b32encode(os.urandom(9)).decode('ascii').lower().rstrip('=')[:14]
    salt = new_salt()
    cfg = {
        'salt': salt,
        'password_hash': hash_pwd(pwd, salt),
        'secret': base64.b32encode(os.urandom(32)).decode('ascii'),
        'created': int(time.time()),
    }
    save_config(cfg)
    with io.open(os.path.join(BASE, 'initial-password.txt'), 'w', encoding='utf-8') as f:
        f.write('初始密码：%s\n' % pwd)
    print('[admin] 初始密码：%s' % pwd)
    return cfg


def save_config(cfg):
    with io.open(CONFIG, 'w', encoding='utf-8') as f:
        f.write(json.dumps(cfg, indent=2))
    try:
        os.chmod(CONFIG, 0o600)
    except OSError:
        pass


CFG = load_config()


# ---------------------------------------------------------------- 站点资料

DEFAULT_SITE = {
    'title': '层',
    'subtitle': 'LAYERS',
    'description': '从内核到浏览器，一层一层往上拆。',
    'footer': '层 · Hugo 生成 · Nginx 托管',
    'author': '',
    'bio': '',
    'avatar': '',
}


def load_site():
    data = dict(DEFAULT_SITE)
    try:
        conn = db()
        with conn.cursor() as cur:
            cur.execute("SELECT k, v FROM settings")
            for r in cur.fetchall():
                data[r['k']] = r['v']
        conn.close()
    except Exception:
        pass
    return data


def save_site(new):
    conn = db()
    try:
        with conn.cursor() as cur:
            for k, v in new.items():
                cur.execute("INSERT INTO settings (k, v) VALUES (%s, %s) "
                            "ON DUPLICATE KEY UPDATE v=VALUES(v)", (str(k), str(v or '')))
    finally:
        conn.close()

def sign(ts):
    msg = ('sid:%s' % ts).encode('utf-8')
    return hmac.new(CFG['secret'].encode('utf-8'), msg, hashlib.sha256).hexdigest()[:32]


def make_token(uid, username, role):
    ts = str(int(time.time()))
    payload = '%s.%s.%s.%s' % (ts, uid, role, username)
    return payload + '.' + sign(payload)


def parse_token(tok):
    """校验并解析会话令牌，返回 {uid, role, username} 或 None"""
    if not tok or tok.count('.') < 3:
        return None
    sig = tok.split('.')[-1]
    payload = tok[:-(len(sig) + 1)]
    if not hmac.compare_digest(sig, sign(payload)):
        return None
    parts = payload.split('.')
    if len(parts) != 4:
        return None
    ts, uid, role, username = parts
    try:
        if (time.time() - int(ts)) >= TTL:
            return None
    except ValueError:
        return None
    if role not in ('admin', 'readonly'):
        return None
    try:
        uid = int(uid)
    except ValueError:
        return None
    return {'uid': uid, 'role': role, 'username': username}


def csrf():
    return hmac.new(CFG['secret'].encode('utf-8'), b'csrf', hashlib.sha256).hexdigest()[:32]


# ---------------------------------------------------------------- 文章

def slugify(name):
    s = (name or '').strip().lower()
    s = re.sub(r'[^a-z0-9\u4e00-\u9fa5\- ]+', '', s)
    s = re.sub(r'[\s_]+', '-', s)
    s = re.sub(r'-{2,}', '-', s).strip('-')
    return s or 'post-' + datetime.now().strftime('%Y%m%d%H%M%S')


def safe_slug(slug):
    if not slug:
        return None
    slug = os.path.basename(slug).replace('.md', '')
    if SLUG_RE.match(slug):
        return slug
    if re.match(r'^[a-z0-9\u4e00-\u9fa5\-]{1,80}$', slug):
        return slug
    return None


def parse_front(text):
    data = {}
    body = text
    if text.startswith('---'):
        end = text.find('\n---', 3)
        if end != -1:
            fm = text[3:end].strip('\n')
            body = text[end + 4:].lstrip('\n')
            for line in fm.split('\n'):
                if not line.strip() or line.strip().startswith('#') or ':' not in line:
                    continue
                key, _, val = line.partition(':')
                key = key.strip()
                val = val.strip()
                if not key:
                    continue
                if val.startswith('[') and val.endswith(']'):
                    inner = val[1:-1].strip()
                    items = []
                    if inner:
                        for part in re.split(r',(?![^\[]*\])', inner):
                            part = part.strip().strip('"').strip("'")
                            if part:
                                items.append(part)
                    data[key] = items
                elif val.lower() in ('true', 'false'):
                    data[key] = val.lower() == 'true'
                else:
                    data[key] = val.strip('"').strip("'")
    return data, body


def yaml_list(items):
    return '[' + ', '.join('"%s"' % str(i).replace('"', '') for i in items) + ']'


def build_front(data):
    lines = ['---']
    lines.append('title: "%s"' % str(data.get('title', '')).replace('"', '\\"'))
    lines.append('date: %s' % data.get('date'))
    if data.get('lastmod'):
        lines.append('lastmod: %s' % data.get('lastmod'))
    lines.append('draft: %s' % ('true' if data.get('draft') else 'false'))
    if data.get('tags'):
        lines.append('tags: %s' % yaml_list(data['tags']))
    if data.get('categories'):
        lines.append('categories: %s' % yaml_list(data['categories']))
    if data.get('series'):
        lines.append('series: %s' % yaml_list(data['series']))
    if data.get('cover'):
        lines.append('cover: "%s"' % str(data['cover']).replace('"', '\\"'))
    if data.get('pinned'):
        lines.append('pin: true')
    if data.get('description'):
        lines.append('description: "%s"' % str(data['description']).replace('"', '\\"'))
    lines.append('---')
    lines.append('')
    return '\n'.join(lines)


def get_post(slug):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM posts WHERE slug=%s", (slug,))
            r = cur.fetchone()
    finally:
        conn.close()
    if not r:
        return None
    return {
        'title': r['title'],
        'cover': r['cover'] or '',
        'date': r['published'].strftime('%Y-%m-%dT%H:%M:%S+08:00'),
        'draft': bool(r['draft']),
        'tags': split_csv(r['tags']),
        'categories': split_csv(r['categories']),
        'series': split_csv(r['series']),
        'description': r['summary'] or '',
        'body': r['body'] or '',
    }

def list_posts(q='', state=''):
    out = []
    sql = ("SELECT slug,title,summary,published,updated_at,draft,tags,categories,series,body,views,hidden,cover,pinned "
           "FROM posts WHERE 1=1 AND deleted=0")
    args = []
    if q:
        sql += " AND (title LIKE %s OR summary LIKE %s OR tags LIKE %s)"
        like = '%' + q + '%'
        args += [like, like, like]
    if state == 'live':
        sql += " AND draft=0"
    elif state == 'draft':
        sql += " AND draft=1"
    sql += " ORDER BY pinned DESC, sort ASC, published DESC, id DESC"

    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            for r in cur.fetchall():
                out.append({
                    'slug': r['slug'],
                    'file': r['slug'] + '.md',
                    'title': r['title'],
                    'date': r['published'].strftime('%Y-%m-%dT%H:%M:%S+08:00'),
                    'draft': bool(r['draft']),
                    'hidden': bool(r['hidden']),
                    'pinned': bool(r['pinned']),
                    'cover': r['cover'] or '',
                    'tags': split_csv(r['tags']),
                    'categories': split_csv(r['categories']),
                    'series': split_csv(r['series']),
                    'description': r['summary'] or '',
                    'words': len(re.sub(r'\s+', '', r['body'] or '')),
                    'views': int(r['views'] or 0),
                    'mtime': int(r['published'].timestamp()),
                })
    finally:
        conn.close()
    return out

def list_media():
    """全站图片：文章上传图（可管理）+ 站点资源图（只读展示）"""
    items = []

    def scan(root, base_url, src, skip=()):
        if not os.path.isdir(root):
            return
        skip = {os.path.normpath(s) for s in skip}
        for r, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if os.path.normpath(os.path.join(r, d)) not in skip]
            for name in files:
                if not name.lower().endswith(IMAGE_EXT):
                    continue
                full = os.path.join(r, name)
                rel = os.path.relpath(full, root).replace('\\', '/')
                items.append({
                    'name': name,
                    'url': (base_url + rel) if base_url else '',
                    'size': os.path.getsize(full),
                    'mtime': int(os.path.getmtime(full)),
                    'rel': rel,
                    'src': src,
                })

    scan(UPLOADS, '/uploads/', 'upload')
    scan(os.path.join(SITE, 'assets'), '', 'site')
    scan(os.path.join(SITE, 'static'), '/', 'site', skip=(UPLOADS,))
    items.sort(key=lambda x: (x['src'], -x['mtime']))
    return items


def human_size(n):
    for unit in ('B', 'KB', 'MB'):
        if n < 1024:
            return ('%d %s' % (n, unit)) if unit == 'B' else ('%.1f %s' % (n, unit))
        n /= 1024.0
    return '%.1f GB' % n


def export_site():
    """把数据库导出成 Hugo 读取的文件。后台本身只操作数据库，文件在发布时才生成。"""
    if not os.path.isdir(POSTS):
        os.makedirs(POSTS)
    if not os.path.isdir(DATA):
        os.makedirs(DATA)

    # 清掉旧文章（保留 section 索引）
    for name in os.listdir(POSTS):
        if name.endswith('.md') and name != '_index.md':
            try:
                os.remove(os.path.join(POSTS, name))
            except OSError:
                pass

    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM posts WHERE hidden=0 AND deleted=0 ORDER BY published ASC, id ASC")
            rows = cur.fetchall()

            for r in rows:
                data = {
                    'title': r['title'],
                    'cover': r['cover'] or '',
                    'pinned': bool(r['pinned']) if 'pinned' in r.keys() else False,
                    'date': r['published'].strftime('%Y-%m-%dT%H:%M:%S+08:00'),
                    'draft': bool(r['draft']),
                    'tags': split_csv(r['tags']),
                    'categories': split_csv(r['categories']),
                    'series': split_csv(r['series']),
                    'description': r['summary'] or '',
                }
                if r['updated_at']:
                    data['lastmod'] = r['updated_at'].strftime('%Y-%m-%dT%H:%M:%S+08:00')
                with io.open(os.path.join(POSTS, r['slug'] + '.md'), 'w', encoding='utf-8') as f:
                    f.write(build_front(data) + (r['body'] or ''))

            # 项目 → content/projects/*.md（每个项目一个独立页面）
            if not os.path.isdir(PROJECTS_DIR):
                os.makedirs(PROJECTS_DIR)
            for fn in os.listdir(PROJECTS_DIR):
                if fn.endswith('.md'):
                    try:
                        os.remove(os.path.join(PROJECTS_DIR, fn))
                    except OSError:
                        pass

            with io.open(os.path.join(PROJECTS_DIR, '_index.md'), 'w', encoding='utf-8') as f:
                f.write('---\ntitle: "项目"\n---\n\n'
                        '能跑起来、有 README、能一条命令复现的，才写在这里。\n')

            cur.execute("SELECT slug,name,status,description,body,stack,note,url,demo,sort,shots,created_at "
                        "FROM projects ORDER BY sort ASC, id ASC")
            for r in cur.fetchall():
                fm = ['---']
                fm.append('title: "%s"' % str(r['name']).replace('"', '\\"'))
                fm.append('slug: "%s"' % (r['slug'] or ('p%d' % (r['sort'] or 0))))
                fm.append('status: "%s"' % str(r['status'] or '').replace('"', '\\"'))
                fm.append('summary: "%s"' % str(r['description'] or '').replace('"', '\\"').replace('\n', ' '))
                fm.append('stack: "%s"' % str(r['stack'] or '').replace('"', '\\"'))
                fm.append('repo: "%s"' % str(r['url'] or ''))
                fm.append('demo: "%s"' % str(r['demo'] or ''))
                shots = [ln.strip() for ln in (r['shots'] or '').splitlines() if ln.strip()]
                if shots:
                    fm.append('shots:')
                    for s in shots:
                        fm.append('  - "%s"' % str(s).replace('"', '\\"'))
                fm.append('weight: %d' % (int(r['sort'] or 0) + 1))
                created = r['created_at'].strftime('%Y-%m-%d') if r['created_at'] else '2026-10-30'
                fm.append('date: "%s"' % created)
                if r['created_at']:
                    fm.append('created_at: "%s"' % created)
                fm.append('---')
                text = '\n'.join(fm) + '\n\n' + (r['body'] or r['note'] or '')
                fn = (r['slug'] or ('p%d' % (r['sort'] or 0))) + '.md'
                with io.open(os.path.join(PROJECTS_DIR, fn), 'w', encoding='utf-8') as f:
                    f.write(text)

            cur.execute("SELECT k, v FROM settings")
            site = {}
            for r in cur.fetchall():
                site[r['k']] = r['v']
            with io.open(os.path.join(DATA, 'site.json'), 'w', encoding='utf-8') as f:
                f.write(json.dumps(site, indent=2, ensure_ascii=False))

            cur.execute("""SELECT version, released, title, changes FROM changelog
                           ORDER BY released DESC, id DESC""")
            entries = []
            for r in cur.fetchall():
                try:
                    changes = json.loads(r['changes'] or '[]')
                except Exception:
                    changes = []
                entries.append({
                    'version': r['version'],
                    'date': r['released'].strftime('%Y-%m-%d'),
                    'title': r['title'] or '',
                    'changes': changes,
                })
            with io.open(os.path.join(DATA, 'changelog.json'), 'w', encoding='utf-8') as f:
                f.write(json.dumps({'entries': entries}, indent=2, ensure_ascii=False))
    finally:
        conn.close()

    return len(rows)


def run_publish():
    started = time.time()
    try:
        count = export_site()
        proc = subprocess.Popen(
            [HUGO, '--minify', '--cleanDestinationDir', '-d', PUBLIC],
            cwd=SITE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        out = proc.communicate(timeout=180)[0].decode('utf-8', 'replace')
        ok = proc.returncode == 0
        if ok:
            out = '导出 %d 篇文章 · %s' % (count, out)
    except Exception as e:
        out = '构建异常：%s' % e
        ok = False
    return ok, out.strip(), round(time.time() - started, 1)

def audit(action, target='', detail='', ok=True, ip=''):
    try:
        conn = db()
        with conn.cursor() as cur:
            cur.execute("INSERT INTO audit (ts, action, target, detail, ok, ip) "
                        "VALUES (NOW(), %s, %s, %s, %s, %s)",
                        (action, str(target)[:255], str(detail)[:400], 1 if ok else 0, str(ip)[:64]))
        conn.close()
    except Exception:
        pass

def read_audit(limit=1000):
    out = []
    try:
        conn = db()
        with conn.cursor() as cur:
            cur.execute("SELECT ts, action, target, detail, ok, ip FROM audit "
                        "ORDER BY id DESC LIMIT %s", (int(limit),))
            for r in cur.fetchall():
                out.append({
                    'time': r['ts'].strftime('%Y-%m-%d %H:%M:%S'),
                    'action': r['action'],
                    'target': r['target'],
                    'detail': r['detail'],
                    'ok': bool(r['ok']),
                    'ip': r['ip'],
                })
        conn.close()
    except Exception:
        pass
    return out

def load_changelog():
    out = []
    try:
        conn = db()
        with conn.cursor() as cur:
            cur.execute("""SELECT id, version, released, title, changes FROM changelog
                           ORDER BY released DESC, id DESC""")
            for r in cur.fetchall():
                try:
                    changes = json.loads(r['changes'] or '[]')
                except Exception:
                    changes = []
                out.append({
                    'id': r['id'],
                    'version': r['version'],
                    'date': r['released'].strftime('%Y-%m-%d'),
                    'title': r['title'] or '',
                    'changes': changes,
                })
        conn.close()
    except Exception:
        pass
    return out

def save_changelog(entries):
    """保留给旧调用：整表覆盖"""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM changelog")
            for e in entries:
                cur.execute("INSERT INTO changelog (version, released, title, changes) VALUES (%s,%s,%s,%s)",
                            (e.get('version') or '', e.get('date') or '2026-10-30',
                             e.get('title') or '', json.dumps(e.get('changes') or [], ensure_ascii=False)))
    finally:
        conn.close()

CHANGE_TYPES = ('feat', 'fix', 'improve', 'remove')


def parse_changes(text):
    out = []
    for line in (text or '').split('\n'):
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if parts[0] in CHANGE_TYPES:
            out.append({'type': parts[0], 'text': parts[1] if len(parts) > 1 else ''})
        else:
            out.append({'type': 'feat', 'text': line})
    return out


ACTION_LABELS = {
    'login': '登录',
    'login-fail': '登录失败',
    'chart': '<path d="M4 20V10M10 20V4M16 20v-8M22 20v-6"/>',
    'save': '保存文章',
    'delete': '删除文章',
    'publish': '重新生成',
    'upload': '上传图片',
    'media-delete': '删除图片',
    'profile': '保存资料',
    'settings': '保存设置',
    'changelog': '保存版本',
    'changelog-delete': '删除版本',
    'logs-clear': '清空日志',
    'password': '修改密码',
    'tag': '重命名标签',
    'tag-delete': '删除标签',
    'batch': '批量操作',
    'visits-clear': '清空访客',
    'backup': '数据库备份',
    'project': '保存项目',
    'project-delete': '删除项目',
    'pan-upload': '上传网盘文件',
    'pan-save': '编辑网盘文件',
    'pan-delete': '删除网盘文件',
    'pan-batch-delete': '批量删除网盘文件',
    'likes-clear': '清空点赞记录',
    'backup-delete': '删除备份',
    'posts-reorder': '文章拖动排序',
    'post-hidden': '切换文章隐藏',
    'post-pin': '切换文章置顶',
    'projects-reorder': '项目拖动排序',
    'message-toggle': '切换留言可见',
    'message-delete': '删除留言',
    'messages-settings': '保存留言设置',
    'message-block': '拦截敏感留言',
    'trash-restore': '恢复文章',
    'trash-delete': '彻底删除文章',
    'trash-clear': '清空回收站',
    'announcement': '保存公告条',
    'account-add': '新增账户',
    'account-delete': '删除账户',
    'account-reset': '重置账户密码',
}


# ---------------------------------------------------------------- 统计

def site_stats():
    out = {'posts': 0, 'tags': 0, 'categories': 0, 'views': 0, 'visits': 0, 'projects': 0}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) c FROM posts WHERE draft=0 AND hidden=0 AND deleted=0")
                out['posts'] = cur.fetchone()['c']
                cur.execute("SELECT tags, categories FROM posts WHERE draft=0")
                tags, cats = set(), set()
                for r in cur.fetchall():
                    for t in split_csv(r['tags']):
                        tags.add(t)
                    for c in split_csv(r['categories']):
                        cats.add(c)
                out['tags'] = len(tags)
                out['categories'] = len(cats)
                cur.execute("SELECT COALESCE(SUM(views),0) s FROM posts")
                out['views'] = int(cur.fetchone()['s'] or 0)
                cur.execute("SELECT COUNT(*) c FROM visits")
                out['visits'] = cur.fetchone()['c']
                cur.execute("SELECT COUNT(*) c FROM projects")
                out['projects'] = cur.fetchone()['c']
        finally:
            conn.close()
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- 统计明细

def visit_daily(days=7):
    """返回最近 N 天，没访问的日子补 0"""
    counts = {}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT DATE(ts) d, COUNT(*) c FROM visits "
                            "WHERE ts > NOW() - INTERVAL %s DAY GROUP BY DATE(ts)", (int(days),))
                for r in cur.fetchall():
                    counts[r['d']] = r['c']
        finally:
            conn.close()
    except Exception:
        pass

    out = []
    today = datetime.now().date()
    for i in range(int(days) - 1, -1, -1):
        d = today - timedelta(days=i)
        out.append({'d': d, 'c': counts.get(d, 0)})
    return out


def top_posts(n=5):
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT slug, title, views FROM posts WHERE draft=0 AND hidden=0 AND deleted=0 "
                            "ORDER BY views DESC, published DESC LIMIT %s", (int(n),))
                out = cur.fetchall()
        finally:
            conn.close()
    except Exception:
        pass
    return out


def render_stats(flash=''):
    daily = visit_daily(14)
    tops = top_posts(8)
    regs = visit_regions(10)

    def gauge(gid, vid, label):
        return ('<div class="gauge"><svg viewBox="0 0 84 84">'
                '<circle class="g-bg" cx="42" cy="42" r="34"></circle>'
                '<circle class="g-val" id="%s" cx="42" cy="42" r="34"></circle></svg>'
                '<div class="g-txt"><b id="%s">—</b><span>%s</span></div></div>'
                % (gid, vid, label))

    stats = site_stats()
    v = visit_stats()

    extra = {'likes': 0, 'messages': 0, 'pan_files': 0, 'pan_dl': 0, 'pan_used': 0}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COALESCE(SUM(likes),0) s FROM posts")
                extra['likes'] = int(cur.fetchone()['s'] or 0)
                cur.execute("SELECT COUNT(*) c FROM messages")
                extra['messages'] = cur.fetchone()['c']
                cur.execute("SELECT COUNT(*) c, COALESCE(SUM(downloads),0) d FROM pan_files")
                row = cur.fetchone()
                extra['pan_files'] = row['c']
                extra['pan_dl'] = int(row['d'] or 0)
        finally:
            conn.close()
    except Exception:
        pass
    extra['pan_used'] = pan_used()

    body = """<header class="page-head">
  <div><h1>统计</h1><p>站点数据和访问情况</p></div>
  <a class="btn ghost" href="/stats/" target="_blank">前台统计页 ↗</a>
</header>
<div class="page-body">
  %(flash)s

  <div class="stat-row five">
    <div class="stat-card"><b>%(visits)s</b><span>总访问</span></div>
    <div class="stat-card"><b>%(today)s</b><span>今日访问</span></div>
    <div class="stat-card"><b>%(uv)s</b><span>今日独立 IP</span></div>
    <div class="stat-card"><b>%(views)s</b><span>文章阅读</span></div>
    <div class="stat-card"><b>%(posts)s</b><span>已发布文章</span></div>
  </div>

  <div class="stat-row">
    <div class="stat-card"><b>%(n_likes)s</b><span>累计点赞</span></div>
    <div class="stat-card"><b>%(n_msgs)s</b><span>累计留言</span></div>
    <div class="stat-card"><b>%(n_panfiles)s</b><span>网盘文件</span></div>
    <div class="stat-card"><b>%(n_pandl)s</b><span>网盘下载</span></div>
    <div class="stat-card"><b>%(pan_used)s</b><span>网盘已用</span></div>
  </div>

  <div class="panel">
    <div class="panel-head"><h2>近 14 天访问</h2><span class="muted" id="stToday"></span></div>
    <div id="stDaily" class="chart-box-lg"></div>
  </div>

  <div class="chart-row">
    <div class="panel" style="flex:1.2;min-width:0">
      <div class="panel-head"><h2>阅读排行</h2></div>
      <div id="stTop" class="chart-box-lg"></div>
    </div>
    <div class="panel" style="flex:1;min-width:0">
      <div class="panel-head"><h2>访客省份</h2></div>
      <div id="stRegion" class="chart-box-sm" style="height:240px"></div>
    </div>
  </div>
</div>%(chart_js)s""" % {
        'flash': flash_block(flash),
        'visits': stats['visits'], 'today': v['today'], 'uv': v['uv'],
        'views': stats['views'], 'posts': stats['posts'],
        'n_likes': extra['likes'], 'n_msgs': extra['messages'],
        'n_panfiles': extra['pan_files'], 'n_pandl': extra['pan_dl'],
        'pan_used': human_size(extra['pan_used']),
        'chart_js': '<script>%s</script>' % STATS_CHART_JS
                    .replace('__DAILY__', json.dumps([[d['d'].strftime('%m-%d'), d['c']] for d in daily]))
                    .replace('__REGIONS__', json.dumps([{'name': r['region'] or '未知', 'value': r['c']}
                                                        for r in regs], ensure_ascii=False))
                    .replace('__TOP__', json.dumps([{'name': t['title'], 'value': t['views'] or 0} for t in tops],
                                                   ensure_ascii=False).replace('</', '<\\/')),
    }
    return page_shell('统计', body, active='stats',
                      extra_head='<script src="/admin/static/vendor/echarts.min.js"></script>')



# ---------------------------------------------------------------- 访客记录

def ua_label(ua):
    u = (ua or '').lower()
    if not u:
        return '未知'
    if 'bot' in u or 'spider' in u or 'crawl' in u or 'slurp' in u:
        return '爬虫'

    if 'iphone' in u:
        dev = 'iPhone'
    elif 'ipad' in u:
        dev = 'iPad'
    elif 'android' in u:
        dev = 'Android'
    elif 'windows' in u:
        dev = 'Windows'
    elif 'mac os' in u or 'macintosh' in u:
        dev = 'Mac'
    elif 'linux' in u:
        dev = 'Linux'
    else:
        dev = '其他'

    if 'micromessenger' in u:
        br = '微信'
    elif 'edg/' in u:
        br = 'Edge'
    elif 'firefox' in u:
        br = 'Firefox'
    elif 'chrome' in u:
        br = 'Chrome'
    elif 'safari' in u:
        br = 'Safari'
    else:
        br = ''
    return (dev + ' · ' + br) if br else dev


def record_visit(ip, path, referer, ua, region='', city=''):
    """5 分钟内同 IP 同页面只记一次，顺带清理 30 天前的记录"""
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM visits WHERE ip=%s AND path=%s "
                            "AND ts > NOW() - INTERVAL 5 MINUTE LIMIT 1", (ip, path))
                if cur.fetchone():
                    return False
                cur.execute("INSERT INTO visits (ts, ip, region, city, path, referer, ua) "
                            "VALUES (NOW(), %s, %s, %s, %s, %s, %s)",
                            (str(ip)[:64], str(region)[:64], str(city)[:64],
                             str(path)[:255], str(referer)[:255], str(ua)[:300]))
                cur.execute("DELETE FROM visits WHERE ts < NOW() - INTERVAL 30 DAY")
            return True
        finally:
            conn.close()
    except Exception:
        return False


def visit_stats():
    conn = db()
    out = {'today': 0, 'uv': 0, 'week': 0, 'total': 0}
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) c FROM visits WHERE DATE(ts)=CURDATE()")
            out['today'] = cur.fetchone()['c']
            cur.execute("SELECT COUNT(DISTINCT ip) c FROM visits WHERE DATE(ts)=CURDATE()")
            out['uv'] = cur.fetchone()['c']
            cur.execute("SELECT COUNT(*) c FROM visits WHERE ts > NOW() - INTERVAL 7 DAY")
            out['week'] = cur.fetchone()['c']
            cur.execute("SELECT COUNT(*) c FROM visits")
            out['total'] = cur.fetchone()['c']
    finally:
        conn.close()
    return out


def read_visits(limit=300, path_filter=''):
    out = []
    sql = "SELECT ts, ip, region, city, path, referer, ua FROM visits"
    args = []
    if path_filter:
        sql += " WHERE path LIKE %s"
        args.append('%' + path_filter + '%')
    sql += " ORDER BY id DESC LIMIT %s"
    args.append(int(limit))
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                for r in cur.fetchall():
                    out.append({
                        'time': r['ts'].strftime('%m-%d %H:%M:%S'),
                        'ip': r['ip'],
                        'region': r['region'] or '未知',
                        'city': r['city'] or '',
                        'path': r['path'],
                        'referer': r['referer'],
                        'device': ua_label(r['ua']),
                    })
        finally:
            conn.close()
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- 自动同步

_ctx = threading.local()
_sync_lock = threading.Lock()
_sync_pending = False


def load_sync():
    try:
        with io.open(SYNC_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'at': '', 'ok': None}


def save_sync(data):
    try:
        with io.open(SYNC_FILE, 'w', encoding='utf-8') as f:
            f.write(json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def _sync_worker():
    global _sync_pending
    while _sync_pending:
        _sync_pending = False
        with _sync_lock:
            ok, out, secs = run_publish()
            save_sync({
                'at': datetime.now().strftime('%H:%M:%S'),
                'ok': ok,
                'secs': secs,
                'msg': '' if ok else out[:200],
            })


def trigger_sync():
    """数据变了就自动同步到站点，调用方不用等"""
    global _sync_pending
    _sync_pending = True
    if _sync_lock.locked():
        return
    t = threading.Thread(target=_sync_worker)
    t.daemon = True
    t.start()


# ---------------------------------------------------------------- 图标

ICONS = {
    'dash': '<rect x="3" y="3" width="7" height="7" rx="1.6"/><rect x="14" y="3" width="7" height="7" rx="1.6"/><rect x="3" y="14" width="7" height="7" rx="1.6"/><rect x="14" y="14" width="7" height="7" rx="1.6"/>',
    'doc': '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/><path d="M9 13h6M9 17h4"/>',
    'image': '<rect x="3" y="4" width="18" height="16" rx="2.5"/><circle cx="8.5" cy="9.5" r="1.6"/><path d="M21 16l-5-5-6 6"/>',
    'user': '<circle cx="12" cy="8" r="3.6"/><path d="M4.5 20c.9-3.6 3.9-5.4 7.5-5.4s6.6 1.8 7.5 5.4"/>',
    'gear': '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-1.8-.3 1.6 1.6 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.6 1.6 0 0 0-1-1.5 1.6 1.6 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0 .3-1.8 1.6 1.6 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.6 1.6 0 0 0 1.5-1 1.6 1.6 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 1.8.3H9a1.6 1.6 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.6 1.6 0 0 0 1 1.5 1.6 1.6 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0-.3 1.8V9a1.6 1.6 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.6 1.6 0 0 0-1.5 1z"/>',
    'up': '<path d="M12 19V5M5 12l7-7 7 7"/>',
    'clock': '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    'folder': '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    'cloud': '<path d="M17.5 19a4.5 4.5 0 0 0 .42-8.98 6.5 6.5 0 0 0-12.6 1.7A4 4 0 0 0 6.5 19z"/>',
    'heart': '<path d="M12 20.8S4.6 16.2 2.6 11.7C1.2 8.5 3 5 6.4 5c2 0 3.6 1.1 4.6 2.7h2c1-1.6 2.6-2.7 4.6-2.7 3.4 0 5.2 3.5 3.8 6.7-2 4.5-9.4 9.1-9.4 9.1z"/>',
    'trash': '<path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2m3 0v14a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2V6h12z"/>',
    'chat': '<path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5c-1.2 0-2.4-.2-3.4-.7L3 21l1.8-4.5A8.5 8.5 0 1 1 21 11.5z"/>',
    'chart': '<path d="M4 20V10M10 20V4M16 20v-8M22 20v-6"/>',
    'save': '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/>',
    'eye': '<path d="M2 12s3.6-6.5 10-6.5S22 12 22 12s-3.6 6.5-10 6.5S2 12 2 12z"/><circle cx="12" cy="12" r="2.8"/>',
    'tag2': '<path d="M20.5 13.5l-7 7a2 2 0 0 1-2.8 0l-6.2-6.2a2 2 0 0 1-.6-1.4V4.5a2 2 0 0 1 2-2h8.4a2 2 0 0 1 1.4.6l6.2 6.2a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.3"/>',
    'tag': '<path d="M20.5 13.5l-7 7a2 2 0 0 1-2.8 0l-6.2-6.2a2 2 0 0 1-.6-1.4V4.5a2 2 0 0 1 2-2h8.4a2 2 0 0 1 1.4.6l6.2 6.2a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.3"/>',
}


def icon(key, cls=''):
    return ('<svg class="%s" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">%s</svg>'
            % (cls, ICONS.get(key, '')))


# ---------------------------------------------------------------- 布局

def sidebar(active):
    site = load_site()
    sync = load_sync()
    if sync.get('ok') is True:
        sync_cls, sync_txt = 'ok', '已同步 ' + (sync.get('at') or '')
    elif sync.get('ok') is False:
        sync_cls, sync_txt = 'fail', '同步失败'
    else:
        sync_cls, sync_txt = '', '尚未生成'

    is_admin = getattr(_ctx, 'role', 'admin') == 'admin'

    groups = [
        ('内容', [('dash', '仪表盘', '/admin/', 'dash'), ('posts', '文章', '/admin/posts', 'doc'),
                  ('media', '媒体库', '/admin/media', 'image'),
                  ('pan', '网盘', '/admin/pan', 'cloud'),
                  ('likes', '点赞记录', '/admin/likes', 'heart'),
                  ('messages', '留言板', '/admin/messages', 'chat'),
                  ('projects', '项目', '/admin/projects', 'folder'),
                  ('stats', '统计', '/admin/stats', 'chart'),
                  ('tags', '标签', '/admin/tags', 'tag'),
                  ('changelog', '更新日志', '/admin/changelog', 'tag2')]),
        ('站点', [('profile', '站点资料', '/admin/profile', 'user'),
                  ('settings', '站点设置', '/admin/settings', 'gear')]),
        ('系统', [('visits', '访客记录', '/admin/visits', 'eye'),
                  ('trash', '回收站', '/admin/trash', 'trash'),
                  ('accounts', '账户管理', '/admin/accounts', 'user'),
                  ('backup', '自动备份', '/admin/backup', 'save'),
                  ('logs', '操作日志', '/admin/logs', 'clock')]),
    ]
    if not is_admin:
        groups = [(g, [i for i in items if i[0] != 'accounts']) for g, items in groups]
    parts = []
    for gname, items in groups:
        parts.append('<div class="side-group">%s</div>' % gname)
        for key, label, href, ic in items:
            cls = 'side-link' + (' is-active' if key == active else '')
            parts.append('<a class="%s" href="%s">%s<span>%s</span></a>'
                         % (cls, href, icon(ic, 'ic'), label))

    return """<aside class="sidebar">
  <a class="side-brand" href="/admin/">
    <span class="side-logo"><i></i><i></i><i></i></span>
    <span class="side-txt"><b>管理后台</b><small>%(site_name)s</small></span>
  </a>
  <nav class="side-nav">%(items)s</nav>
  <div class="side-foot">
    <div class="side-user">
      <span class="side-u-name">%(username)s</span>
      <span class="role-badge %(role_cls)s">%(role_label)s</span>
    </div>
    <div class="sync-state %(sync_cls)s"><i></i>%(sync_txt)s</div>
    <div class="side-links">
      <a class="side-mini" href="/" target="_blank" rel="noopener">看站点 ↗</a>
      <a class="side-mini" href="/admin/logout">退出</a>
    </div>
  </div>
</aside>""" % {
        'site_name': html.escape(site.get('title') or '站点'),
        'items': ''.join(parts),
        'sync_cls': sync_cls,
        'sync_txt': html.escape(sync_txt),
        'username': html.escape(getattr(_ctx, 'username', '') or '管理员'),
        'role_label': '管理员' if is_admin else '只读',
        'role_cls': 'is-admin' if is_admin else 'is-readonly',
    }

def page_shell(title, body, active='', full=False, extra_head='', tail=''):
    preload = '<link rel="preload" as="image" href="/admin/static/img/bg-admin.jpg">'
    if getattr(_ctx, 'embed', False):
        return """<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="csrf" content="%(csrf)s">
<title>%(title)s</title>
<link rel="stylesheet" href="/admin/static/admin.css">
<link rel="stylesheet" href="/admin/static/admin-theme.css">
<link rel="stylesheet" href="/admin/static/vendor/animate.min.css">
<link rel="stylesheet" href="/admin/static/vendor/icons/bootstrap-icons.min.css">
<link rel="stylesheet" href="/admin/static/vendor/open-props.min.css">
%(extra)s
</head><body class="embed">
%(body)s
%(tail)s
<script src="/admin/static/admin.js" defer></script>
</body></html>""" % {'title': title, 'body': body, 'csrf': csrf(), 'extra': extra_head, 'tail': tail}

    shell = body if full else ('<button class="mobile-menu-btn" id="mobileMenuBtn" aria-label="打开菜单">☰</button>'
                               '<div class="shell">%s<div class="main">%s</div></div>'
                               % (sidebar(active), body))
    return """<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="csrf" content="%(csrf)s">
<title>%(title)s · 后台</title>
%(preload)s
<link rel="stylesheet" href="/admin/static/admin.css">
<link rel="stylesheet" href="/admin/static/admin-theme.css">
<link rel="stylesheet" href="/admin/static/vendor/animate.min.css">
<link rel="stylesheet" href="/admin/static/vendor/icons/bootstrap-icons.min.css">
<link rel="stylesheet" href="/admin/static/vendor/open-props.min.css">
%(extra)s
</head><body class="%(cls)s">
%(body)s
%(tail)s
<script src="/admin/static/admin.js" defer></script>
</body></html>""" % {'title': title, 'body': shell, 'csrf': csrf(), 'preload': preload,
                      'cls': 'full-layout' if full else '', 'extra': extra_head, 'tail': tail}


def flash_block(flash):
    if not flash:
        return ''
    cls = 'ok' if flash[:2] == 'OK' else 'warn'
    text = flash[2:] if flash[:2] in ('OK', 'ER') else flash
    return '<div class="flash %s">%s</div>' % (cls, html.escape(text))


# ---------------------------------------------------------------- 登录

def render_login(error='', username=''):
    err = '<div class="err">%s</div>' % html.escape(error) if error else ''
    body = """<div class="login-wrap">
  <form class="login-card" method="post" action="/admin/login">
    <div class="logo"><i></i><i></i><i></i></div>
    <h1>层 · 后台</h1>
    <p class="sub">输入账户进入</p>
    %(err)s
    <input type="text" name="username" value="%(user)s" placeholder="用户名" autofocus autocomplete="username" required>
    <input type="password" name="password" placeholder="密码" autocomplete="current-password" required>
    <button type="submit">进入</button>
  </form>
</div>""" % {'err': err, 'user': html.escape(username or '')}
    return page_shell('登录', body, full=True)


# ---------------------------------------------------------------- 仪表盘

SYS_JS = """
(function () {
  function gauge(id, name) {
    var c = echarts.init(document.getElementById(id));
    c.setOption({
      series: [{ type: 'gauge', startAngle: 210, endAngle: -30, min: 0, max: 100,
        radius: '95%',
        progress: { show: true, width: 9, itemStyle: { color: '#2f5fe0' } },
        axisLine: { lineStyle: { width: 9, color: [[1, '#eef1f6']] } },
        axisTick: { show: false }, splitLine: { show: false }, axisLabel: { show: false },
        pointer: { show: false }, anchor: { show: false },
        detail: { valueAnimation: true, offsetCenter: [0, 0], fontSize: 15,
                  formatter: function (v) { return v + '%'; }, color: '#11151b' },
        title: { offsetCenter: [0, '62%'], fontSize: 11, color: '#78828f' },
        data: [{ value: 0, name: name }]
      }]
    });
    return c;
  }

  var gCpu = gauge('gCpu', 'CPU');
  var gMem = gauge('gMem', '内存');
  var gDisk = gauge('gDisk', '磁盘');

  var net = echarts.init(document.getElementById('netChart'));
  var times = [], upData = [], downData = [];
  net.setOption({
    grid: { left: 52, right: 12, top: 30, bottom: 22 },
    legend: { top: 0, left: 'center', itemWidth: 10, itemHeight: 3, textStyle: { fontSize: 10, color: '#78828f' } },
    tooltip: { trigger: 'axis' },
    xAxis: { type: 'category', boundaryGap: false, data: times,
             axisLine: { lineStyle: { color: '#e3e9f2' } }, axisLabel: { color: '#78828f', fontSize: 10 } },
    yAxis: { type: 'value',
             axisLine: { show: false }, splitLine: { lineStyle: { color: '#f0f3f8' } }, axisLabel: { color: '#78828f', fontSize: 10 } },
    series: [
      { name: '下行', type: 'line', smooth: true, showSymbol: false, data: downData,
        lineStyle: { width: 2, color: '#2f5fe0' }, areaStyle: { color: 'rgba(47,95,224,0.12)' } },
      { name: '上行', type: 'line', smooth: true, showSymbol: false, data: upData,
        lineStyle: { width: 2, color: '#16a34a' }, areaStyle: { color: 'rgba(22,163,74,0.10)' } }
    ]
  });

  var last = null;
  function speed(bps) {
    if (bps >= 1048576) return (bps / 1048576).toFixed(1) + ' MB/s';
    if (bps >= 1024) return (bps / 1024).toFixed(1) + ' KB/s';
    return bps.toFixed(0) + ' B/s';
  }
  function el(id) { return document.getElementById(id); }

  function poll() {
    fetch('/admin/api/sys').then(function (r) { return r.json(); }).then(function (d) {
      if (!d || !d.cpu) return;
      var now = Date.now();
      var upBps = 0, downBps = 0;
      if (last && d.cpu.total > last.cpu.total) {
        var dt = (now - last.t) / 1000;
        var busy = (d.cpu.total - last.cpu.total) - (d.cpu.idle - last.cpu.idle);
        var pct = Math.max(0, Math.min(100, Math.round(100 * busy / (d.cpu.total - last.cpu.total))));
        gCpu.setOption({ series: [{ data: [{ value: pct, name: 'CPU' }] }] });
        upBps = Math.max(0, d.net.tx - last.net.tx) / dt;
        downBps = Math.max(0, d.net.rx - last.net.rx) / dt;
      }
      last = { t: now, cpu: d.cpu, net: d.net };

      var memPct = d.mem_total ? Math.round(100 * (d.mem_total - d.mem_avail) / d.mem_total) : 0;
      gMem.setOption({ series: [{ data: [{ value: memPct, name: '内存' }] }] });
      var diskPct = d.disk_total ? Math.round(100 * (d.disk_total - d.disk_free) / d.disk_total) : 0;
      gDisk.setOption({ series: [{ data: [{ value: diskPct, name: '磁盘' }] }] });

      el('netUp').textContent = speed(upBps);
      el('netDown').textContent = speed(downBps);
      el('sysLoad').textContent = '负载 ' + d.load.toFixed(2) +
        ' · 已运行 ' + Math.round(d.uptime / 3600) + ' 小时';
      el('netTotal').textContent = '开机以来 ↑' + (d.net.tx / 1073741824).toFixed(2) +
        ' GB · ↓' + (d.net.rx / 1073741824).toFixed(2) + ' GB';

      var t = new Date();
      times.push(('0' + t.getMinutes()).slice(-2) + ':' + ('0' + t.getSeconds()).slice(-2));
      upData.push(Math.round(upBps / 1024));
      downData.push(Math.round(downBps / 1024));
      if (times.length > 60) { times.shift(); upData.shift(); downData.shift(); }
      net.setOption({ xAxis: { data: times }, series: [{ data: downData }, { data: upData }] });
    }).catch(function () {});
  }
  poll();
  setInterval(poll, 2000);

  function pollOnline() {
    fetch('/api/online').then(function (r) { return r.json(); }).then(function (d) {
      if (d && el('sysOnline')) el('sysOnline').textContent = '当前在线 ' + d.online + ' 人';
    }).catch(function () {});
  }
  pollOnline();
  setInterval(pollOnline, 10000);

  window.addEventListener('resize', function () { net.resize(); });
})();
"""


def render_dashboard(flash=''):
    posts = list_posts()
    stats = site_stats()
    drafts = [p for p in posts if p['draft']]
    words = sum(p['words'] for p in posts)

    rows = []
    for p in posts[:5]:
        state = '<span class="tag draft">草稿</span>' if p['draft'] else '<span class="tag live">已发布</span>'
        rows.append("""<li class="mini-row">
  <a href="/admin/edit?f=%(slug)s">%(title)s</a>
  <span class="mini-meta">%(date)s %(state)s</span>
</li>""" % {'slug': html.escape(p['slug']), 'title': html.escape(p['title']),
           'date': html.escape(p['date'][:10]), 'state': state})

    body = """<header class="page-head">
  <div><h1>仪表盘</h1><p>站点现在这个样子。</p></div>
  <a class="btn primary" href="/admin/edit">＋ 写文章</a>
</header>
<div class="page-body">
  %(flash)s
  <div class="stat-row five">
    <a class="stat-card" href="/admin/posts"><div class="sc-top"><i class="bi bi-journal-text"></i></div><b>%(n_posts)s</b><span>篇文章 →</span></a>
    <a class="stat-card" href="/admin/posts?state=draft"><div class="sc-top"><i class="bi bi-pencil"></i></div><b>%(n_drafts)s</b><span>篇草稿 →</span></a>
    <div class="stat-card"><div class="sc-top"><i class="bi bi-fonts"></i></div><b>%(words)s</b><span>总字数</span></div>
    <a class="stat-card" href="/admin/visits"><div class="sc-top"><i class="bi bi-people"></i></div><b>%(n_visits)s</b><span>次访问 →</span></a>
    <a class="stat-card" href="/admin/likes"><div class="sc-top"><i class="bi bi-heart-fill"></i></div><b>%(n_likes)s</b><span>次点赞 →</span></a>
  </div>

  <section class="panel">
    <div class="panel-head"><h2>服务器状态</h2><span class="muted" id="sysOnline"></span><span class="muted" id="sysLoad">采集中…</span></div>
    <div class="chart-row">
      <div id="gCpu" class="chart-box"></div>
      <div id="gMem" class="chart-box"></div>
      <div id="gDisk" class="chart-box"></div>
      <div id="netChart" class="chart-box-lg"></div>
      <div class="net-box">
        <div class="net-line up">↑ <b id="netUp">—</b></div>
        <div class="net-line down">↓ <b id="netDown">—</b></div>
        <div class="net-total muted" id="netTotal">—</div>
      </div>
    </div>
  </section>

  <section class="panel">
    <div class="panel-head"><h2>最近更新</h2><a class="link" href="/admin/posts">全部文章 →</a></div>
    <ul class="mini-list">%(rows)s</ul>
  </section>
</div><script src="/admin/static/vendor/echarts.min.js"></script><script>%(sys_js)s</script>""" % {
        'flash': flash_block(flash),
        'n_posts': len(posts), 'n_drafts': len(drafts), 'words': words,
        'n_visits': stats['visits'],
        'n_likes': like_stats()['total'],
        'rows': ''.join(rows) or '<li class="mini-row empty">还没有文章</li>',
        'sys_js': SYS_JS,
    }
    return page_shell('仪表盘', body, active='dash')



# ---------------------------------------------------------------- 文章列表

def render_list(flash='', q='', state=''):
    posts = list_posts(q, state)
    total = len(list_posts())
    drag_on = not (q or state)
    rows = []
    for p in posts:
        tag = '<span class="tag draft">草稿</span>' if p['draft'] else '<span class="tag live">已发布</span>'
        htag = '<span class="tag draft">已隐藏</span>' if p['hidden'] else ''
        ptag = '<span class="tag live">置顶</span>' if p.get('pinned') else ''
        tags = ''.join('<span class="tag">#%s</span>' % html.escape(t) for t in p['tags'][:4])
        rows.append("""<li class="post%(drag)s" data-slug="%(slug)s" draggable="true">
  <label class="pick"><input type="checkbox" class="pick-box" value="%(slug)s"></label>
  <div class="post-main">
    <a class="post-title" href="/admin/edit?f=%(slug)s">%(title)s</a>
    <div class="post-meta"><span>%(date)s</span><span>%(words)s 字</span><span>%(views)s 次阅读</span>%(tag)s%(ptag)s%(htags)s%(tags)s</div>
  </div>
  <div class="post-acts">
    <a class="btn tiny" href="/admin/edit?f=%(slug)s">编辑</a>
    <a class="btn tiny ghost" href="/posts/%(slug)s/" target="_blank">查看</a>
    <form method="post" action="/admin/post-pin">
      <input type="hidden" name="slug" value="%(slug)s">
      <input type="hidden" name="csrf" value="%(csrf)s">
      <button class="btn tiny" type="submit">%(pbtn)s</button>
    </form>
    <form method="post" action="/admin/post-hidden">
      <input type="hidden" name="slug" value="%(slug)s">
      <input type="hidden" name="csrf" value="%(csrf)s">
      <button class="btn tiny" type="submit">%(hbtn)s</button>
    </form>
    <form method="post" action="/admin/delete" onsubmit="return confirm('删除《%(title_js)s》？')">
      <input type="hidden" name="slug" value="%(slug)s">
      <input type="hidden" name="csrf" value="%(csrf)s">
      <button class="btn tiny danger" type="submit">删除</button>
    </form>
  </div>
</li>""" % {
            'slug': html.escape(p['slug']), 'title': html.escape(p['title']),
            'title_js': p['title'].replace("'", "\\'").replace('"', ''),
            'date': html.escape(p['date'][:16].replace('T', ' ')),
            'words': p['words'], 'views': p.get('views', 0),
            'tag': tag, 'htags': htag, 'tags': tags, 'csrf': csrf(),
            'hbtn': '显示' if p['hidden'] else '隐藏',
            'pbtn': '取消置顶' if p.get('pinned') else '置顶',
            'ptag': ptag,
            'drag': ' draggable' if drag_on else '',
        })

    drag_on = not (q or state)
    if q or state:
        count_txt = '筛选出 %d 篇 / 共 %d 篇 · 拖动已禁用' % (len(posts), total)
    else:
        count_txt = '共 %d 篇 · 拖动卡片可调整顺序' % total

    body = """<header class="page-head">
  <div><h1>文章</h1><p>%(count)s</p></div>
  <a class="btn primary" href="/admin/edit">＋ 新建</a>
</header>
<div class="page-body">
  %(flash)s
  <form class="toolbar" method="get" action="/admin/posts">
    <input type="search" name="q" value="%(q)s" placeholder="搜标题、摘要、标签…">
    <select name="state">
      <option value="">全部状态</option>
      <option value="live"%(sel_live)s>已发布</option>
      <option value="draft"%(sel_draft)s>草稿</option>
    </select>
    <button class="btn" type="submit">筛选</button>
    %(reset)s
  </form>
  <div class="batch-bar" id="batchBar" hidden>
    <span id="batchCount">已选 0 篇</span>
    <button class="btn tiny" type="button" data-batch="publish">发布</button>
    <button class="btn tiny ghost" type="button" data-batch="draft">转草稿</button>
    <button class="btn tiny danger" type="button" data-batch="delete">删除</button>
    <button class="btn tiny ghost" type="button" id="batchClear">取消选择</button>
  </div>
  <ul class="posts" data-drag="posts">%(rows)s</ul>
  %(empty)s
</div>""" % {
        'count': count_txt, 'flash': flash_block(flash), 'q': html.escape(q),
        'sel_live': ' selected' if state == 'live' else '',
        'sel_draft': ' selected' if state == 'draft' else '',
        'reset': '<a class="btn tiny ghost" href="/admin/posts">清空</a>' if (q or state) else '',
        'rows': ''.join(rows),
        'empty': '<p class="empty">没有匹配的文章</p>' if posts == [] else '',
    }
    return page_shell('文章', body, active='posts')

def render_media(flash=''):
    items = list_media()
    cards = []
    for m in items:
        if m['src'] == 'upload':
            src_tag = '<span class="tag live">文章图片</span>'
            copy_btn = ('<button class="btn tiny" type="button" data-copy="%s">复制路径</button>'
                        % html.escape(m['url']))
            del_form = """<form method="post" action="/admin/media-delete" onsubmit="return confirm('删除这张图片？')">
        <input type="hidden" name="rel" value="%(rel)s">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <button class="btn tiny danger" type="submit">删除</button>
      </form>""" % {'rel': html.escape(m['rel']), 'csrf': csrf()}
        else:
            src_tag = '<span class="tag">站点图片</span>'
            copy_btn = ''
            del_form = ''
        thumb = html.escape(m['url']) if m['url'] else 'data:image/gif;base64,R0lGODlhAQABAAAAACw='
        cards.append("""<figure class="media-card">
  <div class="media-thumb"><img src="%(thumb)s" alt="" loading="lazy"></div>
  <figcaption>
    <div class="media-name" title="%(name)s">%(name)s</div>
    <div class="media-meta">%(size)s %(tag)s</div>
    <div class="media-actions">%(copy)s%(del)s</div>
  </figcaption>
</figure>""" % {'thumb': thumb, 'name': html.escape(m['name']),
               'size': human_size(m['size']), 'tag': src_tag,
               'copy': copy_btn, 'del': del_form})

    n_upload = sum(1 for m in items if m['src'] == 'upload')
    n_site = len(items) - n_upload
    body = """<header class="page-head">
  <div><h1>媒体库</h1><p>文章图片 %(nu)d 张 · 站点图片 %(ns)d 张</p></div>
  <label class="btn primary" for="mediaInput">＋ 上传图片</label>
  <input type="file" id="mediaInput" accept="image/*" multiple hidden>
</header>
<div class="page-body">
  %(flash)s
  <div class="media-grid" id="mediaGrid">%(cards)s</div>
  %(empty)s
  <p class="hint" id="uploadHint"></p>
  <p class="hint">站点图片来自 Hugo 源目录（assets / static），仅供查看，删除请改源码后重新发布。</p>
</div>""" % {'flash': flash_block(flash), 'cards': ''.join(cards),
             'nu': n_upload, 'ns': n_site,
             'empty': '<p class="empty">还没有图片。写文章时也可以直接上传。</p>' if not items else ''}
    return page_shell('媒体库', body, active='media')


# ---------------------------------------------------------------- 站点资料

def render_profile(flash=''):
    site = load_site()
    avatar = site.get('avatar') or ''
    avatar_box = ('<img src="%s" alt="头像">' % html.escape(avatar)) if avatar else '<span class="ph">无头像</span>'

    body = """<header class="page-head">
  <div><h1>站点资料</h1><p>显示在页脚和关于页的署名信息</p></div>
</header>
<div class="page-body">
  %(flash)s
  <form class="form-card" method="post" action="/admin/profile-save">
    <input type="hidden" name="csrf" value="%(csrf)s">

    <div class="field">
      <label>署名</label>
      <input name="author" value="%(author)s" placeholder="留空则不显示">
      <p class="tip">会出现在页脚的「层 · 由 XXX 维护」位置。</p>
    </div>

    <div class="field">
      <label>一句话简介</label>
      <input name="bio" value="%(bio)s" placeholder="例如：记录代码与生活">
      <p class="tip">显示在关于页顶部。</p>
    </div>

    <div class="field">
      <label>头像</label>
      <div class="avatar-row">
        <div class="avatar-preview" id="avatarPreview">%(avatar_box)s</div>
        <div class="avatar-btns">
          <label class="btn tiny" for="avatarInput">上传头像</label>
          <input type="file" id="avatarInput" accept="image/*" hidden>
          %(clear_btn)s
          <p class="tip">建议正方形，小于 3MB，png / jpg / webp。</p>
        </div>
      </div>
      <input type="hidden" name="avatar" id="avatarField" value="%(avatar)s">
    </div>

    <div class="form-actions">
      <button class="btn primary" type="submit">保存资料</button>
      <a class="btn ghost" href="/admin/">返回</a>
    </div>
  </form>
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'author': html.escape(site.get('author') or ''),
        'bio': html.escape(site.get('bio') or ''),
        'avatar': html.escape(avatar),
        'avatar_box': avatar_box,
        'clear_btn': '<button class="btn tiny ghost" type="submit" name="clear_avatar" value="1">清除</button>' if avatar else '',
    }
    return page_shell('站点资料', body, active='profile')


# ---------------------------------------------------------------- 站点设置

def render_settings(flash=''):
    site = load_site()
    body = """<header class="page-head">
  <div><h1>站点设置</h1><p>保存后自动同步到站点</p></div>
</header>
<div class="page-body">
  %(flash)s
  <form class="form-card" method="post" action="/admin/settings-save">
    <input type="hidden" name="csrf" value="%(csrf)s">

    <div class="field">
      <label>站点标题 <em>必填</em></label>
      <input name="title" value="%(title)s" required>
      <p class="tip">显示在导航栏和浏览器标签上。</p>
    </div>

    <div class="field">
      <label>副标题</label>
      <input name="subtitle" value="%(subtitle)s">
      <p class="tip">导航栏标题右侧的小字，全大写更好看。</p>
    </div>

    <div class="field">
      <label>站点描述</label>
      <textarea name="description" rows="2">%(description)s</textarea>
      <p class="tip">首页大标题下方的那句话，也用于 SEO。</p>
    </div>

    <div class="field">
      <label>首页大标题</label>
      <input name="hero_title" value="%(hero_title)s" placeholder="从内核到浏览器，一层一层拆开看。">
      <p class="tip">首页最上面那句最大的字，留空则用默认文案。</p>
    </div>

    <div class="field">
      <label>页脚文字</label>
      <input name="footer" value="%(footer)s">
      <p class="tip">页面最底部左侧那行。</p>
    </div>

    <div class="form-actions">
      <button class="btn primary" type="submit">保存设置</button>
      <a class="btn ghost" href="/admin/">返回</a>
    </div>
  </form>

  <form class="form-card" method="post" action="/admin/announcement-save">
    <h3 class="card-title">公告条</h3>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <label class="check"><input type="checkbox" name="announcement_on" value="1" %(aon)s> 在前台顶部显示公告条</label>
    <div class="field">
      <label>公告内容</label>
      <input name="announcement" value="%(announcement)s" maxlength="80" placeholder="例如：博客已支持留言板，欢迎灌水">
      <p class="tip">80 字以内，保存后前台立即显示；访客关闭后同一条内容不再弹出。</p>
    </div>
    <div class="form-actions">
      <button class="btn primary" type="submit">保存公告</button>
    </div>
  </form>

  <form class="form-card" method="post" action="/admin/password">
    <h3 class="card-title">修改管理员密码</h3>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <div class="field">
      <label>当前密码</label>
      <input type="password" name="old" autocomplete="current-password" required>
    </div>
    <div class="field-row">
      <div class="field">
        <label>新密码</label>
        <input type="password" name="new" minlength="8" autocomplete="new-password" required>
      </div>
      <div class="field">
        <label>再输一次</label>
        <input type="password" name="confirm" minlength="8" autocomplete="new-password" required>
      </div>
    </div>
    <p class="tip">至少 8 位。改完当前会话继续有效，下次登录用新密码。</p>
    <div class="form-actions">
      <button class="btn primary" type="submit">更新密码</button>
    </div>
  </form>
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'title': html.escape(site.get('title') or ''),
        'subtitle': html.escape(site.get('subtitle') or ''),
        'hero_title': html.escape(site.get('hero_title') or ''),
        'description': html.escape(site.get('description') or ''),
        'footer': html.escape(site.get('footer') or ''),
        'aon': 'checked' if site.get('announcement_on') == '1' else '',
        'announcement': html.escape(site.get('announcement') or ''),
    }
    return page_shell('站点设置', body, active='settings')






# ---------------------------------------------------------------- 桌面

DESK_APPS = [
    ('dash', '仪表盘', '/admin/dashboard?embed=1', 'dash'),
    ('posts', '文章', '/admin/posts?embed=1', 'doc'),
    ('media', '媒体库', '/admin/media?embed=1', 'image'),
    ('pan', '网盘', '/admin/pan?embed=1', 'cloud'),
    ('likes', '点赞记录', '/admin/likes?embed=1', 'heart'),
    ('messages', '留言板', '/admin/messages?embed=1', 'chat'),
    ('changelog', '更新日志', '/admin/changelog?embed=1', 'tag'),
    ('profile', '站点资料', '/admin/profile?embed=1', 'user'),
    ('settings', '站点设置', '/admin/settings?embed=1', 'gear'),
    ('logs', '操作日志', '/admin/logs?embed=1', 'clock'),
]


def render_desktop(flash=''):
    icons = []
    menu = []
    for key, label, url, ic in DESK_APPS:
        icons.append("""<button class="dicon" data-app="%(key)s" data-title="%(label)s" data-url="%(url)s">
  %(svg)s<span>%(label)s</span>
</button>""" % {'key': key, 'label': label, 'url': url, 'svg': icon(ic, 'dicon-svg')})
        menu.append("""<button class="sm-app" data-app="%(key)s" data-title="%(label)s" data-url="%(url)s">
  %(svg)s<span>%(label)s</span>
</button>""" % {'key': key, 'label': label, 'url': url, 'svg': icon(ic, 'sm-svg')})

    sync = load_sync()
    if sync.get('ok') is True:
        sync_cls, sync_txt = 'ok', '已同步 ' + (sync.get('at') or '')
    elif sync.get('ok') is False:
        sync_cls, sync_txt = 'fail', '同步失败'
    else:
        sync_cls, sync_txt = '', '尚未生成'

    return """<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>层 · 后台</title>
<link rel="stylesheet" href="/admin/static/admin.css">
<link rel="stylesheet" href="/admin/static/desktop.css">
</head>
<body class="desktop">

<div class="desk-wall" aria-hidden="true">
  <span class="orb o1"></span><span class="orb o2"></span><span class="orb o3"></span>
</div>

<div class="desk-top">
  <div class="desk-brand">
    <span class="desk-logo"><i></i><i></i><i></i></span>
    <div><b>层</b><small>管理后台</small></div>
  </div>
  <div class="desk-sync %(sync_cls)s"><i></i>%(sync_txt)s</div>
</div>

<div class="desk-icons">%(icons)s</div>

<div class="win-layer" id="winLayer"></div>

<div class="taskbar">
  <button class="tb-start" id="btnStart" type="button"><span class="tb-logo"><i></i><i></i><i></i></span>开始</button>
  <div class="tb-tasks" id="tbTasks"></div>
  <div class="tb-right">
    <a class="tb-link" href="/" target="_blank" rel="noopener" title="看站点">↗</a>
    <div class="tb-clock" id="clock"></div>
  </div>
</div>

<div class="startmenu" id="startMenu" hidden>
  <div class="sm-head">所有程序</div>
  <div class="sm-grid">%(menu)s</div>
  <div class="sm-foot">
    <form method="post" action="/admin/sync" class="sm-sync">
      <input type="hidden" name="csrf" value="%(csrf)s">
      <button type="submit">重新生成站点</button>
    </form>
    <a href="/admin/logout">退出登录</a>
  </div>
</div>

<div class="toast" id="toast" hidden></div>

<script src="/admin/static/desktop.js" defer></script>
</body></html>""" % {
        'icons': ''.join(icons),
        'menu': ''.join(menu),
        'sync_cls': sync_cls,
        'sync_txt': html.escape(sync_txt),
        'csrf': csrf(),
    }


# ---------------------------------------------------------------- 标签管理

def list_tags():
    counter = {}
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT tags FROM posts")
            for r in cur.fetchall():
                for t in split_csv(r['tags']):
                    counter[t] = counter.get(t, 0) + 1
    finally:
        conn.close()
    return sorted(counter.items(), key=lambda x: (-x[1], x[0]))


def rewrite_tags(fn):
    """遍历全部文章，用 fn(tag_list) 改标签"""
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, tags FROM posts")
            rows = cur.fetchall()
            for r in rows:
                old = split_csv(r['tags'])
                new = fn(old)
                if new != old:
                    cur.execute("UPDATE posts SET tags=%s WHERE id=%s", (','.join(new), r['id']))
    finally:
        conn.close()


def render_tags(flash=''):
    tags = list_tags()
    rows = []
    for name, n in tags:
        rows.append("""<li class="tag-row">
  <span class="tag-name">#%(name)s</span>
  <span class="tag-count">%(n)s 篇</span>
  <form class="tag-rename" method="post" action="/admin/tag-rename">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="old" value="%(name)s">
    <input name="new" placeholder="新名字" value="">
    <button class="btn tiny" type="submit">改名</button>
  </form>
  <form method="post" action="/admin/tag-delete" onsubmit="return confirm('从所有文章里移除 #%(name)s？')">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="name" value="%(name)s">
    <button class="btn tiny danger" type="submit">删除</button>
  </form>
</li>""" % {'name': html.escape(name), 'n': n, 'csrf': csrf()})

    body = """<header class="page-head">
  <div><h1>标签</h1><p>共 %(total)s 个标签，改名或删除会同步到所有文章</p></div>
</header>
<div class="page-body">
  %(flash)s
  <ul class="tag-list">%(rows)s</ul>
  %(empty)s
</div>""" % {
        'total': len(tags), 'flash': flash_block(flash), 'rows': ''.join(rows),
        'empty': '<p class="empty">还没有标签。写文章时在「标签」里填就能生成。</p>' if not tags else '',
    }
    return page_shell('标签', body, active='tags')


# ---------------------------------------------------------------- IP 归属地

def is_private_ip(ip):
    return (ip in ('127.0.0.1', '::1', 'localhost')
            or ip.startswith('192.168.')
            or ip.startswith('10.')
            or ip.startswith('172.16.') or ip.startswith('172.17.') or ip.startswith('172.18.')
            or ip.startswith('172.19.') or ip.startswith('172.2') or ip.startswith('172.30.')
            or ip.startswith('172.31.'))


def ip_location(ip):
    """返回省份（国外返回国家）。带数据库缓存，每个 IP 只查一次外网。"""
    if not ip or is_private_ip(ip):
        return '局域网', ''

    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT country, region, city FROM ip_cache WHERE ip=%s", (ip,))
                row = cur.fetchone()
                if row:
                    return (row['region'] or row['country'] or '未知'), (row['city'] or '')
        finally:
            conn.close()
    except Exception:
        pass

    country = region = city = ''
    try:
        url = ('http://ip-api.com/json/%s?lang=zh-CN&fields=status,country,regionName,city' % ip)
        with urlopen(url, timeout=4) as resp:
            d = json.loads(resp.read().decode('utf-8'))
        if d.get('status') == 'success':
            country = d.get('country') or ''
            region = d.get('regionName') or ''
            city = d.get('city') or ''
    except Exception:
        pass

    if country or region:
        try:
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO ip_cache (ip, country, region, city) VALUES (%s,%s,%s,%s) "
                                "ON DUPLICATE KEY UPDATE country=VALUES(country), region=VALUES(region), "
                                "city=VALUES(city), updated=NOW()", (ip, country[:64], region[:64], city[:64]))
            finally:
                conn.close()
        except Exception:
            pass

    return (region or country or '未知'), city


# ---------------------------------------------------------------- 备份

def list_backups():
    items = []
    if not os.path.isdir(BACKUP_DIR):
        return items
    for name in os.listdir(BACKUP_DIR):
        if not name.endswith('.sql.gz'):
            continue
        path = os.path.join(BACKUP_DIR, name)
        try:
            size = os.path.getsize(path)
            mtime = datetime.fromtimestamp(os.path.getmtime(path))
            items.append({
                'name': name,
                'size': human_size(size),
                'time': mtime.strftime('%Y-%m-%d %H:%M'),
                'stamp': int(os.path.getmtime(path)),
            })
        except OSError:
            continue
    items.sort(key=lambda x: -x['stamp'])
    return items


def render_backup(flash=''):
    items = list_backups()
    rows = []
    for b in items:
        rows.append("""<li class="log-row">
  <span class="mono">%(name)s</span>
  <span class="muted">%(size)s</span>
  <span class="muted">%(time)s</span>
  <form method="post" action="/admin/backup-delete" onsubmit="return confirm('删除备份 %(name)s？')">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="name" value="%(name)s">
    <button class="btn tiny danger" type="submit">删除</button>
  </form>
</li>""" % {'name': html.escape(b['name']), 'size': b['size'], 'time': b['time'], 'csrf': csrf()})

    body = """<header class="page-head">
  <div><h1>自动备份</h1><p>每周一凌晨自动执行，新备份生成后删除上一周的那份</p></div>
  <form method="post" action="/admin/backup-run">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <button class="btn primary" type="submit">立即备份</button>
  </form>
</header>
<div class="page-body">
  %(flash)s

  <div class="info-card glass-panel">
    <h3>规则</h3>
    <ul class="rule-list">
      <li><b>时间</b>每周一 03:00（由 systemd timer 触发，关机错过会开机补跑）</li>
      <li><b>内容</b>整个数据库（文章、项目、设置、日志、访客记录）</li>
      <li><b>保留</b>只留最近一份，生成新的同时删除 7 天前的旧备份</li>
      <li><b>位置</b><span class="mono">%(dir)s</span></li>
    </ul>
  </div>

  <div class="stat-row">
    <div class="stat-card"><b>%(n)s</b><span>备份份数</span></div>
    <div class="stat-card"><b>%(size)s</b><span>占用空间</span></div>
  </div>

  <ul class="log-list">%(rows)s</ul>
  %(empty)s
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'dir': BACKUP_DIR,
        'n': len(items),
        'size': (items[0]['size'] if items else '0 B'),
        'rows': ''.join(rows),
        'empty': '<p class="empty">还没有备份，点右上角「立即备份」生成一份。</p>' if not items else '',
    }
    return page_shell('自动备份', body, active='backup')


# ---------------------------------------------------------------- 项目

def list_projects():
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id,slug,name,status,description,body,stack,note,url,demo,sort,shots "
                            "FROM projects ORDER BY sort ASC, id ASC")
                for r in cur.fetchall():
                    out.append({
                        'id': r['id'], 'name': r['name'], 'status': r['status'] or '',
                        'desc': r['description'] or '', 'stack': r['stack'] or '',
                        'note': r['note'] or '', 'url': r['url'] or '',
                        'slug': r['slug'] or '', 'body': r['body'] or '',
                        'shots': r['shots'] or '',
                        'demo': r['demo'] or '',
                        'sort': r['sort'] or 0,
                    })
        finally:
            conn.close()
    except Exception:
        pass
    return out


def render_projects(flash=''):
    items = list_projects()
    cards = []
    for i, p in enumerate(items):
        tags = ''.join('<span class="tag">%s</span>' % html.escape(t.strip())
                       for t in re.split(r'[·,]', p['stack']) if t.strip())[:400]
        if p['url']:
            link = ('<a class="btn tiny ghost" href="%s" target="_blank" rel="noopener">GitHub ↗</a>'
                    % html.escape(p['url']))
        else:
            link = '<span class="tag draft">未填链接</span>'
        cards.append("""<li class="release proj-item" data-id="%(id)d" draggable="true">
  <div class="release-row">
    <div class="release-main">
      <div class="release-top">
        <span class="ver">%(status)s</span>
        <span class="muted">排序 %(sort)s</span>
      </div>
      <h3>%(name)s</h3>
      <p class="proj-desc">%(desc)s</p>
      <div class="ctype-row">%(tags)s</div>
    </div>
    <div class="release-actions">
      %(link)s
      <button class="btn tiny" type="button" data-toggle="p%(i)d">编辑</button>
      <form method="post" action="/admin/project-delete" onsubmit="return confirm('删除「%(name)s」？')">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="id" value="%(id)s">
        <button class="btn tiny danger" type="submit">删除</button>
      </form>
    </div>
  </div>

  <form class="release-edit" id="p%(i)d" method="post" action="/admin/project-save" hidden>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="id" value="%(id)s">
    <div class="edit-row">
      <label class="grow">名称<input name="name" value="%(name)s" required></label>
      <label>状态<input name="status" value="%(status)s" placeholder="运行中"></label>
      <label>排序<input name="sort" value="%(sort)s" placeholder="0"></label>
    </div>
    <div class="edit-row">
      <label class="grow">网址名（slug）<input name="slug" value="%(slug)s" placeholder="grade-system"></label>
      <label class="grow">演示地址<input name="demo" value="%(demo)s" placeholder="https://"></label>
    </div>
    <div class="edit-row">
      <label class="grow">技术栈<input name="stack" value="%(stack)s" placeholder="Java · MySQL · Nginx"></label>
      <label class="grow">GitHub 链接<input name="url" value="%(url)s" placeholder="https://github.com/用户名/仓库"></label>
    </div>
    <label class="block">一句话简介（列表卡片显示）</label>
    <textarea name="desc" rows="2" class="mono-area">%(desc)s</textarea>
    <label class="block">正文（详情页，支持 Markdown）</label>
    <textarea name="body" rows="10" class="mono-area">%(body)s</textarea>
    <label class="block">项目成果展示（每行一个图片地址，显示在详情页末尾）</label>
    <textarea name="shots" rows="3" class="mono-area" placeholder="/uploads/202610/xxx.jpg">%(shots)s</textarea>
    <div class="edit-actions">
      <button class="btn primary tiny" type="submit">保存</button>
      <button class="btn tiny ghost" type="button" data-toggle="p%(i)d">取消</button>
    </div>
  </form>
</li>""" % {
            'i': i, 'id': p['id'], 'name': html.escape(p['name']),
            'status': html.escape(p['status']), 'sort': p['sort'],
            'desc': html.escape(p['desc']), 'stack': html.escape(p['stack']),
            'note': html.escape(p['note']), 'url': html.escape(p['url']),
            'slug': html.escape(p['slug']), 'body': html.escape(p['body']),
            'shots': html.escape(p.get('shots') or ''),
            'demo': html.escape(p['demo']),
            'tags': tags, 'link': link, 'csrf': csrf(),
        })

    body = """<header class="page-head">
  <div><h1>项目</h1><p>共 %(n)s 个，前台 /projects/ 会按排序展示</p></div>
  <button class="btn primary" type="button" data-toggle="pnew">＋ 新建</button>
</header>
<div class="page-body">
  %(flash)s

  <form class="release-edit new-form" id="pnew" method="post" action="/admin/project-save" hidden>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="id" value="">
    <div class="edit-row">
      <label class="grow">名称<input name="name" placeholder="项目名" required></label>
      <label>状态<input name="status" placeholder="运行中"></label>
      <label>排序<input name="sort" placeholder="0"></label>
    </div>
    <div class="edit-row">
      <label class="grow">网址名（slug）<input name="slug" placeholder="grade-system"></label>
      <label class="grow">演示地址<input name="demo" placeholder="https://"></label>
    </div>
    <div class="edit-row">
      <label class="grow">技术栈<input name="stack" placeholder="Java · MySQL · Nginx"></label>
      <label class="grow">GitHub 链接<input name="url" placeholder="https://github.com/用户名/仓库"></label>
    </div>
    <label class="block">一句话简介</label>
    <textarea name="desc" rows="2" class="mono-area"></textarea>
    <label class="block">正文（支持 Markdown）</label>
    <textarea name="body" rows="10" class="mono-area"></textarea>
    <div class="edit-actions">
      <button class="btn primary tiny" type="submit">创建</button>
      <button class="btn tiny ghost" type="button" data-toggle="pnew">取消</button>
    </div>
  </form>

  <ul class="release-list" data-drag="projects">%(cards)s</ul>
  %(empty)s
</div>""" % {
        'n': len(items), 'flash': flash_block(flash), 'csrf': csrf(),
        'cards': ''.join(cards),
        'empty': '<p class="empty">还没有项目，点右上角新建。</p>' if not items else '',
    }
    return page_shell('项目', body, active='projects')


# ---------------------------------------------------------------- 统计



def visit_regions(limit=10):
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT region, COUNT(*) c FROM visits "
                            "WHERE region<>'' GROUP BY region ORDER BY c DESC LIMIT %s",
                            (int(limit),))
                out = cur.fetchall()
        finally:
            conn.close()
    except Exception:
        pass
    return out


def render_visits(flash='', f=''):
    stats = visit_stats()
    regs = visit_regions()
    if regs:
        chips = ''.join('<span class="tag">%s <b>%d</b></span>' % (html.escape(r['region'] or '未知'), r['c'])
                        for r in regs)
        region_html = ('<div class="tagcloud-box"><div class="card-title">省份分布</div>'
                       '<div class="ctype-row">%s</div></div>' % chips)
    else:
        region_html = ''
    rows = []
    for v in read_visits(1000, f):
        ref = v['referer'] or ''
        if ref:
            ref = ref.replace('https://', '').replace('http://', '')[:42]
        else:
            ref = '直接访问'
        rows.append("""<tr>
  <td class="mono">%(time)s</td>
  <td class="mono ip">%(ip)s</td>
  <td class="region">%(region)s</td>
  <td class="ellip">%(path)s</td>
  <td class="ellip muted">%(ref)s</td>
  <td class="muted">%(dev)s</td>
</tr>""" % {
            'time': html.escape(v['time']), 'ip': html.escape(v['ip']),
            'region': html.escape(v['region']),
            'path': html.escape(v['path']), 'ref': html.escape(ref),
            'dev': html.escape(v['device']),
        })

    body = """<header class="page-head">
  <div><h1>访客记录</h1><p>最近 1000 条，同 IP 同页面 5 分钟内只记一次</p></div>
  <form method="post" action="/admin/visits-clear" onsubmit="return confirm('清空全部访客记录？')">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <button class="btn ghost danger" type="submit">清空记录</button>
  </form>
</header>
<div class="page-body">
  %(flash)s

  <div class="stat-row">
    <div class="stat-card"><b>%(today)s</b><span>今日访问</span></div>
    <div class="stat-card"><b>%(uv)s</b><span>今日独立 IP</span></div>
    <div class="stat-card"><b>%(week)s</b><span>近 7 天</span></div>
    <div class="stat-card"><b>%(total)s</b><span>累计</span></div>
  </div>

  <form class="toolbar" method="get" action="/admin/visits">
    <input type="search" name="f" value="%(f)s" placeholder="按路径筛选，例如 /posts/">
    <button class="btn" type="submit">筛选</button>
    %(reset)s
  </form>

  %(regions)s

  <div class="log-wrap">
    <table class="log-table">
      <thead><tr><th>时间</th><th>IP</th><th>归属地</th><th>页面</th><th>来源</th><th>设备</th></tr></thead>
      <tbody>%(rows)s</tbody>
    </table>
    %(empty)s
  </div>
  <p class="hint">记录保留 30 天，超过自动清理。</p>
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'today': stats['today'], 'uv': stats['uv'],
        'week': stats['week'], 'total': stats['total'],
        'f': html.escape(f),
        'reset': '<a class="btn tiny ghost" href="/admin/visits">清空</a>' if f else '',
        'regions': region_html,
        'rows': ''.join(rows),
        'empty': '<p class="empty">还没有访客记录。有人访问站点后这里就会有数据。</p>' if not rows else '',
    }
    return page_shell('访客记录', body, active='visits')


# ---------------------------------------------------------------- 操作日志页

def render_logs(flash='', action=''):
    records = read_audit(1000)
    if action:
        records = [r for r in records if r.get('action') == action]

    rows = []
    for r in records:
        label = ACTION_LABELS.get(r.get('action'), r.get('action'))
        ok = r.get('ok', True)
        rows.append("""<tr>
  <td class="mono">%(time)s</td>
  <td><span class="op %(cls)s">%(label)s</span></td>
  <td class="ellip">%(target)s</td>
  <td class="ellip muted">%(detail)s</td>
  <td class="mono muted">%(ip)s</td>
</tr>""" % {
            'time': html.escape(r.get('time') or ''),
            'cls': 'ok' if ok else 'fail',
            'label': html.escape(label),
            'target': html.escape(r.get('target') or '—'),
            'detail': html.escape(r.get('detail') or ''),
            'ip': html.escape(r.get('ip') or ''),
        })

    chips = ['<a class="chip%s" href="/admin/logs">全部</a>' % ('' if action else ' on')]
    for key, label in (('login', '登录'), ('save', '保存'), ('delete', '删除'),
                       ('publish', '发布'), ('upload', '上传'), ('settings', '设置')):
        chips.append('<a class="chip%s" href="/admin/logs?a=%s">%s</a>'
                     % (' on' if action == key else '', key, label))

    body = """<header class="page-head">
  <div><h1>操作日志</h1><p>最近 1000 条，倒序</p></div>
  <div class="head-acts">
    <a class="btn ghost" href="/admin/logs-export">导出 CSV</a>
    <form method="post" action="/admin/logs-clear" onsubmit="return confirm('清空全部日志？')">
      <input type="hidden" name="csrf" value="%(csrf)s">
      <button class="btn ghost danger" type="submit">清空日志</button>
    </form>
  </div>
</header>
<div class="page-body">
  %(flash)s
  <div class="chips-row">%(chips)s</div>
  <div class="log-wrap">
    <table class="log-table">
      <thead><tr><th>时间</th><th>操作</th><th>对象</th><th>详情</th><th>来源</th></tr></thead>
      <tbody>%(rows)s</tbody>
    </table>
    %(empty)s
  </div>
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'chips': ''.join(chips), 'rows': ''.join(rows),
        'empty': '<p class="empty">还没有记录。</p>' if not records else '',
    }
    return page_shell('操作日志', body, active='logs')


# ---------------------------------------------------------------- 更新日志页

def render_changelog(flash=''):
    entries = load_changelog()
    items = []
    for i, e in enumerate(entries):
        changes = e.get('changes') or []
        types = {}
        for c in changes:
            types[c.get('type')] = types.get(c.get('type'), 0) + 1
        badges = ''.join('<span class="ctype %s">%s %d</span>' % (t, t, types[t])
                         for t in ('feat', 'fix', 'improve', 'remove') if t in types)
        text = '\n'.join('%s %s' % (c.get('type', 'feat'), c.get('text', '')) for c in changes)

        items.append("""<li class="release">
  <div class="release-row">
    <div class="release-main">
      <div class="release-top">
        <span class="ver">%(ver)s</span>
        <time>%(date)s</time>
        <span class="muted">%(n)s 项</span>
      </div>
      <h3>%(title)s</h3>
      <div class="ctype-row">%(badges)s</div>
    </div>
    <div class="release-actions">
      <button class="btn tiny" type="button" data-toggle="e%(i)d">编辑</button>
      <form method="post" action="/admin/changelog-delete" onsubmit="return confirm('删除版本 %(ver)s？')">
        <input type="hidden" name="i" value="%(i)d">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <button class="btn tiny danger" type="submit">删除</button>
      </form>
    </div>
  </div>

  <form class="release-edit" id="e%(i)d" method="post" action="/admin/changelog-save" hidden>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="i" value="%(i)d">
    <div class="edit-row">
      <label>版本<input name="version" value="%(ver)s" required></label>
      <label>日期<input name="date" value="%(date)s"></label>
      <label class="grow">标题<input name="title" value="%(title)s"></label>
    </div>
    <label class="block">内容（一行一条，开头写 feat / fix / improve / remove）</label>
    <textarea name="changes" rows="5" class="mono-area">%(text)s</textarea>
    <div class="edit-actions">
      <button class="btn primary tiny" type="submit">保存</button>
      <button class="btn tiny ghost" type="button" data-toggle="e%(i)d">取消</button>
    </div>
  </form>
</li>""" % {
            'ver': html.escape(e.get('version') or ''),
            'date': html.escape(e.get('date') or ''),
            'n': len(changes),
            'title': html.escape(e.get('title') or ''),
            'badges': badges,
            'text': html.escape(text),
            'i': i,
            'csrf': csrf(),
        })

    body = """<header class="page-head">
  <div><h1>更新日志</h1><p>下面是数据库里的记录，点「编辑」直接改，保存即同步</p></div>
  <a class="btn primary" href="/admin/changelog-edit">＋ 新版本</a>
</header>
<div class="page-body">
  %(flash)s
  <ul class="release-list">%(items)s</ul>
  %(empty)s
</div>""" % {
        'flash': flash_block(flash), 'items': ''.join(items),
        'empty': '<p class="empty">还没有版本记录，点右上角加一条。</p>' if not entries else '',
    }
    return page_shell('更新日志', body, active='changelog')


def render_changelog_edit(idx=None):
    entries = load_changelog()
    data = {'version': '', 'date': datetime.now().strftime('%Y-%m-%d'), 'title': '', 'changes': []}

    if idx is not None:
        try:
            i = int(idx)
        except ValueError:
            i = -1
        if 0 <= i < len(entries):
            data = entries[i]

    text = '\n'.join(('%s %s' % (c.get('type', 'feat'), c.get('text', '')))
                     for c in (data.get('changes') or []))

    body = """<header class="page-head">
  <div><h1>%(heading)s</h1><p>每条变更一行，前面写类型：feat / fix / improve / remove</p></div>
</header>
<div class="page-body">
  <form class="form-card" method="post" action="/admin/changelog-save">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="i" value="%(idx)s">

    <div class="field-row">
      <div class="field">
        <label>版本号 <em>必填</em></label>
        <input name="version" value="%(version)s" placeholder="1.4.0" required>
      </div>
      <div class="field">
        <label>日期</label>
        <input name="date" value="%(date)s" placeholder="2026-10-30">
      </div>
    </div>

    <div class="field">
      <label>这个版本叫什么</label>
      <input name="title" value="%(title)s" placeholder="后台与更新日志">
    </div>

    <div class="field">
      <label>变更内容</label>
      <textarea name="changes" rows="8" class="mono-area" placeholder="feat 后台加了操作日志
fix 修复移动端侧栏溢出
improve 文章列表加载更快">%(text)s</textarea>
      <p class="tip">每行一条；不写类型就默认算 feat（新增）。</p>
    </div>

    <div class="form-actions">
      <button class="btn primary" type="submit">保存版本</button>
      <a class="btn ghost" href="/admin/changelog">返回</a>
    </div>
  </form>
</div>""" % {
        'heading': '编辑版本' if idx not in (None, '') else '新建版本',
        'csrf': csrf(),
        'idx': '' if idx in (None, '') else html.escape(str(idx)),
        'version': html.escape(str(data.get('version') or '')),
        'date': html.escape(str(data.get('date') or '')),
        'title': html.escape(str(data.get('title') or '')),
        'text': html.escape(text),
    }
    return page_shell('更新日志', body, active='changelog')


# ---------------------------------------------------------------- 编辑器

def render_editor(slug=''):
    data = {'title': '', 'date': datetime.now().strftime('%Y-%m-%dT%H:%M:%S+08:00'),
            'draft': True, 'tags': [], 'categories': [], 'series': [], 'description': ''}
    body_text = ''
    is_new = True

    if slug:
        s = safe_slug(slug)
        if not s:
            return None
        post = get_post(s)
        if post:
            for k in ('title', 'date', 'draft', 'tags', 'categories', 'series', 'description'):
                if k in post:
                    data[k] = post[k]
            body_text = post['body']
            is_new = False

    def joined(v):
        return ', '.join(v) if isinstance(v, list) else str(v or '')

    body = """<header class="topbar">
  <div class="brand">
    <a class="ghost" href="/admin/posts">← 返回</a>
    <b>%(heading)s</b>
  </div>
  <div class="top-actions">
    <span class="save-state" id="saveState"></span>
    <button class="primary" type="button" id="btnSave">保存 %(sc)s</button>
  </div>
</header>

<form class="editor" id="postForm" method="post" action="/admin/save">
  <input type="hidden" name="csrf" value="%(csrf)s">
  <input type="hidden" name="slug" value="%(slug)s">
  <input type="hidden" name="body" id="bodyField">

  <section class="meta-pane">
    <input class="title-input" name="title" value="%(title)s" placeholder="标题" required>
    <div class="fields">
      <label>日期<input name="date" value="%(date)s"></label>
      <label>分类<input name="categories" value="%(categories)s" placeholder="用逗号分隔"></label>
      <label>标签<input name="tags" value="%(tags)s" placeholder="Hugo, Nginx"></label>
      <label>系列<input name="series" value="%(series)s" placeholder="可不填"></label>
    </div>
    <label class="full">描述（搜索结果里显示）<input name="description" value="%(description)s"></label>
    <label class="check"><input type="checkbox" name="draft" value="1" %(draft)s> 存为草稿（不发布）</label>

    <div class="field cover-field">
      <label>封面图</label>
      <div class="cover-row">
        <div class="cover-preview" id="coverPreview">%(cover_box)s</div>
        <div class="cover-btns">
          <label class="btn tiny" for="coverInput">上传封面</label>
          <button class="btn tiny ghost" type="button" id="coverClear">清除</button>
          <p class="tip">建议 1200×630 横图；显示在列表缩略图与文章顶部。</p>
        </div>
      </div>
      <input type="hidden" name="cover" id="coverField" value="%(cover)s">
      <input type="file" id="coverInput" accept="image/*" hidden>
    </div>
  </section>

  <section class="split">
    <div class="pane">
      <div class="pane-head">
        <span>Markdown</span>
        <span class="tools">
          <button type="button" data-wrap="**">粗体</button>
          <button type="button" data-wrap="`">代码</button>
          <button type="button" data-link="1">链接</button>
          <button type="button" id="btnUpload">图片</button>
        </span>
      </div>
      <textarea id="src" spellcheck="false">%(body)s</textarea>
    </div>
    <div class="pane preview-pane">
      <div class="pane-head"><span>预览</span><span class="muted" id="pvState">站点样式</span></div>
      <iframe id="preview" title="预览"></iframe>
    </div>
  </section>
  <input type="file" id="fileInput" accept="image/*" hidden>
</form>""" % {
        'heading': '新建文章' if is_new else '编辑文章',
        'sc': '<kbd>Ctrl</kbd>+<kbd>S</kbd>',
        'csrf': csrf(),
        'slug': html.escape(slug if slug else ''),
        'title': html.escape(str(data.get('title') or '')),
        'date': html.escape(str(data.get('date') or '')),
        'categories': html.escape(joined(data.get('categories'))),
        'tags': html.escape(joined(data.get('tags'))),
        'series': html.escape(joined(data.get('series'))),
        'description': html.escape(str(data.get('description') or '')),
        'draft': 'checked' if data.get('draft') else '',
        'cover': html.escape(str(data.get('cover') or '')),
        'cover_box': ('<img src="%s" alt="封面">' % html.escape(str(data.get('cover'))))
                     if data.get('cover') else '<span class="ph">无封面</span>',
        'body': html.escape(body_text),
    }
    return page_shell('编辑', body, full=True).replace(
        '</head>', '<script src="https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js" defer></script></head>')


# ---------------------------------------------------------------- 网盘

def ensure_pan_table():
    """启动时建表（幂等），失败不影响后台其他功能"""
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE messages MODIFY content VARCHAR(500) NOT NULL DEFAULT ''")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN sort INT NOT NULL DEFAULT 0")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN hidden TINYINT NOT NULL DEFAULT 0")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("""CREATE TABLE IF NOT EXISTS users (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        username VARCHAR(40) NOT NULL UNIQUE,
                        password_hash VARCHAR(128) NOT NULL,
                        salt VARCHAR(64) NOT NULL,
                        role VARCHAR(20) NOT NULL DEFAULT 'readonly',
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
                cur.execute("SELECT COUNT(*) c FROM users")
                if cur.fetchone()['c'] == 0:
                    # 初始账户密码从环境变量读取，仓库中不放明文密码
                    # 首次部署：BOKE_ROOT_PASS=... BOKE_READONLY_PASS=... python3 admin.py
                    for uname, env, role in (('root', 'BOKE_ROOT_PASS', 'admin'),
                                             ('jjb', 'BOKE_READONLY_PASS', 'readonly')):
                        pwd = os.environ.get(env) or ''
                        if len(pwd) < 3:
                            continue
                        usalt = os.urandom(16).hex()
                        cur.execute("INSERT INTO users (username, password_hash, salt, role) VALUES (%s,%s,%s,%s)",
                                    (uname, hash_pwd(pwd, usalt), usalt, role))
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("""CREATE TABLE IF NOT EXISTS online (
                        ip VARCHAR(64) NOT NULL PRIMARY KEY,
                        last_seen DATETIME NOT NULL
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN pinned TINYINT NOT NULL DEFAULT 0")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE projects ADD COLUMN shots TEXT NULL")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN cover VARCHAR(255) NOT NULL DEFAULT ''")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN deleted TINYINT NOT NULL DEFAULT 0")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN deleted_at DATETIME NULL DEFAULT NULL")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE messages ADD COLUMN region VARCHAR(64) NOT NULL DEFAULT ''")
        except Exception:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE posts ADD COLUMN likes INT NOT NULL DEFAULT 0")
        except Exception:
            pass  # 列已存在
        finally:
            pass
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS post_likes (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        slug VARCHAR(160) NOT NULL DEFAULT '',
                        ip VARCHAR(64) NOT NULL DEFAULT '',
                        ua VARCHAR(300) NOT NULL DEFAULT '',
                        ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        KEY idx_slug (slug),
                        KEY idx_ts (ts)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS views_log (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        slug VARCHAR(160) NOT NULL DEFAULT '',
                        ip VARCHAR(64) NOT NULL DEFAULT '',
                        ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        KEY idx_slug_ip (slug, ip),
                        KEY idx_ts (ts)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS messages (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        name VARCHAR(60) NOT NULL DEFAULT '',
                        content VARCHAR(1000) NOT NULL DEFAULT '',
                        ip VARCHAR(64) NOT NULL DEFAULT '',
                        ua VARCHAR(300) NOT NULL DEFAULT '',
                        is_public TINYINT NOT NULL DEFAULT 1,
                        ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        KEY idx_ts (ts)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS pan_files (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        name VARCHAR(255) NOT NULL,
                        orig_name VARCHAR(255) NOT NULL DEFAULT '',
                        `stored` VARCHAR(255) NOT NULL,
                        size BIGINT NOT NULL DEFAULT 0,
                        note VARCHAR(500) NOT NULL DEFAULT '',
                        is_public TINYINT NOT NULL DEFAULT 1,
                        month_limit INT NOT NULL DEFAULT 0,
                        month_key CHAR(7) NOT NULL DEFAULT '',
                        month_downloads INT NOT NULL DEFAULT 0,
                        downloads INT NOT NULL DEFAULT 0,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE KEY uk_stored (`stored`)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS pan_downloads (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        file_id INT NOT NULL,
                        file_name VARCHAR(255) NOT NULL DEFAULT '',
                        ip VARCHAR(64) NOT NULL DEFAULT '',
                        ua VARCHAR(300) NOT NULL DEFAULT '',
                        ts DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        KEY idx_file (file_id),
                        KEY idx_ts (ts)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                """)
        finally:
            conn.close()
    except Exception as e:
        print('[admin] pan table:', e)


def pan_month():
    return datetime.now().strftime('%Y-%m')


def pan_used():
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COALESCE(SUM(size),0) s FROM pan_files")
                return int(cur.fetchone()['s'] or 0)
        finally:
            conn.close()
    except Exception:
        return 0


def list_pan():
    """全部文件（后台用）。顺带处理月度计数翻月归零。"""
    out = []
    cur_m = pan_month()
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM pan_files ORDER BY id DESC")
            for r in cur.fetchall():
                if r['month_key'] != cur_m:
                    cur.execute("UPDATE pan_files SET month_key=%s, month_downloads=0 WHERE id=%s",
                                (cur_m, r['id']))
                    r['month_key'] = cur_m
                    r['month_downloads'] = 0
                out.append({
                    'id': r['id'], 'name': r['name'], 'orig_name': r['orig_name'],
                    'size': int(r['size'] or 0), 'note': r['note'] or '',
                    'is_public': bool(r['is_public']),
                    'month_limit': int(r['month_limit'] or 0),
                    'month_downloads': int(r['month_downloads'] or 0),
                    'downloads': int(r['downloads'] or 0),
                    'created': r['created_at'].strftime('%Y-%m-%d') if r['created_at'] else '',
                })
    finally:
        conn.close()
    return out


def get_pan(pid):
    conn = db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM pan_files WHERE id=%s", (int(pid),))
            return cur.fetchone()
    finally:
        conn.close()


def recent_pan_downloads(limit=100):
    """最近的文件下载记录：谁、什么时候、下了什么"""
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT ts, file_id, file_name, ip, ua FROM pan_downloads "
                            "ORDER BY id DESC LIMIT %s", (int(limit),))
                for r in cur.fetchall():
                    out.append({
                        'time': r['ts'].strftime('%m-%d %H:%M:%S'),
                        'file_id': r['file_id'],
                        'file_name': r['file_name'],
                        'ip': r['ip'],
                        'device': ua_label(r['ua']),
                    })
        finally:
            conn.close()
    except Exception:
        pass
    return out


def render_pan(flash=''):
    items = list_pan()
    used = pan_used()
    pct = int(used * 100 / PAN_QUOTA) if PAN_QUOTA else 0
    month_dl = sum(i['month_downloads'] for i in items)
    total_dl = sum(i['downloads'] for i in items)
    dl_log = recent_pan_downloads(100)
    dl_rows = ''.join("""<tr>
  <td class="mono">%(time)s</td>
  <td class="ellip">%(name)s</td>
  <td class="mono ip">%(ip)s</td>
  <td class="muted">%(dev)s</td>
</tr>""" % {'time': html.escape(d['time']), 'name': html.escape(d['file_name']),
           'ip': html.escape(d['ip']), 'dev': html.escape(d['device'])}
                    for d in dl_log)

    rows = []
    for i in items:
        vis = '<span class="tag live">公开</span>' if i['is_public'] else '<span class="tag draft">隐藏</span>'
        limit = '不限' if not i['month_limit'] else '%d 次' % i['month_limit']
        if i['month_limit'] and i['month_downloads'] >= i['month_limit']:
            month_cell = '<span class="tag draft">已达上限</span>'
        else:
            month_cell = '%d 次' % i['month_downloads']
        rows.append("""<li class="release pan-item" data-id="%(id)d" data-created="%(created)s" data-size="%(size_b)d" data-dl="%(dl)d" data-name="%(name)s">
  <label class="pick"><input type="checkbox" class="pan-pick-box" value="%(id)d"></label>
  <div class="release-row">
    <div class="release-main">
      <div class="release-top">
        <span class="pan-name">%(name)s</span>
        <span class="muted">%(size)s</span>
        <span>%(vis)s</span>
      </div>
      <div class="pan-note">%(note)s</div>
      <div class="pan-note muted">每月上限 %(limit)s · 本月 %(month)s · 历史下载 %(total)d 次 · %(created)s</div>
    </div>
    <div class="release-actions">
      <button class="btn tiny" type="button" data-copy-abs="/admin/api/pan/download?id=%(id)d">复制链接</button>
      <button class="btn tiny" type="button" data-toggle="pf%(id)d">编辑</button>
      <form method="post" action="/admin/pan-delete" onsubmit="return confirm('删除「%(name_js)s」？文件会一起删掉。')">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="id" value="%(id)d">
        <button class="btn tiny danger" type="submit">删除</button>
      </form>
    </div>
  </div>

  <form class="release-edit" id="pf%(id)d" method="post" action="/admin/pan-save" hidden>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <input type="hidden" name="id" value="%(id)d">
    <div class="edit-row">
      <label class="grow">显示名<input name="name" value="%(name)s" required></label>
      <label>每月下载上限<input name="month_limit" value="%(month_limit)d" placeholder="0 = 不限"></label>
    </div>
    <label class="block">描述（前台列表显示）</label>
    <textarea name="note" rows="2" class="mono-area">%(note)s</textarea>
    <label class="check"><input type="checkbox" name="is_public" value="1" %(pub)s> 在前台 /pan/ 列表公开显示</label>
    <div class="edit-actions">
      <button class="btn primary tiny" type="submit">保存</button>
      <button class="btn tiny ghost" type="button" data-toggle="pf%(id)d">取消</button>
    </div>
  </form>
</li>""" % {
            'id': i['id'], 'name': html.escape(i['name']),
            'name_js': i['name'].replace("'", "\\'").replace('"', ''),
            'size': human_size(i['size']), 'note': html.escape(i['note']),
            'vis': vis, 'limit': limit, 'month': month_cell,
            'total': i['downloads'], 'created': html.escape(i['created']),
            'month_limit': i['month_limit'],
            'pub': 'checked' if i['is_public'] else '',
            'csrf': csrf(),
            'size_b': i['size'], 'dl': i['downloads'],
        })

    body = """<header class="page-head">
  <div><h1>网盘</h1><p>文件走带计数的接口下载，支持按月限制下载次数</p></div>
  <a class="btn ghost" href="/pan/" target="_blank">前台页面 ↗</a>
</header>
<div class="page-body">
  %(flash)s

  <div class="stat-row four">
    <div class="stat-card"><b>%(n)d</b><span>个文件</span></div>
    <div class="stat-card"><b>%(used)s</b><span>已用 / 12GB</span></div>
    <div class="stat-card"><b>%(month_dl)d</b><span>本月下载</span></div>
    <div class="stat-card"><b>%(total_dl)d</b><span>历史下载</span></div>
  </div>

  <div class="panel">
    <div class="panel-head"><h2>空间用量</h2><span class="muted">%(used)s / 12GB · 已用 %(pct)d%%</span></div>
    <div class="quota-donut%(warn)s">
      <svg viewBox="0 0 120 120">
        <circle class="qd-bg" cx="60" cy="60" r="48"></circle>
        <circle class="qd-val" cx="60" cy="60" r="48" style="stroke-dasharray:301.6;stroke-dashoffset:%(dash).1f"></circle>
      </svg>
      <div class="qd-txt"><b>%(pct)d%%</b><span>已用</span></div>
      <div class="qd-legend">
        <span><i class="dot-used"></i>已用 %(used)s</span>
        <span><i class="dot-free"></i>剩余 %(free)s</span>
      </div>
    </div>
  </div>

  <form class="form-card" id="panUploadForm" method="post" action="/admin/pan-upload" enctype="multipart/form-data">
    <h3 class="card-title">上传文件</h3>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <div class="field">
      <label>文件 <em>必选</em></label>
      <input type="file" name="file" required>
    </div>
    <div class="field-row">
      <div class="field">
        <label>显示名</label>
        <input name="name" placeholder="留空则用原文件名">
      </div>
      <div class="field">
        <label>每月下载上限</label>
        <input name="month_limit" placeholder="0 = 不限">
      </div>
    </div>
    <div class="field">
      <label>描述</label>
      <input name="note" placeholder="前台列表里显示的一句话说明">
    </div>
    <div class="form-actions">
      <button class="btn primary" type="submit">上传</button>
    </div>
    <p class="hint" id="panUploadHint"></p>
  </form>

  <div class="pan-toolbar">
    <label class="pick"><input type="checkbox" id="panPickAll"> <span class="muted">全选</span></label>
    <select id="panSort">
      <option value="new">最新上传</option>
      <option value="size">体积最大</option>
      <option value="dl">下载最多</option>
      <option value="name">名称 A-Z</option>
    </select>
    <button class="btn tiny danger" id="panBatchDel" hidden>删除选中</button>
    <span class="muted" id="panPageInfo"></span>
    <span class="pan-flex"></span>
    <button class="btn tiny ghost" id="panPrev">上一页</button>
    <button class="btn tiny ghost" id="panNext">下一页</button>
  </div>

  <ul class="release-list" id="panList">%(rows)s</ul>
  %(empty)s

  <div class="panel">
    <div class="panel-head"><h2>最近下载记录</h2><span class="muted">最近 %(dln)d 条</span></div>
    <div class="log-wrap">
      <table class="log-table">
        <thead><tr><th>时间</th><th>文件</th><th>IP</th><th>设备</th></tr></thead>
        <tbody>%(dl_rows)s</tbody>
      </table>
      %(dl_empty)s
    </div>
  </div>
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'n': len(items), 'used': human_size(used),
        'month_dl': month_dl, 'total_dl': total_dl,
        'pct': pct, 'warn': ' quota-warn' if pct >= 85 else '',
        'dash': 301.6 * (1 - min(pct, 100) / 100.0),
        'free': human_size(max(0, PAN_QUOTA - used)),
        'rows': ''.join(rows),
        'empty': '<p class="empty">还没有文件，用上面的表单上传第一个。</p>' if not items else '',
        'dln': len(dl_log),
        'dl_rows': dl_rows,
        'dl_empty': '<p class="empty">还没有下载记录，有人下载后这里就会显示。</p>' if not dl_log else '',
    }
    return page_shell('网盘', body, active='pan')


class _StreamBuf:
    """带缓冲的流读取器：支持跨界找分隔符，不全量驻留内存。
    注意用 read1()（有多少读多少），不能用 read()——后者会凑满长度才返回，
    请求体小于缓冲区时会一直阻塞到连接超时。"""

    def __init__(self, rfile):
        self.rfile = rfile
        self.buf = b''

    def read(self, n=65536):
        if self.buf:
            d, self.buf = self.buf, b''
            return d
        return self.rfile.read1(n)

    def readline(self, max_len=262144):
        while b'\n' not in self.buf:
            chunk = self.rfile.read1(65536)
            if not chunk:
                break
            self.buf += chunk
            if len(self.buf) > max_len:
                break
        i = self.buf.find(b'\n')
        if i == -1:
            line, self.buf = self.buf, b''
        else:
            line, self.buf = self.buf[:i + 1], self.buf[i + 1:]
        return line


# ---------------------------------------------------------------- 回收站

def list_trash():
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT slug, title, deleted_at FROM posts
                               WHERE deleted=1 ORDER BY deleted_at DESC""")
                for r in cur.fetchall():
                    days = 30
                    if r['deleted_at']:
                        left = 30 - (datetime.now() - r['deleted_at']).days
                        days = max(0, left)
                    out.append({
                        'slug': r['slug'], 'title': r['title'],
                        'time': r['deleted_at'].strftime('%Y-%m-%d %H:%M') if r['deleted_at'] else '',
                        'days': days,
                    })
        finally:
            conn.close()
    except Exception:
        pass
    return out


def purge_trash(days=30):
    """清掉回收站里超过 days 天的文件"""
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""DELETE FROM posts
                               WHERE deleted=1 AND deleted_at < NOW() - INTERVAL %s DAY""",
                            (int(days),))
                return cur.rowcount
        finally:
            conn.close()
    except Exception:
        return 0


def render_trash(flash=''):
    purge_trash(30)
    items = list_trash()

    rows = ''.join("""<li class="release trash-item">
  <div class="release-row">
    <div class="release-main">
      <div class="release-top">
        <span class="pan-name">%(title)s</span>
        <span class="muted mono">%(slug)s</span>
      </div>
      <div class="pan-note muted">%(time)s 删除 · 剩 %(days)d 天自动清理</div>
    </div>
    <div class="release-actions">
      <form method="post" action="/admin/trash-restore">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="slug" value="%(slug)s">
        <button class="btn tiny" type="submit">恢复</button>
      </form>
      <form method="post" action="/admin/trash-delete" onsubmit="return confirm('彻底删除「%(title)s」？不可恢复！')">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="slug" value="%(slug)s">
        <button class="btn tiny danger" type="submit">彻底删除</button>
      </form>
    </div>
  </div>
</li>""" % {
            'title': html.escape(t['title']), 'slug': html.escape(t['slug']),
            'time': html.escape(t['time']), 'days': t['days'], 'csrf': csrf(),
        } for t in items)

    body = """<header class="page-head">
  <div><h1>回收站</h1><p>删除的文章在这里保留 30 天，到期自动清理</p></div>
  <form method="post" action="/admin/trash-clear" onsubmit="return confirm('清空回收站？所有文章将彻底删除！')">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <button class="btn ghost danger" type="submit">清空回收站</button>
  </form>
</header>
<div class="page-body">
  %(flash)s
  <ul class="release-list">%(rows)s</ul>
  %(empty)s
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'rows': rows,
        'empty': '<p class="empty">回收站是空的，删除的文章会先出现在这里。</p>' if not items else '',
    }
    return page_shell('回收站', body, active='trash')


# ---------------------------------------------------------------- 账户管理

def list_users():
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, username, role, created_at FROM users ORDER BY role DESC, id ASC")
                for r in cur.fetchall():
                    out.append({'id': r['id'], 'username': r['username'], 'role': r['role'],
                                'time': r['created_at'].strftime('%Y-%m-%d') if r['created_at'] else ''})
        finally:
            conn.close()
    except Exception:
        pass
    return out


def render_accounts(flash=''):
    users = list_users()
    me = getattr(_ctx, 'uid', 0)

    rows = ''.join("""<li class="release account-item">
  <div class="release-row">
    <div class="release-main">
      <div class="release-top">
        <span class="pan-name">%(name)s</span>
        <span class="tag %(role_cls)s">%(role_label)s</span>
        %(special)s
      </div>
      <div class="pan-note muted">创建于 %(time)s</div>
    </div>
    <div class="release-actions account-acts">
      <form method="post" action="/admin/accounts-reset" data-name="%(name)s">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="id" value="%(id)d">
        <input type="hidden" name="password" value="">
        <button class="btn tiny" type="submit" onclick="return changePw(this)">更改密码</button>
      </form>
      %(del)s
    </div>
  </div>
</li>""" % {
            'id': u['id'], 'name': html.escape(u['username']),
            'role_label': '管理员' if u['role'] == 'admin' else '只读',
            'role_cls': 'live' if u['role'] == 'admin' else 'draft',
            'special': '<span class="tag">初始账户</span>' if u['username'] == 'root'
                       else ('<span class="tag">当前登录</span>' if u['id'] == me else ''),
            'time': html.escape(u['time']), 'csrf': csrf(),
            'del': ('<span class="tag">不可删除</span>' if u['username'] == 'root'
                    else ('<span class="tag">不可删除</span>' if u['id'] == me else
                          """<form method="post" action="/admin/accounts-delete" onsubmit="return confirm('删除账户 %(name)s？')">
            <input type="hidden" name="csrf" value="%(csrf)s">
            <input type="hidden" name="id" value="%(id)d">
            <button class="btn tiny danger" type="submit">删除</button>
          </form>""" % {'name': html.escape(u['username']), 'csrf': csrf(), 'id': u['id']})),
        } for u in users)

    body = """<header class="page-head">
  <div><h1>账户管理</h1><p>管理员可修改内容，只读账户仅可查看。root 为初始账户，不可删除</p></div>
</header>
<div class="page-body">
  %(flash)s

  <form class="form-card" method="post" action="/admin/accounts-add">
    <h3 class="card-title">新增账户</h3>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <div class="fields">
      <div class="field">
        <label>用户名</label>
        <input name="username" maxlength="20" required placeholder="2-20 位，字母数字_-">
      </div>
      <div class="field">
        <label>密码</label>
        <input name="password" maxlength="64" required placeholder="至少 3 位">
      </div>
      <div class="field">
        <label>角色</label>
        <select name="role">
          <option value="readonly">只读（仅查看）</option>
          <option value="admin">管理员（可修改）</option>
        </select>
      </div>
    </div>
    <div class="form-actions">
      <button class="btn primary" type="submit">＋ 添加账户</button>
    </div>
  </form>

  <ul class="release-list">%(rows)s</ul>
  %(empty)s
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'rows': rows,
        'empty': '<p class="empty">还没有账户。</p>' if not users else '',
    }
    return page_shell('账户管理', body, active='accounts')


# ---------------------------------------------------------------- 点赞记录

def like_stats():
    out = {'today': 0, 'total': 0}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) c FROM post_likes WHERE DATE(ts)=CURDATE()")
                out['today'] = cur.fetchone()['c']
                cur.execute("SELECT COUNT(*) c FROM post_likes")
                out['total'] = cur.fetchone()['c']
        finally:
            conn.close()
    except Exception:
        pass
    return out


def top_liked(n=5):
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT l.slug, COUNT(*) c, MAX(p.title) title
                               FROM post_likes l LEFT JOIN posts p ON p.slug = l.slug
                               GROUP BY l.slug ORDER BY c DESC LIMIT %s""", (int(n),))
                out = cur.fetchall()
        finally:
            conn.close()
    except Exception:
        pass
    return out


def read_likes(limit=200):
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""SELECT l.ts, l.slug, l.ip, l.ua, p.title
                               FROM post_likes l LEFT JOIN posts p ON p.slug = l.slug
                               ORDER BY l.id DESC LIMIT %s""", (int(limit),))
                for r in cur.fetchall():
                    out.append({
                        'time': r['ts'].strftime('%m-%d %H:%M:%S'),
                        'slug': r['slug'],
                        'title': r['title'] or r['slug'],
                        'ip': r['ip'],
                        'device': ua_label(r['ua']),
                    })
        finally:
            conn.close()
    except Exception:
        pass
    return out


def render_likes(flash=''):
    stats = like_stats()
    tops = top_liked(5)
    records = read_likes(200)

    top_rows = ''.join("""<li class="log-row">
  <span>%s</span>
  <span class="muted">%d 次</span>
</li>""" % (html.escape(t['title'] or t['slug']), t['c']) for t in tops)

    rows = ''.join("""<tr>
  <td class="mono">%(time)s</td>
  <td class="ellip">%(title)s</td>
  <td class="mono ip">%(ip)s</td>
  <td class="muted">%(dev)s</td>
</tr>""" % {'time': html.escape(r['time']), 'title': html.escape(r['title']),
           'ip': html.escape(r['ip']), 'dev': html.escape(r['device'])}
                  for r in records)

    body = """<header class="page-head">
  <div><h1>点赞记录</h1><p>每一条点赞都会留下痕迹，最近 200 条</p></div>
  <form method="post" action="/admin/likes-clear" onsubmit="return confirm('清空全部点赞记录？文章上的点赞数不受影响')">
    <input type="hidden" name="csrf" value="%(csrf)s">
    <button class="btn ghost danger" type="submit">清空记录</button>
  </form>
</header>
<div class="page-body">
  %(flash)s

  <div class="stat-row">
    <div class="stat-card"><b>%(today)d</b><span>今日点赞</span></div>
    <div class="stat-card"><b>%(total)d</b><span>累计点赞</span></div>
    <div class="stat-card"><b>%(articles)d</b><span>被赞文章数</span></div>
  </div>

  <div class="panel">
    <div class="panel-head"><h2>点赞排行</h2></div>
    <div id="topChart" class="chart-box-lg"></div>
    %(top_chart_fallback)s
  </div>

  <div class="log-wrap">
    <table class="log-table">
      <thead><tr><th>时间</th><th>文章</th><th>IP</th><th>设备</th></tr></thead>
      <tbody>%(rows)s</tbody>
    </table>
    %(empty)s
  </div>
</div>""" % {
        'flash': flash_block(flash), 'csrf': csrf(),
        'today': stats['today'], 'total': stats['total'],
        'articles': len(tops),
        'tops': top_rows or '<li class="log-row muted">还没有点赞</li>',
        'rows': rows,
        'top_chart_fallback': '' if tops else '<p class="empty">还没有点赞数据</p>',
        'empty': '<p class="empty">还没有点赞记录，有人点赞后这里就会显示。</p>' if not records else '',
    }
    likes_chart_js = LIKES_CHART_JS.replace(
        '__TOP__', json.dumps([{'name': t['title'] or t['slug'], 'value': t['c']} for t in tops],
                              ensure_ascii=False).replace('</', '<\\/'))
    return page_shell('点赞记录', body, active='likes',
                      extra_head='<script src="/admin/static/vendor/echarts.min.js"></script>',
                      tail='<script>' + likes_chart_js + '</script>')


# ---------------------------------------------------------------- 服务器状态

def sysinfo_snapshot():
    """采集服务器实时指标（Linux /proc）"""
    cpu = {'total': 0, 'idle': 0}
    with io.open('/proc/stat') as f:
        for line in f:
            if line.startswith('cpu '):
                vals = [int(x) for x in line.split()[1:8]]
                cpu['total'] = sum(vals)
                cpu['idle'] = vals[3] + (vals[4] if len(vals) > 4 else 0)
                break
    mem = {}
    with io.open('/proc/meminfo') as f:
        for line in f:
            k, _, v = line.partition(':')
            parts = v.split()
            if parts:
                try:
                    mem[k.strip()] = int(parts[0])
                except ValueError:
                    pass
    st = os.statvfs('/')
    net = {'rx': 0, 'tx': 0}
    with io.open('/proc/net/dev') as f:
        for line in f.readlines()[2:]:
            if ':' not in line:
                continue
            iface, data = line.split(':', 1)
            if iface.strip() == 'lo':
                continue
            parts = data.split()
            if len(parts) > 8:
                net['rx'] += int(parts[0])
                net['tx'] += int(parts[8])
    try:
        up = float(io.open('/proc/uptime').read().split()[0])
    except Exception:
        up = 0
    try:
        load1 = os.getloadavg()[0]
    except Exception:
        load1 = 0
    return {
        'cpu': cpu,
        'mem_total': mem.get('MemTotal', 0),
        'mem_avail': mem.get('MemAvailable', 0),
        'disk_total': st.f_blocks * st.f_frsize,
        'disk_free': st.f_bavail * st.f_frsize,
        'net': net,
        'uptime': up,
        'load': load1,
    }


# ---------------------------------------------------------------- 留言板

def list_messages(limit=200, only_public=False):
    out = []
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                sql = "SELECT id, name, content, ip, ua, region, is_public, ts FROM messages"
                if only_public:
                    sql += " WHERE is_public=1"
                sql += " ORDER BY id DESC LIMIT %s"
                cur.execute(sql, (int(limit),))
                for r in cur.fetchall():
                    out.append({
                        'id': r['id'], 'name': r['name'], 'content': r['content'],
                        'ip': r['ip'], 'device': ua_label(r['ua']),
                        'region': r['region'] or '',
                        'is_public': bool(r['is_public']),
                        'time': r['ts'].strftime('%Y-%m-%d %H:%M'),
                    })
        finally:
            conn.close()
    except Exception:
        pass
    return out


def message_stats():
    out = {'today': 0, 'total': 0}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) c FROM messages WHERE DATE(ts)=CURDATE()")
                out['today'] = cur.fetchone()['c']
                cur.execute("SELECT COUNT(*) c FROM messages")
                out['total'] = cur.fetchone()['c']
        finally:
            conn.close()
    except Exception:
        pass
    return out


def message_stats():
    out = {'today': 0, 'total': 0}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) c FROM messages WHERE DATE(ts)=CURDATE()")
                out['today'] = cur.fetchone()['c']
                cur.execute("SELECT COUNT(*) c FROM messages")
                out['total'] = cur.fetchone()['c']
        finally:
            conn.close()
    except Exception:
        pass
    return out


def message_daily(days=14):
    """近 N 天每日留言数，没留言的日子补 0"""
    counts = {}
    try:
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT DATE(ts) d, COUNT(*) c FROM messages "
                            "WHERE ts > NOW() - INTERVAL %s DAY GROUP BY DATE(ts)", (int(days),))
                for r in cur.fetchall():
                    counts[r['d']] = r['c']
        finally:
            conn.close()
    except Exception:
        pass
    out = []
    today = datetime.now().date()
    for i in range(int(days) - 1, -1, -1):
        d = today - timedelta(days=i)
        out.append({'d': d, 'c': counts.get(d, 0)})
    return out


PAN_CHART_JS = """
(function () {
  var used = __USED__, quota = __QUOTA__;
  var c = echarts.init(document.getElementById('quotaChart'));
  c.setOption({
    tooltip: { trigger: 'item', formatter: '{b}: {c} MB' },
    legend: { bottom: 0, left: 'center', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11, color: '#78828f' } },
    series: [{ type: 'pie', radius: ['55%', '75%'], center: ['50%', '44%'],
      label: { show: false },
      data: [
        { value: Math.round(used / 1048576), name: '已用',
          itemStyle: { color: used / quota > 0.85 ? '#d97b2c' : '#2f5fe0' } },
        { value: Math.max(0, Math.round((quota - used) / 1048576)), name: '剩余', itemStyle: { color: '#e3e9f2' } }
      ]
    }],
    graphic: [
      { type: 'text', left: 'center', top: '36%',
        style: { text: Math.round(used / quota * 100) + '', fontSize: 22, fontWeight: 600, fill: '#11151b' } },
      { type: 'text', left: 'center', top: '50%',
        style: { text: '空间已用', fontSize: 11, fill: '#78828f' } }
    ]
  });
  window.addEventListener('resize', function () { c.resize(); });
})();
"""

LIKES_CHART_JS = """
(function () {
  var top = __TOP__;
  if (!top.length) return;
  var c = echarts.init(document.getElementById('topChart'));
  c.setOption({
    grid: { left: 130, right: 40, top: 10, bottom: 20 },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    xAxis: { type: 'value', minInterval: 1, axisLabel: { color: '#78828f', fontSize: 10 },
             splitLine: { lineStyle: { color: '#f0f3f8' } } },
    yAxis: { type: 'category', inverse: true,
             data: top.map(function (t) { return t.name.length > 14 ? t.name.slice(0, 14) + '…' : t.name; }),
             axisLabel: { color: '#47505e', fontSize: 11 },
             axisLine: { lineStyle: { color: '#e3e9f2' } } },
    series: [{ type: 'bar', data: top.map(function (t) { return t.value; }),
               barMaxWidth: 18, itemStyle: { color: '#e0245e', borderRadius: [0, 6, 6, 0] } }]
  });
  window.addEventListener('resize', function () { c.resize(); });
})();
"""

STATS_CHART_JS = """
(function () {
  var daily = __DAILY__;
  var regions = __REGIONS__;
  var top = __TOP__;
  var axis = { axisLine: { lineStyle: { color: '#e3e9f2' } }, axisLabel: { color: '#78828f', fontSize: 10 } };

  var daily_c = echarts.init(document.getElementById('stDaily'));
  daily_c.setOption({
    grid: { left: 40, right: 12, top: 28, bottom: 24 },
    tooltip: { trigger: 'axis' },
    xAxis: Object.assign({ type: 'category', boundaryGap: false, data: daily.map(function (d) { return d[0]; }) }, axis),
    yAxis: Object.assign({ type: 'value', minInterval: 1,
      splitLine: { lineStyle: { color: '#f0f3f8' } } }, axis),
    series: [{ type: 'line', smooth: true, showSymbol: false, data: daily.map(function (d) { return d[1]; }),
               lineStyle: { width: 2.5, color: '#2f5fe0' },
               areaStyle: { color: 'rgba(47,95,224,0.10)' } }]
  });

  var region_c = echarts.init(document.getElementById('stRegion'));
  region_c.setOption({
    tooltip: { trigger: 'item', formatter: '{b}: {c} 次（{d}%）' },
    series: [{ type: 'pie', radius: ['40%', '72%'], center: ['50%', '50%'],
      label: { fontSize: 10, color: '#47505e', formatter: '{b} {c}' },
      data: regions }]
  });

  var top_c = echarts.init(document.getElementById('stTop'));
  top_c.setOption({
    grid: { left: 130, right: 40, top: 10, bottom: 20 },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    xAxis: { type: 'value', minInterval: 1, axisLabel: { color: '#78828f', fontSize: 10 },
             splitLine: { lineStyle: { color: '#f0f3f8' } } },
    yAxis: { type: 'category', inverse: true,
             data: top.map(function (t) { return t.name.length > 14 ? t.name.slice(0, 14) + '…' : t.name; }),
             axisLabel: { color: '#47505e', fontSize: 11 },
             axisLine: { lineStyle: { color: '#e3e9f2' } } },
    series: [{ type: 'bar', data: top.map(function (t) { return t.value; }),
               barMaxWidth: 18, itemStyle: { color: '#2f5fe0', borderRadius: [0, 6, 6, 0] } }]
  });

  window.addEventListener('resize', function () { daily_c.resize(); region_c.resize(); top_c.resize(); });
})();
"""

MSG_CHART_JS = """
(function () {
  var daily = __DAILY__;
  var ratio = __RATIO__;
  var axis = { axisLine: { lineStyle: { color: '#c9d2de' } }, axisLabel: { color: '#78828f', fontSize: 10 } };

  var bar = echarts.init(document.getElementById('msgBar'));
  bar.setOption({
    grid: { left: 34, right: 10, top: 26, bottom: 22 },
    tooltip: { trigger: 'axis' },
    xAxis: Object.assign({ type: 'category', data: daily.map(function (d) { return d[0]; }) }, axis),
    yAxis: Object.assign({ type: 'value', minInterval: 1 }, axis),
    series: [{ type: 'bar', data: daily.map(function (d) { return d[1]; }),
               barMaxWidth: 22, itemStyle: { color: '#2f5fe0', borderRadius: [4, 4, 0, 0] } }]
  });

  var donut = echarts.init(document.getElementById('msgDonut'));
  donut.setOption({
    tooltip: { trigger: 'item' },
    series: [{ type: 'pie', radius: ['58%', '80%'],
      label: { show: false },
      data: [{ value: ratio, name: '显示中', itemStyle: { color: '#2f5fe0' } },
             { value: 100 - ratio, name: '已隐藏', itemStyle: { color: '#e3e9f2' } }]
    }],
    graphic: [{ type: 'text', left: 'center', top: 'center',
      style: { text: ratio + '%', fontSize: 18, fontWeight: 600, fill: '#11151b' } }]
  });

  window.addEventListener('resize', function () { bar.resize(); donut.resize(); });
})();
"""


def render_messages(flash=''):
    stats = message_stats()
    items = list_messages(200)
    daily = message_daily(14)

    visible = sum(1 for m in items if m['is_public'])
    ratio = int(visible * 100 / len(items)) if items else 100

    site = load_site()
    filter_on = site.get('sensitive_filter') == '1'
    msg_on = site.get('messages_enabled', '1') == '1'
    words = site.get('sensitive_words') or ''

    msg_chart_js = (MSG_CHART_JS
                    .replace('__DAILY__', json.dumps([[d['d'].strftime('%m-%d'), d['c']] for d in daily]))
                    .replace('__RATIO__', str(ratio)))

    rows = ''.join("""<li class="release msg-item">
  <div class="release-row">
    <div class="release-main">
      <div class="release-top">
        <span class="pan-name">%(name)s</span>
        <span>%(vis)s</span>
        <span class="muted">%(time)s · %(dev)s · %(region)s · %(ip)s</span>
      </div>
      <div class="pan-note">%(content)s</div>
    </div>
    <div class="release-actions">
      <form method="post" action="/admin/message-toggle">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="id" value="%(id)d">
        <button class="btn tiny" type="submit">%(toggle)s</button>
      </form>
      <form method="post" action="/admin/message-delete" onsubmit="return confirm('删除这条留言？')">
        <input type="hidden" name="csrf" value="%(csrf)s">
        <input type="hidden" name="id" value="%(id)d">
        <button class="btn tiny danger" type="submit">删除</button>
      </form>
    </div>
  </div>
</li>""" % {
            'id': m['id'], 'name': html.escape(m['name'] or '匿名'),
            'content': html.escape(m['content']),
            'vis': '<span class="tag live">显示中</span>' if m['is_public'] else '<span class="tag draft">已隐藏</span>',
            'toggle': '隐藏' if m['is_public'] else '显示',
            'time': html.escape(m['time']), 'dev': html.escape(m['device']),
            'region': html.escape(m['region'] or '属地未知'),
            'ip': html.escape(m['ip']), 'csrf': csrf(),
        } for m in items)

    body = """<header class="page-head">
  <div><h1>留言板</h1><p>前台 /guestbook/ 的访客留言都在这里</p></div>
  <a class="btn ghost" href="/guestbook/" target="_blank">前台页面 ↗</a>
</header>
<div class="page-body">
  %(flash)s

  <div class="stat-row">
    <div class="stat-card"><b>%(today)d</b><span>今日留言</span></div>
    <div class="stat-card"><b>%(total)d</b><span>累计留言</span></div>
  </div>

  <div class="panel">
    <div class="panel-head"><h2>近 14 天留言</h2><span class="muted">右侧为显示中占比</span></div>
    <div class="chart-row">
      <div id="msgBar" class="chart-box-lg"></div>
      <div id="msgDonut" class="chart-box-sm"></div>
    </div>
  </div>

  <form class="form-card" method="post" action="/admin/messages-settings-save">
    <h3 class="card-title">留言功能与安全</h3>
    <input type="hidden" name="csrf" value="%(csrf)s">
    <label class="check"><input type="checkbox" name="messages_enabled" value="1" %(mon)s> 开启留言功能（关闭后前台只能看不能发）</label>
    <label class="check"><input type="checkbox" name="sensitive_filter" value="1" %(fon)s> 开启敏感词拦截（命中的留言直接拒绝）</label>
    <div class="field">
      <label>敏感词列表</label>
      <textarea name="sensitive_words" rows="4" class="mono-area" placeholder="一行一个或用逗号分隔，例如：&#10;赌博&#10;代开发票&#10;加微信">%(words)s</textarea>
      <p class="tip">匹配不区分大小写；昵称和内容都会检查。修改保存后立即生效。</p>
    </div>
    <div class="form-actions">
      <button class="btn primary" type="submit">保存设置</button>
    </div>
  </form>

  <ul class="release-list">%(rows)s</ul>
  %(empty)s
</div>%(chart_js)s""" % {
        'flash': flash_block(flash),
        'today': stats['today'], 'total': stats['total'],
        'csrf': csrf(), 'mon': 'checked' if msg_on else '',
        'fon': 'checked' if filter_on else '',
        'words': html.escape(words),
        'rows': rows,
        'empty': '<p class="empty">还没有留言。</p>' if not items else '',
        'chart_js': '<script>%s</script>' % msg_chart_js,
    }
    return page_shell('留言板', body, active='messages',
                      extra_head='<script src="/admin/static/vendor/echarts.min.js"></script>')


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = 'boke-admin/2.0'

    def log_message(self, fmt, *args):
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    def cookie(self):
        raw = self.headers.get('Cookie') or ''
        for part in raw.split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                if k.strip() == 'sid':
                    return v.strip()
        return ''

    def authed(self):
        info = parse_token(self.cookie())
        if not info:
            return False
        self.uid = info['uid']
        self.role = info['role']
        self.username = info['username']
        _ctx.uid = info['uid']
        _ctx.role = info['role']
        _ctx.username = info['username']
        return True

    def send(self, code, body, ctype='text/html; charset=utf-8', extra=None):
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        for k, v in (extra or []):
            try:
                v.encode('latin-1')
            except UnicodeEncodeError:
                v = quote(v, safe='/?=&%#:')
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def redirect(self, where):
        self.send(302, '', extra=[('Location', where)])

    def read_form(self):
        if getattr(self, '_form', None) is not None:
            return self._form
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        ctype = self.headers.get('Content-Type') or ''
        if 'multipart/form-data' in ctype:
            env = {'REQUEST_METHOD': 'POST', 'CONTENT_TYPE': ctype, 'CONTENT_LENGTH': str(length)}
            fs = cgi.FieldStorage(fp=io.BytesIO(raw), environ=env, keep_blank_values=True)
            self._form = ({k: fs.getvalue(k) for k in fs.keys()}, fs)
        else:
            data = parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True)
            self._form = ({k: v[0] for k, v in data.items()}, None)
        return self._form

    def check_csrf(self, form):
        return hmac.compare_digest(str(form.get('csrf') or ''), csrf())

    def ip(self):
        return self.headers.get('X-Real-IP') or self.client_address[0]

    def log_action(self, action, target='', detail='', ok=True):
        audit(action, target, detail, ok, self.ip())

    def do_HEAD(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)
        _ctx.embed = query.get('embed', [''])[0] == '1'

        if path.startswith('/static/'):
            return self.serve_static(path)
        if path == '/api/stats':
            return self.handle_stats()
        if path == '/api/like':
            return self.handle_like_get()
        if path == '/api/views':
            return self.handle_views()
        if path == '/api/messages':
            return self.handle_messages_get()
        if path == '/api/online':
            return self.handle_online()
        if path == '/api/pan/list':
            return self.handle_pan_list()
        if path == '/api/pan/download':
            return self.handle_pan_download()
        if path == '/login':
            return self.send(200, render_login())
        if path == '/logout':
            self.log_action('logout', getattr(self, 'username', '') or '未知', '退出登录')
            return self.send(302, '', extra=[
                ('Location', '/admin/login'),
                ('Set-Cookie', 'sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax'),
            ])
        if not self.authed():
            return self.redirect('/admin/login')

        flash = query.get('msg', [''])[0]

        if path in ('/', ''):
            return self.send(200, render_dashboard(flash))
        if path == '/posts':
            return self.send(200, render_list(flash,
                                              query.get('q', [''])[0].strip(),
                                              query.get('state', [''])[0]))
        if path == '/media':
            return self.send(200, render_media(flash))
        if path == '/pan':
            return self.send(200, render_pan(flash))
        if path == '/likes':
            return self.send(200, render_likes(flash))
        if path == '/messages':
            return self.send(200, render_messages(flash))
        if path == '/trash':
            return self.send(200, render_trash(flash))
        if path == '/accounts':
            if getattr(self, 'role', 'admin') != 'admin':
                return self.redirect('/admin/?msg=' + quote('ER只读账户无权查看账户管理'))
            return self.send(200, render_accounts(flash))
        if path == '/api/sys':
            return self.handle_sys()
        if path == '/profile':
            return self.send(200, render_profile(flash))
        if path == '/settings':
            return self.send(200, render_settings(flash))
        if path == '/stats':
            return self.send(200, render_stats(flash))
        if path == '/backup':
            return self.send(200, render_backup(flash))
        if path == '/tags':
            return self.send(200, render_tags(flash))
        if path == '/projects':
            return self.send(200, render_projects(flash))
        if path == '/visits':
            return self.send(200, render_visits(flash, query.get('f', [''])[0].strip()))
        if path == '/logs':
            return self.send(200, render_logs(flash, query.get('a', [''])[0]))
        if path == '/logs-export':
            return self.handle_logs_export()
        if path == '/changelog':
            return self.send(200, render_changelog(flash))
        if path == '/changelog-edit':
            return self.send(200, render_changelog_edit(query.get('i', [None])[0]))
        if path == '/edit':
            out = render_editor(query.get('f', [''])[0])
            if out is None:
                return self.send(404, render_list('ER没有这篇文章'))
            return self.send(200, out)
        if path == '/logout':
            return self.send(302, '', extra=[
                ('Location', '/admin/login'),
                ('Set-Cookie', 'sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax'),
            ])
        return self.send(404, 'not found', ctype='text/plain; charset=utf-8')

    _static_cache = {}

    def serve_static(self, path):
        rel = path[len('/static/'):]
        full = os.path.normpath(os.path.join(STATIC, rel))
        if not full.startswith(STATIC + os.sep) or not os.path.isfile(full):
            return self.send(404, 'not found', ctype='text/plain')
        ext = os.path.splitext(full)[1].lower()
        ctype = {
            '.css': 'text/css; charset=utf-8',
            '.js': 'application/javascript; charset=utf-8',
            '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
            '.png': 'image/png', '.svg': 'image/svg+xml', '.webp': 'image/webp',
        }.get(ext, 'application/octet-stream')
        try:
            mtime = os.path.getmtime(full)
        except OSError:
            return self.send(404, 'not found', ctype='text/plain')

        # 内存缓存 + gzip：echarts 这类大文件压缩后只有原体积的 1/3
        entry = Handler._static_cache.get(rel)
        if entry is None or entry[0] != mtime:
            with open(full, 'rb') as f:
                raw = f.read()
            gz = None
            if len(raw) > 512 and ext in ('.js', '.css', '.svg', '.json'):
                gz = gzip.compress(raw, 6)
                if len(gz) >= len(raw):
                    gz = None
            Handler._static_cache[rel] = entry = (mtime, raw, gz)
        _, raw, gz = entry

        # vendor 库与设计资源基本不变：长缓存避免背景图等反复弹跳加载；
        # 自家 css/js 不缓存保证更新即见
        if rel.startswith('vendor/') or ext in ('.jpg', '.jpeg', '.png', '.webp'):
            cache = 'public, max-age=604800'
        else:
            cache = 'no-cache'
        extra = [('Cache-Control', cache)]
        if gz is not None and 'gzip' in (self.headers.get('Accept-Encoding') or ''):
            extra.append(('Content-Encoding', 'gzip'))
            return self.send(200, gz, ctype=ctype, extra=extra)
        return self.send(200, raw, ctype=ctype, extra=extra)

    def do_POST(self):
        path = urlparse(self.path).path

        if path == '/api/hit':
            return self.handle_hit()
        if path == '/api/like':
            return self.handle_like()
        if path == '/api/messages':
            return self.handle_messages_post()
        if path == '/api/visit':
            return self.handle_visit()
        if path == '/api/stats':
            return self.handle_stats()

        if path == '/login':
            form, _ = self.read_form()
            username = (form.get('username') or '').strip()[:40]
            pwd = str(form.get('password') or '')
            ip = self.ip()[:64]

            # 爆破锁定：15 分钟内同 IP 失败 5 次，拒绝登录（audit 表持久化，重启不清零）
            fails = 0
            try:
                conn = db()
                try:
                    with conn.cursor() as cur:
                        cur.execute("""SELECT COUNT(*) c FROM audit
                                       WHERE action='login-fail' AND ip=%s
                                         AND ts > NOW() - INTERVAL 15 MINUTE""", (ip,))
                        fails = cur.fetchone()['c']
                finally:
                    conn.close()
            except Exception:
                pass
            if fails >= 5:
                self.log_action('login-fail', username or '未知用户', '已锁定，暂时拒绝', ok=False)
                return self.send(429, render_login('失败次数过多，请 15 分钟后再试'))

            user = None
            try:
                conn = db()
                try:
                    with conn.cursor() as cur:
                        cur.execute("SELECT * FROM users WHERE username=%s", (username or '\x00',))
                        user = cur.fetchone()
                finally:
                    conn.close()
            except Exception:
                pass

            ok = bool(user) and hmac.compare_digest(
                hash_pwd(pwd, user['salt']), user['password_hash'])
            if not ok:
                time.sleep(0.6)  # 拖延，防用户名枚举

            if ok:
                self.log_action('login', username, '登录成功（%s）' % user['role'])
                return self.send(302, '', extra=[
                    ('Location', '/admin/'),
                    ('Set-Cookie', 'sid=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax'
                     % (make_token(user['id'], username, user['role']), TTL)),
                ])
            self.log_action('login-fail', username or '未知用户', '密码错误', ok=False)
            left = 5 - (fails + 1)
            tip = '用户名或密码不对（再错 %d 次将锁定 15 分钟）' % left if left > 0 \
                else '用户名或密码不对，已锁定 15 分钟'
            return self.send(401, render_login(tip, username))

        if not self.authed():
            return self.redirect('/admin/login')

        # 只读账户：禁止一切修改操作（登出除外）
        if self.role != 'admin' and path != '/logout':
            self.log_action('denied', path, '只读账户尝试修改', ok=False)
            return self.redirect('/admin/?msg=' + quote('ER只读账户无权执行修改操作'))

        # 网盘上传走流式解析，必须在 check_csrf 之前特判（csrf 在表单字段里自行校验）
        if path == '/pan-upload':
            return self.handle_pan_upload()

        if not self.check_csrf(self.read_form()[0]):
            return self.send(403, 'CSRF 校验失败', ctype='text/plain; charset=utf-8')

        routes = {
            '/save': self.handle_save,
            '/delete': self.handle_delete,
            '/publish': self.handle_publish,
            '/sync': self.handle_publish,
            '/upload': self.handle_upload,
            '/media-delete': self.handle_media_delete,
            '/pan-save': self.handle_pan_save,
            '/pan-delete': self.handle_pan_delete,
            '/pan-batch-delete': self.handle_pan_batch_delete,
            '/likes-clear': self.handle_likes_clear,
            '/message-toggle': self.handle_message_toggle,
            '/message-delete': self.handle_message_delete,
            '/messages-settings-save': self.handle_messages_settings_save,
            '/announcement-save': self.handle_announcement_save,
            '/trash-restore': self.handle_trash_restore,
            '/trash-delete': self.handle_trash_delete,
            '/trash-clear': self.handle_trash_clear,
            '/accounts-add': self.handle_accounts_add,
            '/accounts-delete': self.handle_accounts_delete,
            '/accounts-reset': self.handle_accounts_reset,
            '/profile-save': self.handle_profile_save,
            '/settings-save': self.handle_settings_save,
            '/changelog-save': self.handle_changelog_save,
            '/changelog-delete': self.handle_changelog_delete,
            '/logs-clear': self.handle_logs_clear,
            '/password': self.handle_password,
            '/api/hit': self.handle_hit,
            '/visits-clear': self.handle_visits_clear,
            '/project-save': self.handle_project_save,
            '/project-delete': self.handle_project_delete,
            '/tag-rename': self.handle_tag_rename,
            '/tag-delete': self.handle_tag_delete,
            '/batch': self.handle_batch,
            '/backup-run': self.handle_backup_run,
            '/backup-delete': self.handle_backup_delete,
            '/post-hidden': self.handle_post_hidden,
            '/post-pin': self.handle_post_pin,
            '/posts-reorder': self.handle_posts_reorder,
            '/projects-reorder': self.handle_projects_reorder,
        }
        if path in routes:
            return routes[path]()
        return self.send(404, 'not found', ctype='text/plain')

    def handle_save(self):
        form, _ = self.read_form()
        title = (form.get('title') or '').strip()
        if not title:
            return self.send(400, '标题不能为空', ctype='text/plain; charset=utf-8')

        slug = safe_slug(form.get('slug') or '') or slugify(title)
        body = form.get('body') or ''

        def split_list(key):
            return [x.strip() for x in re.split(r'[,，]', form.get(key) or '') if x.strip()]

        old = get_post(slug)
        published = parse_dt(form.get('date')) or datetime.now()
        updated = None
        if old and (old['title'] != title or
                    re.sub(r'\s+', '', old['body']) != re.sub(r'\s+', '', body)):
            updated = datetime.now()

        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO posts (slug, title, body, summary, published, updated_at, draft, tags, categories, series, cover)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE title=VALUES(title), body=VALUES(body), summary=VALUES(summary),
                        published=VALUES(published), updated_at=VALUES(updated_at), draft=VALUES(draft),
                        tags=VALUES(tags), categories=VALUES(categories), series=VALUES(series), cover=VALUES(cover)
                """, (slug, title, body,
                      (form.get('description') or '').strip(),
                      published, updated,
                      1 if form.get('draft') == '1' else 0,
                      ','.join(split_list('tags')),
                      ','.join(split_list('categories')),
                      ','.join(split_list('series')),
                      (form.get('cover') or '').strip()[:255]))
        finally:
            conn.close()

        self.log_action('save', title, '更新' if old else '新建')
        trigger_sync()
        return self.redirect('/admin/posts?msg=' + quote('OK已保存「%s」' % title))

    def handle_delete(self):
        """删除 = 移入回收站（30 天后自动清理），可恢复"""
        form, _ = self.read_form()
        slug = safe_slug(form.get('slug') or '')
        if not slug:
            return self.redirect('/admin/posts?msg=' + quote('ER参数不对'))

        conn = db()
        n = 0
        try:
            with conn.cursor() as cur:
                cur.execute("""UPDATE posts SET deleted=1, hidden=1, deleted_at=NOW()
                               WHERE slug=%s AND deleted=0""", (slug,))
                n = cur.rowcount
        finally:
            conn.close()

        if n:
            self.log_action('delete', slug, '移入回收站')
            trigger_sync()
            return self.redirect('/admin/posts?msg=' + quote('OK已移入回收站，30 天内可恢复'))
        return self.redirect('/admin/posts?msg=' + quote('ER文章不存在'))

    def handle_publish(self):
        ok, out, secs = run_publish()
        save_sync({'at': datetime.now().strftime('%H:%M:%S'), 'ok': ok, 'secs': secs,
                   'msg': '' if ok else out[:200]})
        msg = 'OK已重新生成，用时 %ss' % secs if ok else 'ER生成失败：' + out[:300].replace('\n', ' ')
        self.log_action('publish', '站点', '用时 %ss' % secs if ok else out[:120], ok=ok)
        ref = self.headers.get('Referer') or '/'
        return self.redirect(ref.split('?')[0] + '?msg=' + quote(msg))

    def handle_media_delete(self):
        form, _ = self.read_form()
        rel = (form.get('rel') or '').replace('\\', '/')
        if '..' in rel or rel.startswith('/'):
            return self.redirect('/admin/media?msg=' + quote('ER参数不对'))
        full = os.path.join(UPLOADS, rel)
        if os.path.isfile(full):
            os.remove(full)
            self.log_action('media-delete', rel, '删除图片')
            trigger_sync()
            return self.redirect('/admin/media?msg=' + quote('OK已删除'))
        return self.redirect('/admin/media?msg=' + quote('ER文件不存在'))

    # ---- 网盘 --------------------------------------------------------

    def handle_pan_save(self):
        form, _ = self.read_form()
        pid = (form.get('id') or '').strip()
        if not pid.isdigit():
            return self.redirect('/admin/pan?msg=' + quote('ER参数不对'))
        name = (form.get('name') or '').strip()
        if not name:
            return self.redirect('/admin/pan?msg=' + quote('ER显示名不能为空'))
        try:
            month_limit = int(form.get('month_limit') or 0)
        except ValueError:
            month_limit = 0
        month_limit = max(0, month_limit)

        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""UPDATE pan_files SET name=%s, note=%s, is_public=%s, month_limit=%s
                               WHERE id=%s""",
                            (name[:255], (form.get('note') or '').strip()[:500],
                             1 if form.get('is_public') == '1' else 0,
                             month_limit, int(pid)))
        finally:
            conn.close()
        self.log_action('pan-save', name, '每月上限 %s' % (month_limit if month_limit else '不限'))
        return self.redirect('/admin/pan?msg=' + quote('OK已保存「%s」' % name))

    def handle_pan_delete(self):
        form, _ = self.read_form()
        pid = (form.get('id') or '').strip()
        if not pid.isdigit():
            return self.redirect('/admin/pan?msg=' + quote('ER参数不对'))
        row = get_pan(int(pid))
        if not row:
            return self.redirect('/admin/pan?msg=' + quote('ER文件不存在'))
        full = os.path.join(PAN_DIR, row['stored'])
        if os.path.isfile(full) and os.path.dirname(full) == PAN_DIR:
            try:
                os.remove(full)
            except OSError:
                pass
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM pan_files WHERE id=%s", (int(pid),))
        finally:
            conn.close()
        self.log_action('pan-delete', row['name'], human_size(int(row['size'] or 0)))
        return self.redirect('/admin/pan?msg=' + quote('OK已删除「%s」' % row['name']))

    def handle_pan_batch_delete(self):
        form, _ = self.read_form()
        ids = [s.strip() for s in (form.get('ids') or '').split(',') if s.strip().isdigit()]
        if not ids:
            return self.redirect('/admin/pan?msg=' + quote('ER没有选中文件'))
        n = 0
        conn = db()
        try:
            with conn.cursor() as cur:
                for pid in ids[:200]:
                    row = get_pan(int(pid))
                    if not row:
                        continue
                    full = os.path.join(PAN_DIR, row['stored'])
                    if os.path.isfile(full) and os.path.dirname(full) == PAN_DIR:
                        try:
                            os.remove(full)
                        except OSError:
                            pass
                    cur.execute("DELETE FROM pan_files WHERE id=%s", (int(pid),))
                    n += 1
        finally:
            conn.close()
        self.log_action('pan-batch-delete', '%d 个' % n, '批量删除')
        return self.redirect('/admin/pan?msg=' + quote('OK已删除 %d 个文件' % n))

    def handle_pan_list(self):
        """前台公开接口：只返回公开文件，带历史下载次数"""
        try:
            data = [{'id': i['id'], 'name': i['name'], 'size': i['size'],
                     'note': i['note'], 'downloads': i['downloads'],
                     'month_downloads': i['month_downloads'],
                     'month_limit': i['month_limit'],
                     'is_image': i['name'].lower().endswith(IMAGE_EXT),
                     'created': i['created']}
                    for i in list_pan() if i['is_public']]
            body = json.dumps({'files': data}, ensure_ascii=False)
        except Exception:
            body = '{"files":[]}'
        self.send(200, body, ctype='application/json', extra=[
            ('Cache-Control', 'no-store'),
            ('Access-Control-Allow-Origin', '*')])
        return None

    def handle_pan_download(self):
        """公开下载：校验月度上限 → 计数（历史 + 本月）→ 记日志 → 流式回传文件"""
        query = parse_qs(urlparse(self.path).query)
        pid = (query.get('id', [''])[0]).strip()
        inline = query.get('inline', [''])[0] == '1'
        if not pid.isdigit():
            return self.send(404, 'file not found', ctype='text/plain; charset=utf-8')
        row = get_pan(int(pid))
        full = os.path.join(PAN_DIR, row['stored']) if row else ''
        if not row or not os.path.isfile(full):
            return self.send(404, 'file not found', ctype='text/plain; charset=utf-8')

        cur_m = pan_month()
        conn = db()
        try:
            with conn.cursor() as cur:
                if row['month_key'] != cur_m:
                    cur.execute("UPDATE pan_files SET month_key=%s, month_downloads=0 WHERE id=%s",
                                (cur_m, row['id']))
                if int(row['month_limit'] or 0) > 0:
                    cur.execute("SELECT month_downloads FROM pan_files WHERE id=%s", (row['id'],))
                    if int(cur.fetchone()['month_downloads'] or 0) >= int(row['month_limit']):
                        return self.send(429, '本月下载次数已达上限，下个月再来吧',
                                         ctype='text/plain; charset=utf-8')
                cur.execute("UPDATE pan_files SET downloads=downloads+1, month_downloads=month_downloads+1 "
                            "WHERE id=%s", (row['id'],))
                cur.execute("INSERT INTO pan_downloads (file_id, file_name, ip, ua) VALUES (%s,%s,%s,%s)",
                            (row['id'], row['name'][:255], self.ip()[:64],
                             (self.headers.get('User-Agent') or '')[:300]))
        finally:
            conn.close()

        fname = row['orig_name'] or row['name'] or ('file-%d' % row['id'])
        ext = os.path.splitext(fname)[1].lower()
        # inline=1 且是图片/文本类 → 浏览器直接预览；其余一律强制下载
        can_inline = ext in IMAGE_EXT or ext in ('.pdf', '.txt', '.md')
        disposition = 'inline' if (inline and can_inline) else 'attachment'
        ascii_name = 'pan-%d%s' % (row['id'], ext[:16])
        size = os.path.getsize(full)
        ctype = ('image/jpeg' if ext in ('.jpg', '.jpeg') else
                 'image/png' if ext == '.png' else
                 'image/gif' if ext == '.gif' else
                 'image/webp' if ext == '.webp' else
                 'image/svg+xml' if ext == '.svg' else
                 'application/pdf' if ext == '.pdf' else
                 'text/plain; charset=utf-8' if ext in ('.txt', '.md') else
                 'application/octet-stream')
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(size))
        self.send_header('Content-Disposition',
                         '%s; filename="%s"; filename*=UTF-8\'\'%s'
                         % (disposition, ascii_name, quote(fname)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        try:
            with open(full, 'rb') as f:
                while True:
                    chunk = f.read(262144)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def handle_pan_upload(self):
        try:
            return self._pan_upload()
        except Exception:
            import traceback
            try:
                with io.open('/tmp/pan-err.log', 'a', encoding='utf-8') as ef:
                    ef.write(traceback.format_exc() + '\n---\n')
            except OSError:
                pass
            return self.redirect('/admin/pan?msg=' + quote('ER上传失败，服务器内部错误'))

    def _pan_parse_multipart(self, boundary):
        """流式解析 multipart/form-data：
        普通字段收进 dict；第一个文件 part 写到 PAN_TMP 下的临时文件。
        返回 (fields, (filename, tmp_path, size) or None)"""
        sb = self._pan_sb
        dl = b'--' + boundary.encode('latin-1')
        fields = {}
        finfo = None

        def stream_content(dest=None, cap=262144):
            """读到 \r\n--boundary 为止。dest 为文件对象则写入并返回字节数，否则返回字节。"""
            delim = b'\r\n' + dl
            size = 0
            tail = b''
            buf_out = bytearray()
            while True:
                chunk = sb.read(65536)
                if not chunk:
                    break
                data = tail + chunk
                idx = data.find(delim)
                if idx != -1:
                    sb.buf = data[idx + len(delim):]
                    keep, tail = data[:idx], b''
                else:
                    keep_len = max(0, len(data) - (len(delim) - 1))
                    keep, tail = data[:keep_len], data[keep_len:]
                if dest is not None:
                    if keep:
                        dest.write(keep)
                        size += len(keep)
                else:
                    buf_out.extend(keep[:cap])
                if idx != -1:
                    break
            if dest is not None:
                return size
            return bytes(buf_out)

        # 跳过 preamble，找到第一个分隔行
        while True:
            line = sb.readline().rstrip(b'\r\n')
            if not line:
                return fields, None
            if line == dl:
                break
            if line == dl + b'--':
                return fields, None

        while True:
            disp = ''
            while True:
                h = sb.readline()
                if not h or h in (b'\r\n', b'\n'):
                    break
                text = h.decode('latin-1', 'replace')
                if text.lower().startswith('content-disposition'):
                    disp = text

            name_m = re.search(r'name="([^"]*)"', disp)
            file_m = re.search(r'filename="([^"]*)"', disp)
            pname = name_m.group(1) if name_m else ''

            if file_m:
                filename = os.path.basename(file_m.group(1).replace('\\', '/'))
                if not os.path.isdir(PAN_TMP):
                    os.makedirs(PAN_TMP)
                tmp = os.path.join(PAN_TMP, 'up-%d-%d' % (os.getpid(), int(time.time() * 1000)))
                with open(tmp, 'wb') as f:
                    size = stream_content(dest=f)
                finfo = (filename, tmp, size)
            else:
                fields[pname] = stream_content(dest=None).decode('utf-8', 'replace')

            # 分隔符行尾：b''（还有下一个 part）或 b'--'（结束）
            line = sb.readline().rstrip(b'\r\n')
            if not line:
                continue
            if line.endswith(b'--'):
                break
        return fields, finfo

    def _pan_upload(self):
        ctype = self.headers.get('Content-Type') or ''
        m = re.search(r'boundary="?([^";,]+)"?', ctype)
        length = int(self.headers.get('Content-Length') or 0)
        if 'multipart/form-data' not in ctype or not m or length <= 0:
            return self.redirect('/admin/pan?msg=' + quote('ER请求格式不对'))

        self._pan_sb = _StreamBuf(self.rfile)
        fields, finfo = self._pan_parse_multipart(m.group(1))

        def fail(msg, clean=True):
            if clean and finfo:
                try:
                    os.remove(finfo[1])
                except OSError:
                    pass
            return self.redirect('/admin/pan?msg=' + quote('ER' + msg))

        if not hmac.compare_digest(str(fields.get('csrf') or ''), csrf()):
            return fail('CSRF 校验失败')
        if not finfo or not finfo[0] or finfo[2] <= 0:
            return fail('没有收到有效文件')

        filename, tmp, size = finfo
        name = (fields.get('name') or '').strip() or filename
        note = (fields.get('note') or '').strip()[:500]
        try:
            month_limit = int(fields.get('month_limit') or 0)
        except ValueError:
            month_limit = 0
        month_limit = max(0, month_limit)

        used = pan_used()
        if used + size > PAN_QUOTA:
            return fail('超出网盘配额（12GB），已用 %s' % human_size(used))

        ext = os.path.splitext(filename)[1].lower()[:20]
        stored = hashlib.md5((filename + str(time.time()) + str(size)).encode()).hexdigest()[:16] + ext
        dest = os.path.join(PAN_DIR, stored)
        try:
            os.replace(tmp, dest)
        except OSError:
            return fail('文件保存失败')

        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("""INSERT INTO pan_files
                               (name, orig_name, `stored`, size, note, is_public, month_limit, month_key)
                               VALUES (%s,%s,%s,%s,%s,1,%s,%s)""",
                            (name[:255], filename[:255], stored, size, note, month_limit, pan_month()))
        finally:
            conn.close()

        self.log_action('pan-upload', name, '%s · 每月上限 %s'
                        % (human_size(size), month_limit if month_limit else '不限'))
        return self.redirect('/admin/pan?msg=' + quote('OK已上传「%s」（%s）' % (name, human_size(size))))

    def handle_profile_save(self):
        form, fs = self.read_form()
        site = load_site()

        if form.get('clear_avatar') == '1':
            site['avatar'] = ''
        site['author'] = (form.get('author') or '').strip()
        site['bio'] = (form.get('bio') or '').strip()
        new_avatar = (form.get('avatar') or '').strip()
        if new_avatar:
            site['avatar'] = new_avatar

        save_site(site)
        self.log_action('profile', site.get('author') or '站点资料')
        trigger_sync()
        return self.redirect('/admin/profile?msg=' + quote('OK资料已保存'))

    def handle_settings_save(self):
        form, _ = self.read_form()
        site = load_site()
        site['title'] = (form.get('title') or '').strip() or site.get('title')
        site['subtitle'] = (form.get('subtitle') or '').strip()
        site['hero_title'] = (form.get('hero_title') or '').strip()
        site['description'] = (form.get('description') or '').strip()
        site['footer'] = (form.get('footer') or '').strip()
        site['announcement_on'] = '1' if form.get('announcement_on') == '1' else '0'
        site['announcement'] = (form.get('announcement') or '').strip()[:80]
        save_site(site)
        self.log_action('settings', site.get('title') or '站点设置')
        trigger_sync()
        return self.redirect('/admin/settings?msg=' + quote('OK设置已保存'))

    def handle_changelog_save(self):
        form, _ = self.read_form()
        version = (form.get('version') or '').strip()
        if not version:
            return self.redirect('/admin/changelog?msg=' + quote('ER版本号不能为空'))

        changes = parse_changes(form.get('changes') or '')
        released = parse_dt(form.get('date')) or datetime.now()
        title = (form.get('title') or '').strip()
        payload = json.dumps(changes, ensure_ascii=False)

        conn = db()
        try:
            with conn.cursor() as cur:
                idx = form.get('i') or ''
                row = None
                if idx.isdigit():
                    cur.execute("SELECT id FROM changelog ORDER BY released DESC, id DESC "
                                "LIMIT 1 OFFSET %s", (int(idx),))
                    row = cur.fetchone()
                if row:
                    cur.execute("UPDATE changelog SET version=%s, released=%s, title=%s, changes=%s "
                                "WHERE id=%s", (version, released.date(), title, payload, row['id']))
                else:
                    cur.execute("INSERT INTO changelog (version, released, title, changes) "
                                "VALUES (%s,%s,%s,%s)", (version, released.date(), title, payload))
        finally:
            conn.close()

        self.log_action('changelog', version, '%d 项变更' % len(changes))
        trigger_sync()
        return self.redirect('/admin/changelog?msg=' + quote('OK已保存 %s' % version))

    def handle_changelog_delete(self):
        form, _ = self.read_form()
        idx = form.get('i') or ''
        if not idx.isdigit():
            return self.redirect('/admin/changelog?msg=' + quote('ER参数不对'))

        conn = db()
        row = None
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, version FROM changelog ORDER BY released DESC, id DESC "
                            "LIMIT 1 OFFSET %s", (int(idx),))
                row = cur.fetchone()
                if row:
                    cur.execute("DELETE FROM changelog WHERE id=%s", (row['id'],))
        finally:
            conn.close()

        if row:
            self.log_action('changelog-delete', row['version'], '删除版本')
            trigger_sync()
            return self.redirect('/admin/changelog?msg=' + quote('OK已删除 %s' % row['version']))
        return self.redirect('/admin/changelog?msg=' + quote('ER版本不存在'))

    def handle_backup_delete(self):
        form, _ = self.read_form()
        name = os.path.basename(form.get('name') or '')
        if not name.endswith('.sql.gz'):
            return self.redirect('/admin/backup?msg=' + quote('ER文件名不对'))
        full = os.path.join(BACKUP_DIR, name)
        if os.path.isfile(full) and os.path.dirname(full) == BACKUP_DIR:
            os.remove(full)
            self.log_action('backup-delete', name, '删除备份')
            return self.redirect('/admin/backup?msg=' + quote('OK已删除 %s' % name))
        return self.redirect('/admin/backup?msg=' + quote('ER备份不存在'))

    def handle_backup_run(self):
        try:
            proc = subprocess.run(['/opt/boke-admin/backup.sh'], timeout=120,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            out = (proc.stdout or b'').decode('utf-8', 'replace')
            ok = proc.returncode == 0
        except Exception as e:
            out = str(e)
            ok = False
        self.log_action('backup', '数据库', '手动备份' if ok else '失败')
        msg = ('OK备份完成：' + out.strip().split('\n')[-1]) if ok else ('ER备份失败：' + out[:200])
        return self.redirect('/admin/backup?msg=' + quote(msg))

    def handle_password(self):
        """修改当前登录账户的密码（存 users 表）"""
        form, _ = self.read_form()
        old = form.get('old') or ''
        new = form.get('new') or ''
        cfm = form.get('confirm') or ''
        uid = getattr(_ctx, 'uid', 0)

        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE id=%s", (uid,))
                user = cur.fetchone()
        finally:
            conn.close()
        if not user:
            return self.redirect('/admin/settings?msg=' + quote('ER账户不存在'))
        if not hmac.compare_digest(hash_pwd(old, user['salt']), user['password_hash']):
            self.log_action('password', user['username'], '旧密码错误', ok=False)
            return self.redirect('/admin/settings?msg=' + quote('ER当前密码不对'))
        if len(new) < 8:
            return self.redirect('/admin/settings?msg=' + quote('ER新密码至少 8 位'))
        if new != cfm:
            return self.redirect('/admin/settings?msg=' + quote('ER两次输入不一致'))

        salt = os.urandom(16).hex()
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE users SET password_hash=%s, salt=%s WHERE id=%s",
                            (hash_pwd(new, salt), salt, uid))
        finally:
            conn.close()
        self.log_action('password', user['username'], '修改成功')
        return self.redirect('/admin/settings?msg=' + quote('OK密码已更新'))

    def handle_tag_rename(self):
        form, _ = self.read_form()
        old = (form.get('old') or '').strip()
        new = (form.get('new') or '').strip()
        if not old or not new:
            return self.redirect('/admin/tags?msg=' + quote('ER名字不能为空'))
        if old == new:
            return self.redirect('/admin/tags?msg=' + quote('ER名字没变'))

        def fn(tags):
            out = []
            for t in tags:
                v = new if t == old else t
                if v not in out:
                    out.append(v)
            return out

        rewrite_tags(fn)
        trigger_sync()
        self.log_action('tag', old, '改名为 %s' % new)
        return self.redirect('/admin/tags?msg=' + quote('OK已把 #%s 改成 #%s' % (old, new)))

    def handle_tag_delete(self):
        form, _ = self.read_form()
        name = (form.get('name') or '').strip()
        if not name:
            return self.redirect('/admin/tags?msg=' + quote('ER参数不对'))
        rewrite_tags(lambda tags: [t for t in tags if t != name])
        trigger_sync()
        self.log_action('tag-delete', name, '删除标签')
        return self.redirect('/admin/tags?msg=' + quote('OK已移除 #%s' % name))

    def handle_batch(self):
        form, _ = self.read_form()
        action = form.get('action') or ''
        slugs = [s.strip() for s in (form.get('slugs') or '').split(',') if s.strip()]
        if not slugs or action not in ('delete', 'draft', 'publish'):
            return self.redirect('/admin/posts?msg=' + quote('ER没有选中文章'))

        conn = db()
        n = 0
        try:
            with conn.cursor() as cur:
                for slug in slugs[:200]:
                    if action == 'delete':
                        cur.execute("""UPDATE posts SET deleted=1, hidden=1, deleted_at=NOW()
                                       WHERE slug=%s AND deleted=0""", (slug,))
                    elif action == 'draft':
                        cur.execute("UPDATE posts SET draft=1 WHERE slug=%s", (slug,))
                    else:
                        cur.execute("UPDATE posts SET draft=0 WHERE slug=%s", (slug,))
                    n += cur.rowcount
        finally:
            conn.close()

        label = {'delete': '删除', 'draft': '转为草稿', 'publish': '发布'}[action]
        trigger_sync()
        self.log_action('batch', '%d 篇' % n, '批量' + label)
        return self.redirect('/admin/posts?msg=' + quote('OK已%s %d 篇' % (label, n)))

    def handle_post_pin(self):
        form, _ = self.read_form()
        slug = safe_slug(form.get('slug') or '')
        if not slug:
            return self.redirect('/admin/posts?msg=' + quote('ER参数不对'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE posts SET pinned = 1 - pinned WHERE slug=%s", (slug,))
                cur.execute("SELECT pinned FROM posts WHERE slug=%s", (slug,))
                row = cur.fetchone()
        finally:
            conn.close()
        state = bool(row and row['pinned'])
        self.log_action('post-pin', slug, '置顶' if state else '取消置顶')
        trigger_sync()
        return self.redirect('/admin/posts?msg=' + quote('OK已%s' % ('置顶' if state else '取消置顶')))

    def handle_post_hidden(self):
        form, _ = self.read_form()
        slug = safe_slug(form.get('slug') or '')
        if not slug:
            return self.redirect('/admin/posts?msg=' + quote('ER参数不对'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE posts SET hidden = 1 - hidden WHERE slug=%s", (slug,))
                cur.execute("SELECT hidden FROM posts WHERE slug=%s", (slug,))
                row = cur.fetchone()
        finally:
            conn.close()
        state = bool(row and row['hidden'])
        self.log_action('post-hidden', slug, '隐藏' if state else '显示')
        trigger_sync()
        return self.redirect('/admin/posts?msg=' + quote('OK已%s' % ('隐藏，前台不再显示' if state else '显示')))

    def handle_posts_reorder(self):
        form, _ = self.read_form()
        slugs = [safe_slug(s.strip()) for s in (form.get('order') or '').split(',')]
        slugs = [s for s in slugs if s]
        if not slugs:
            return self.redirect('/admin/posts?msg=' + quote('ER顺序数据为空'))
        conn = db()
        try:
            with conn.cursor() as cur:
                for i, s in enumerate(slugs):
                    cur.execute("UPDATE posts SET sort=%s WHERE slug=%s", (i + 1, s))
        finally:
            conn.close()
        self.log_action('posts-reorder', '%d 篇' % len(slugs), '拖动排序')
        return self.redirect('/admin/posts?msg=' + quote('OK排序已保存'))

    def handle_projects_reorder(self):
        form, _ = self.read_form()
        ids = [s.strip() for s in (form.get('order') or '').split(',') if s.strip().isdigit()]
        if not ids:
            return self.redirect('/admin/projects?msg=' + quote('ER顺序数据为空'))
        conn = db()
        try:
            with conn.cursor() as cur:
                for i, pid in enumerate(ids[:100]):
                    cur.execute("UPDATE projects SET sort=%s WHERE id=%s", (i + 1, int(pid)))
        finally:
            conn.close()
        self.log_action('projects-reorder', '%d 个' % len(ids), '拖动排序')
        trigger_sync()
        return self.redirect('/admin/projects?msg=' + quote('OK排序已保存'))

    def handle_visit(self):
        """前台访客埋点：记录 IP、路径、来源、UA"""
        try:
            path = ''
            ref = ''
            length = int(self.headers.get('Content-Length') or 0)
            if length:
                raw = self.rfile.read(length)
                ctype = self.headers.get('Content-Type') or ''
                if 'multipart/form-data' in ctype:
                    env = {'REQUEST_METHOD': 'POST', 'CONTENT_TYPE': ctype, 'CONTENT_LENGTH': str(length)}
                    fs = cgi.FieldStorage(fp=io.BytesIO(raw), environ=env, keep_blank_values=True)
                    path = fs.getvalue('path', '') if 'path' in fs else ''
                    ref = fs.getvalue('ref', '') if 'ref' in fs else ''
                else:
                    data = parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True)
                    path = (data.get('path') or [''])[0]
                    ref = (data.get('ref') or [''])[0]

            ip = self.headers.get('X-Real-IP') or self.client_address[0]
            ua = self.headers.get('User-Agent') or ''
            if path:
                region, city = ip_location(ip)
                record_visit(ip, path, ref, ua, region, city)
            return self.send(200, '{"ok":1}', ctype='application/json')
        except Exception:
            return self.send(200, '{"ok":0}', ctype='application/json')

    def handle_project_save(self):
        form, _ = self.read_form()
        name = (form.get('name') or '').strip()
        if not name:
            return self.redirect('/admin/projects?msg=' + quote('ER名称不能为空'))

        try:
            sort = int(form.get('sort') or 0)
        except ValueError:
            sort = 0

        slug = (form.get('slug') or '').strip()
        if not slug:
            slug = 'p-%d' % int(time.time() % 100000)

        shots = '\n'.join([ln.strip() for ln in (form.get('shots') or '').splitlines() if ln.strip()])[:4000]
        vals = (slug, name, (form.get('status') or '').strip(),
                (form.get('desc') or '').strip(), (form.get('body') or ''),
                (form.get('stack') or '').strip(), (form.get('note') or '').strip(),
                (form.get('url') or '').strip(), (form.get('demo') or '').strip(), sort, shots)

        pid = (form.get('id') or '').strip()
        conn = db()
        try:
            with conn.cursor() as cur:
                if pid.isdigit():
                    cur.execute("""UPDATE projects SET slug=%s, name=%s, status=%s, description=%s,
                                   body=%s, stack=%s, note=%s, url=%s, demo=%s, sort=%s, shots=%s WHERE id=%s""",
                                vals + (int(pid),))
                    msg = 'OK已保存「%s」' % name
                else:
                    cur.execute("""INSERT INTO projects (slug, name, status, description, body, stack, note, url, demo, sort, shots)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", vals)
                    msg = 'OK已创建「%s」' % name
        finally:
            conn.close()

        trigger_sync()
        self.log_action('project', name, '保存项目')
        return self.redirect('/admin/projects?msg=' + quote(msg))

    def handle_project_delete(self):
        form, _ = self.read_form()
        pid = (form.get('id') or '').strip()
        if not pid.isdigit():
            return self.redirect('/admin/projects?msg=' + quote('ER参数不对'))
        conn = db()
        n = 0
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM projects WHERE id=%s", (int(pid),))
                n = cur.rowcount
        finally:
            conn.close()
        trigger_sync()
        self.log_action('project-delete', pid, '删除项目')
        return self.redirect('/admin/projects?msg=' + quote('OK已删除' if n else 'ER项目不存在'))

    def handle_online(self):
        """实时在线心跳：public，按 IP 去重，5 分钟窗口"""
        ip = self.ip()[:64]
        n = 0
        try:
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO online (ip, last_seen) VALUES (%s, NOW()) "
                                "ON DUPLICATE KEY UPDATE last_seen=NOW()", (ip,))
                    if int(time.time()) % 20 == 0:
                        cur.execute("DELETE FROM online WHERE last_seen < NOW() - INTERVAL 1 DAY")
                    cur.execute("SELECT COUNT(*) c FROM online WHERE last_seen > NOW() - INTERVAL 5 MINUTE")
                    n = cur.fetchone()['c']
            finally:
                conn.close()
        except Exception:
            pass
        self.send(200, json.dumps({'online': n}), ctype='application/json',
                  extra=[('Cache-Control', 'no-store')])
        return None

    def handle_stats(self):
        """前台统计 API v2：站点/访问/来源/趋势/分布"""
        def mask_ip(ip):
            parts = str(ip or '').split('.')
            if len(parts) == 4:
                return '.'.join(parts[:2]) + '.*.*'
            return '*.*.*.*'

        try:
            data = site_stats()
            v = visit_stats()
            data['today'] = v['today']
            data['uv'] = v['uv']
            data['week'] = v['week']
            data['regions'] = [{'region': r['region'] or '未知', 'c': r['c']}
                               for r in visit_regions(10)]
            data['top'] = [{'title': t['title'], 'slug': t['slug'], 'views': t['views'] or 0}
                           for t in top_posts(5)]
            data['daily'] = [{'d': d['d'].strftime('%m-%d'), 'c': d['c']} for d in visit_daily(30)]

            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("""SELECT COUNT(*) c, COUNT(DISTINCT ip) u FROM visits
                                   WHERE ts > CURDATE()""")
                    r = cur.fetchone()
                    data['today_views'], data['today_visitors'] = r['c'], r['u']
                    cur.execute("""SELECT COUNT(*) c, COUNT(DISTINCT ip) u FROM visits
                                   WHERE ts > DATE_FORMAT(NOW(), '%Y-%m-01')""")
                    r = cur.fetchone()
                    data['month_views'], data['month_visitors'] = r['c'], r['u']
                    cur.execute("SELECT COUNT(*) c FROM visits")
                    data['total_views'] = cur.fetchone()['c']
                    cur.execute("SELECT COUNT(DISTINCT ip) c FROM visits")
                    data['total_visitors'] = cur.fetchone()['c']
                    cur.execute("SELECT COALESCE(SUM(CHAR_LENGTH(body)),0) s FROM posts "
                                "WHERE draft=0 AND hidden=0 AND deleted=0")
                    data['words'] = int(cur.fetchone()['s'] or 0)
                    cur.execute("SELECT COUNT(*) c FROM messages WHERE is_public=1")
                    data['messages'] = cur.fetchone()['c']
                    cur.execute("""SELECT ip, MAX(region) region, COUNT(*) c, MAX(ts) last
                                   FROM visits GROUP BY ip ORDER BY c DESC LIMIT 10""")
                    data['top_ips'] = [{'ip': mask_ip(r['ip']), 'region': r['region'] or '未知',
                                        'c': r['c'],
                                        'last': r['last'].strftime('%Y-%m-%d') if r['last'] else ''}
                                       for r in cur.fetchall()]
                    # 每日独立访客（近 30 天）
                    cur.execute("""SELECT DATE_FORMAT(ts, '%%m-%%d') d, COUNT(DISTINCT ip) u FROM visits
                                   WHERE ts > NOW() - INTERVAL 30 DAY GROUP BY d""")
                    vd = {r['d']: r['u'] for r in cur.fetchall()}
                    cur.execute("""SELECT COUNT(*) c, categories FROM posts
                                   WHERE draft=0 AND hidden=0 AND deleted=0 GROUP BY categories""")
                    cat_count = {}
                    tag_count = {}
                    for r in cur.fetchall():
                        cats = [x.strip() for x in re.split(r'[,，]', r['categories'] or '') if x.strip()]
                        for x in cats:
                            cat_count[x] = cat_count.get(x, 0) + 1
                    data['categories'] = sorted([{'name': k, 'c': v_} for k, v_ in cat_count.items()],
                                                key=lambda x: -x['c'])[:8]
            finally:
                conn.close()

            # visitors_daily 按 daily 对齐
            data['daily'] = [{'d': d['d'], 'views': d['c'], 'visitors': vd.get(d['d'], 0)}
                             for d in data['daily']]

            body = json.dumps(data, ensure_ascii=False)
        except Exception:
            body = '{}'
        self.send(200, body, ctype='application/json',
                  extra=[('Access-Control-Allow-Origin', '*'),
                         ('Cache-Control', 'no-store')])
        return None

    def handle_announcement_save(self):
        form, _ = self.read_form()
        site = load_site()
        site['announcement_on'] = '1' if form.get('announcement_on') == '1' else '0'
        site['announcement'] = (form.get('announcement') or '').strip()[:80]
        save_site(site)
        self.log_action('announcement', site.get('announcement') or '公告条',
                        '开' if site['announcement_on'] == '1' else '关')
        trigger_sync()
        return self.redirect('/admin/settings?msg=' + quote('OK公告条已保存'))

    def handle_trash_restore(self):
        form, _ = self.read_form()
        slug = safe_slug(form.get('slug') or '')
        if not slug:
            return self.redirect('/admin/trash?msg=' + quote('ER参数不对'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE posts SET deleted=0, hidden=0, deleted_at=NULL WHERE slug=%s AND deleted=1",
                            (slug,))
        finally:
            conn.close()
        self.log_action('trash-restore', slug, '从回收站恢复')
        trigger_sync()
        return self.redirect('/admin/trash?msg=' + quote('OK已恢复「%s」' % slug))

    def handle_trash_delete(self):
        form, _ = self.read_form()
        slug = safe_slug(form.get('slug') or '')
        if not slug:
            return self.redirect('/admin/trash?msg=' + quote('ER参数不对'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM posts WHERE slug=%s AND deleted=1", (slug,))
        finally:
            conn.close()
        self.log_action('trash-delete', slug, '彻底删除')
        return self.redirect('/admin/trash?msg=' + quote('OK已彻底删除'))

    def handle_trash_clear(self):
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM posts WHERE deleted=1")
        finally:
            conn.close()
        self.log_action('trash-clear', '回收站', '清空')
        return self.redirect('/admin/trash?msg=' + quote('OK回收站已清空'))

    def handle_accounts_add(self):
        form, _ = self.read_form()
        username = (form.get('username') or '').strip()
        pwd = str(form.get('password') or '')
        role = form.get('role') or 'readonly'
        if role not in ('admin', 'readonly'):
            role = 'readonly'
        if not re.match(r'^[a-zA-Z0-9_-]{2,20}$', username) or username.lower() == 'logout':
            return self.redirect('/admin/accounts?msg=' + quote('ER用户名需 2-20 位字母数字或 _ -'))
        if len(pwd) < 3:
            return self.redirect('/admin/accounts?msg=' + quote('ER密码至少 3 位'))
        salt = os.urandom(16).hex()
        conn = db()
        try:
            with conn.cursor() as cur:
                try:
                    cur.execute("INSERT INTO users (username, password_hash, salt, role) VALUES (%s,%s,%s,%s)",
                                (username, hash_pwd(pwd, salt), salt, role))
                except Exception:
                    return self.redirect('/admin/accounts?msg=' + quote('ER用户名已存在'))
        finally:
            conn.close()
        self.log_action('account-add', username, '新增%s账户' % ('管理员' if role == 'admin' else '只读'))
        return self.redirect('/admin/accounts?msg=' + quote('OK已添加 %s' % username))

    def handle_accounts_delete(self):
        form, _ = self.read_form()
        uid = form.get('id') or ''
        if not uid.isdigit():
            return self.redirect('/admin/accounts?msg=' + quote('ER参数不对'))
        uid = int(uid)
        if uid == getattr(_ctx, 'uid', 0):
            return self.redirect('/admin/accounts?msg=' + quote('ER不能删除当前登录的账户'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE id=%s", (uid,))
                user = cur.fetchone()
                if not user:
                    return self.redirect('/admin/accounts?msg=' + quote('ER账户不存在'))
                if user['username'] == 'root':
                    return self.redirect('/admin/accounts?msg=' + quote('ERroot 是初始账户，不能删除'))
                cur.execute("DELETE FROM users WHERE id=%s", (uid,))
        finally:
            conn.close()
        self.log_action('account-delete', user['username'], '删除账户')
        return self.redirect('/admin/accounts?msg=' + quote('OK已删除 %s' % user['username']))

    def handle_accounts_reset(self):
        form, _ = self.read_form()
        uid = form.get('id') or ''
        pwd = str(form.get('password') or '')
        if not uid.isdigit() or len(pwd) < 3:
            return self.redirect('/admin/accounts?msg=' + quote('ER密码至少 3 位'))
        uid = int(uid)
        salt = os.urandom(16).hex()
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT username FROM users WHERE id=%s", (uid,))
                user = cur.fetchone()
                if not user:
                    return self.redirect('/admin/accounts?msg=' + quote('ER账户不存在'))
                cur.execute("UPDATE users SET password_hash=%s, salt=%s WHERE id=%s",
                            (hash_pwd(pwd, salt), salt, uid))
        finally:
            conn.close()
        self.log_action('account-reset', user['username'], '重置密码')
        return self.redirect('/admin/accounts?msg=' + quote('OK已重置 %s 的密码' % user['username']))

    def handle_likes_clear(self):
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM post_likes")
        finally:
            conn.close()
        self.log_action('likes-clear', '点赞记录', '清空')
        return self.redirect('/admin/likes?msg=' + quote('OK已清空'))

    def handle_messages_settings_save(self):
        form, _ = self.read_form()
        site = load_site()
        site['messages_enabled'] = '1' if form.get('messages_enabled') == '1' else '0'
        site['sensitive_filter'] = '1' if form.get('sensitive_filter') == '1' else '0'
        site['sensitive_words'] = (form.get('sensitive_words') or '').strip()[:2000]
        save_site(site)
        self.log_action('messages-settings', '留言设置',
                        '留言功能%s · 过滤%s · %d 个词'
                        % ('开' if site['messages_enabled'] == '1' else '关',
                           '开' if site['sensitive_filter'] == '1' else '关',
                           len([w for w in re.split(r'[\n,，;；\s]+', site['sensitive_words']) if w.strip()])))
        return self.redirect('/admin/messages?msg=' + quote('OK留言设置已保存'))

    def handle_message_toggle(self):
        form, _ = self.read_form()
        pid = (form.get('id') or '').strip()
        if not pid.isdigit():
            return self.redirect('/admin/messages?msg=' + quote('ER参数不对'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE messages SET is_public = 1 - is_public WHERE id=%s", (int(pid),))
        finally:
            conn.close()
        self.log_action('message-toggle', pid, '切换可见')
        return self.redirect('/admin/messages?msg=' + quote('OK已切换'))

    def handle_message_delete(self):
        form, _ = self.read_form()
        pid = (form.get('id') or '').strip()
        if not pid.isdigit():
            return self.redirect('/admin/messages?msg=' + quote('ER参数不对'))
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM messages WHERE id=%s", (int(pid),))
        finally:
            conn.close()
        self.log_action('message-delete', pid, '删除留言')
        return self.redirect('/admin/messages?msg=' + quote('OK已删除'))

    def handle_messages_get(self):
        """前台公开接口：已通过审核的留言，不含 IP 等隐私；附带留言功能开关状态"""
        data = [{'id': m['id'], 'name': m['name'] or '匿名',
                 'content': m['content'], 'time': m['time'],
                 'region': m['region'] or ''}
                for m in list_messages(100, only_public=True)]
        site = load_site()
        self.send(200, json.dumps({'messages': data,
                                   'enabled': site.get('messages_enabled', '1') == '1'},
                                  ensure_ascii=False),
                  ctype='application/json', extra=[('Cache-Control', 'no-store')])
        return None

    def handle_messages_post(self):
        """前台留言：功能开关 + 限长 + 同 IP 60 秒一条 + 敏感词过滤"""
        try:
            site = load_site()
            if site.get('messages_enabled', '1') != '1':
                return self.send(200, json.dumps(
                    {'ok': 0, 'error': '留言功能维护中，暂时无法留言'}),
                    ctype='application/json')
            form, _ = self.read_form()
            name = (form.get('name') or '').strip()[:20]
            content = (form.get('content') or '').strip()[:500]
            ip = self.ip()[:64]
            if not content:
                return self.send(200, json.dumps({'ok': 0, 'error': '留言内容不能为空'}),
                                 ctype='application/json')
            # 敏感词过滤：开关在后台留言板页
            if site.get('sensitive_filter') == '1':
                words = [w.strip().lower() for w in
                         re.split(r'[\n,，;；\s]+', site.get('sensitive_words') or '') if w.strip()]
                if words:
                    target = (name + ' ' + content).lower()
                    hit = [w for w in words if w in target]
                    if hit:
                        self.log_action('message-block', '留言板', '命中敏感词被拦截', ok=False)
                        return self.send(200, json.dumps(
                            {'ok': 0, 'error': '留言包含不允许的内容，请修改后再发'}),
                            ctype='application/json')
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("""SELECT COUNT(*) c FROM messages
                                   WHERE ip=%s AND ts > NOW() - INTERVAL 60 SECOND""", (ip,))
                    if cur.fetchone()['c'] > 0:
                        return self.send(200, json.dumps(
                            {'ok': 0, 'error': '说得太快啦，休息一分钟再留言'}),
                            ctype='application/json')
                    region = ip_location(ip)[0]
                    cur.execute("""INSERT INTO messages (name, content, ip, ua, region)
                                   VALUES (%s,%s,%s,%s,%s)""",
                                (name or '匿名', content, ip,
                                 (self.headers.get('User-Agent') or '')[:300], region[:64]))
            finally:
                conn.close()
            return self.send(200, json.dumps({'ok': 1}), ctype='application/json')
        except Exception:
            return self.send(200, json.dumps({'ok': 0, 'error': '留言失败，稍后再试'}),
                             ctype='application/json')

    def handle_sys(self):
        try:
            body = json.dumps(sysinfo_snapshot())
        except Exception:
            body = '{}'
        self.send(200, body, ctype='application/json', extra=[('Cache-Control', 'no-store')])
        return None

    def handle_visits_clear(self):
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM visits")
        finally:
            conn.close()
        self.log_action('visits-clear', '访客记录', '清空')
        return self.redirect('/admin/visits?msg=' + quote('OK已清空'))

    def handle_logs_export(self):
        records = read_audit(5000)
        buf = io.StringIO()
        buf.write('时间,操作,对象,详情,结果,来源\n')
        for r in records:
            row = [r.get('time', ''), ACTION_LABELS.get(r.get('action'), r.get('action', '')),
                   r.get('target', ''), r.get('detail', ''),
                   '成功' if r.get('ok') else '失败', r.get('ip', '')]
            row = ['"' + str(c).replace('"', '""') + '"' for c in row]
            buf.write(','.join(row) + '\n')
        data = buf.getvalue().encode('utf-8-sig')
        name = 'logs-%s.csv' % datetime.now().strftime('%Y%m%d-%H%M')
        self.send(200, data, ctype='text/csv; charset=utf-8', extra=[
            ('Content-Disposition', 'attachment; filename="%s"' % name)])
        return None

    def handle_hit(self):
        """前台埋点：文章阅读量 +1（同 IP + 同文章 24 小时内只计一次，服务端防刷）"""
        try:
            form, _ = self.read_form()
            slug = str(form.get('slug') or '').strip()[:120]
            ip = self.ip()[:64]
            if not slug:
                return self.send(200, '{"ok":0}', ctype='application/json')
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("""SELECT 1 FROM views_log
                                   WHERE slug=%s AND ip=%s AND ts > NOW() - INTERVAL 24 HOUR
                                   LIMIT 1""", (slug, ip))
                    dup = bool(cur.fetchone())
                    if not dup:
                        cur.execute("UPDATE posts SET views = views + 1 WHERE slug=%s", (slug,))
                        cur.execute("INSERT INTO views_log (slug, ip) VALUES (%s,%s)", (slug, ip))
                        # 顺手清理 7 天前的去重记录，表不会越长越大
                        cur.execute("DELETE FROM views_log WHERE ts < NOW() - INTERVAL 7 DAY")
            finally:
                conn.close()
            return self.send(200, '{"ok":1}', ctype='application/json')
        except Exception:
            return self.send(200, '{"ok":0}', ctype='application/json')

    def handle_views(self):
        """前台批量取全部已发布文章的阅读量/点赞数：{slug: {views, likes}}"""
        try:
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT slug, views, likes FROM posts WHERE draft=0 AND hidden=0 AND deleted=0")
                    data = {r['slug']: {'views': int(r['views'] or 0),
                                        'likes': int(r['likes'] or 0)} for r in cur.fetchall()}
            finally:
                conn.close()
            body = json.dumps(data, ensure_ascii=False)
        except Exception:
            body = '{}'
        self.send(200, body, ctype='application/json', extra=[('Cache-Control', 'no-store')])
        return None

    def handle_like_get(self):
        """前台查询文章互动数据：点赞数、当前 IP 是否已赞、阅读量"""
        query = parse_qs(urlparse(self.path).query)
        slug = (query.get('slug', [''])[0]).strip()[:120]
        ip = self.ip()[:64]
        out = {'likes': 0, 'views': 0, 'liked': False}
        try:
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT likes, views FROM posts WHERE slug=%s", (slug,))
                    row = cur.fetchone()
                    if row:
                        out['likes'] = int(row['likes'] or 0)
                        out['views'] = int(row['views'] or 0)
                    cur.execute("""SELECT 1 FROM post_likes
                                   WHERE slug=%s AND ip=%s AND ts > NOW() - INTERVAL 24 HOUR
                                   LIMIT 1""", (slug, ip))
                    out['liked'] = bool(cur.fetchone())
            finally:
                conn.close()
        except Exception:
            pass
        self.send(200, json.dumps(out), ctype='application/json',
                  extra=[('Cache-Control', 'no-store')])
        return None

    def handle_like(self):
        """前台点赞：同 IP + 同文章 24 小时内只计一次（服务端防刷）"""
        try:
            form, _ = self.read_form()
            slug = str(form.get('slug') or '').strip()[:120]
            ip = self.ip()[:64]
            if not slug:
                return self.send(200, '{"ok":0}', ctype='application/json')
            conn = db()
            try:
                with conn.cursor() as cur:
                    cur.execute("""SELECT 1 FROM post_likes
                                   WHERE slug=%s AND ip=%s AND ts > NOW() - INTERVAL 24 HOUR
                                   LIMIT 1""", (slug, ip))
                    dup = bool(cur.fetchone())
                    if not dup:
                        cur.execute("UPDATE posts SET likes = likes + 1 WHERE slug=%s", (slug,))
                        cur.execute("INSERT INTO post_likes (slug, ip, ua) VALUES (%s,%s,%s)",
                                    (slug, ip, (self.headers.get('User-Agent') or '')[:300]))
                    cur.execute("SELECT likes FROM posts WHERE slug=%s", (slug,))
                    row = cur.fetchone()
            finally:
                conn.close()
            likes = int(row['likes'] or 0) if row else 0
            return self.send(200, json.dumps({'ok': 1, 'likes': likes, 'dedup': dup}),
                             ctype='application/json')
        except Exception:
            return self.send(200, '{"ok":0}', ctype='application/json')

    def handle_logs_clear(self):
        conn = db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM audit")
        finally:
            conn.close()
        self.log_action('logs-clear', '操作日志', '清空')
        return self.redirect('/admin/logs?msg=' + quote('OK已清空'))

    def handle_upload(self):
        try:
            return self._handle_upload()
        except Exception:
            import traceback
            with io.open('/tmp/upload-err.log', 'a', encoding='utf-8') as ef:
                ef.write(traceback.format_exc() + '\n---\n')
            return self.send(500, json.dumps({'error': '上传失败'}),
                             ctype='application/json')

    def _handle_upload(self):
        form, fs = self.read_form()
        fileitem = fs['file'] if (fs is not None and 'file' in fs) else None
        if fileitem is None or getattr(fileitem, 'file', None) is None:
            return self.send(400, json.dumps({'error': '没有文件'}), ctype='application/json')

        name = os.path.basename(getattr(fileitem, 'filename', '') or 'image.png')
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMAGE_EXT:
            return self.send(400, json.dumps({'error': '只支持图片'}), ctype='application/json')

        month = datetime.now().strftime('%Y%m')
        folder = os.path.join(UPLOADS, month)
        if not os.path.isdir(folder):
            os.makedirs(folder)

        safe_name = hashlib.md5((name + str(time.time())).encode()).hexdigest()[:10] + ext
        dest = os.path.join(folder, safe_name)
        with open(dest, 'wb') as f:
            shutil.copyfileobj(fileitem.file, f)

        try:
            before = os.path.getsize(dest)
            tmp = dest + '.tmp' + ext
            subprocess.run(['convert', dest, '-resize', '1600x1600>',
                            '-quality', '82', '-strip', tmp],
                           timeout=40, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.exists(tmp) and 0 < os.path.getsize(tmp) < before:
                os.replace(tmp, dest)
            elif os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass

        self.log_action('upload', name, '%s' % human_size(os.path.getsize(dest)))
        trigger_sync()
        return self.send(200, json.dumps({'url': '/uploads/%s/%s' % (month, safe_name)}),
                         ctype='application/json')


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    for d in (PAN_DIR, PAN_TMP):
        if not os.path.isdir(d):
            try:
                os.makedirs(d)
            except OSError:
                pass
    ensure_pan_table()
    srv = ThreadedHTTPServer(('127.0.0.1', 8080), Handler)
    print('[admin] http://127.0.0.1:8080')
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
