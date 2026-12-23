#!/usr/bin/env bash
# 同步「模板 / 样式 / 单页」到服务器，并在服务器上构建发布
#
# 同步范围说明：
#   - content/posts 不同步 —— 文章以后台（/admin/）为准
#   - data/site.json、data/changelog.json 不同步 —— 由后台管理，避免被本地旧数据覆盖
set -euo pipefail
BOKE_HOST=${BOKE_HOST:?请先设置服务器 SSH 别名环境变量 BOKE_HOST}
cd "$(dirname "$0")/blog"

tar czf - layouts assets static hugo.toml content/*.md | ssh "$BOKE_HOST" '
  tar xzf - -C /opt/boke-site &&
  cd /opt/boke-site &&
  hugo --minify --cleanDestinationDir -d /var/www/boke
'

echo "✅ 已发布（构建在服务器完成）"
