# 层 · 个人博客系统

一个从零手写的个人博客套件：Hugo 静态前台 + Python 标准库后台 + MySQL + Nginx。包含网盘、留言板弹幕、点赞防刷、实时统计、ECharts 图表、多账户权限等模块。

## 目录结构

```
blog/        Hugo 站点源码（模板、样式、脚本、内容）
admin/       Python 后台（admin.py + 静态资源）
deploy.sh    一键同步并构建发布
.gitignore   排除生成物与运行时密钥
```

## 技术栈

- 前台：Hugo、Go 模板、原生 CSS/JS、本地化 ECharts / Bootstrap Icons / Inter
- 后台：Python 3 标准库 HTTPServer + pymysql，无 Web 框架
- 存储：MySQL 8.0
- 部署：Nginx 反向代理 + 静态托管

## 主要模块

- 文章：Markdown 编辑、粘贴截图直传、封面图、置顶、双时间、回收站、拖拽排序
- 网盘：12GB 配额、月度下载上限、Referer 防盗链、下载日志、图片在线预览
- 互动：点赞（IP 24h 去重）、阅读量、留言板（敏感词过滤、IP 属地、弹幕）、实时在线人数
- 数据：访问统计、脱敏 IP 排行、7/14/30 天趋势、服务器圆盘仪表与实时带宽
- 账户：管理员 / 只读双角色、账户管理、登录爆破锁定、操作审计

## 部署概要

1. 安装 MySQL 8.0，建库并导入表结构（首次启动 `admin.py` 自动建表）
2. 配置服务器凭证（**不要提交到仓库**）：
   - `/opt/boke-admin/config.json`：`secret`、`salt`、`password_hash`
   - `/opt/boke-admin/db.pass`：数据库密码
3. 首次初始化账户时通过环境变量传入初始密码：
   ```bash
   BOKE_ROOT_PASS=<管理员密码> BOKE_READONLY_PASS=<只读密码> python3 admin.py
   ```
   账户建好后环境变量可移除，后续密码在后台修改。
4. Nginx 将 `/admin/` 反代到 `127.0.0.1:8080`，静态目录指向 `blog/public/`
5. 修改 `deploy.sh` 中的 SSH 主机别名与发布目录后运行 `./deploy.sh`

> 仓库不含数据库、网盘文件、上传图片与任何凭证；这些运行时数据保存在服务器本地。
