#!/usr/bin/env bash
# 同步「模板 / 样式 / 单页」到服务器，并在服务器上构建发布
#
# 同步范围说明：
#   - content/posts 不同步 —— 文章以后台（/admin/）为准
#   - data/site.json、data/changelog.json 不同步 —— 由后台管理，避免被本地旧数据覆盖
set -euo pipefail
cd "$(dirname "$0")/blog"

tar czf - layouts assets static hugo.toml content/*.md | ssh ali-boke '
  tar xzf - -C /opt/boke-site &&
  cd /opt/boke-site &&
  hugo --minify --cleanDestinationDir -d /var/www/boke
'

echo "✅ 已发布 → http://8.156.39.1/"
