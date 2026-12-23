# 层 · 个人博客系统（完善版）

一个从零手写的全栈个人博客套件：**Hugo 静态前台 + Python 标准库后台 + MySQL + Nginx**。

> 仓库不含服务器地址、数据库与任何密钥；所有截图来自实际运行界面，按本文即可自行部署复刻。

## 界面预览

**首页**（长导航 + 实时在线人数 + 动态标签 + 文章列表）

![首页](docs/screenshots/home.png)

**数据统计**（站点/访问统计、脱敏 IP 排行、7/14/30 天趋势、分类分布）

![统计](docs/screenshots/stats.png)

**留言板**（风景弹幕背景 + 液态玻璃留言规则 + IP 属地）

![留言板](docs/screenshots/guestbook.png)

**项目详情**（真实运行截图画廊 + 图文介绍）

![项目详情](docs/screenshots/project.png)

**后台登录**（晨雾山谷背景）

![后台登录](docs/screenshots/admin-login.png)

## 完善版增加的模块

| 模块 | 主要内容 |
| --- | --- |
| 实时在线人数 | 导航栏绿色徽标 10 秒心跳刷新，后台仪表盘同步显示 |
| 统计大屏 | 站点/访问双统计卡、脱敏 IP Top10、7/14/30 天访问趋势、分类分布饼图（ECharts 本地化） |
| 笔记与项目 | 发布与更新双时间、置顶、封面图、项目创建时间、拖拽排序、回收站、项目成果画廊 |
| 互动留言 | 弹幕 + 风景背景、留言规则、敏感词过滤开关、留言总开关、IP 属地、点赞防刷 |
| 网盘资源 | 12GB 配额环图、月度下载上限、Referer 防盗链、下载日志、分页排序与批量删除 |
| 安全与权限 | 管理员/只读双账户、账户管理、登录爆破锁定、操作审计、点赞/阅读 IP 去重 |
| 视觉与适配 | 深色侧栏、液态玻璃、Inter 字体、Bootstrap Icons、animate.css、手机浏览器适配、无障碍焦点 |

## 目录结构

```
admin/       Python 后台源码（admin.py）与静态资源（含本地化 ECharts、图标、字体）
blog/        Hugo 站点源码（模板、样式、脚本、Markdown 内容）
assets-src/  背景图源文件
docs/        README 截图
deploy.sh    一键同步并构建发布
```

## 技术栈

- 前台：Hugo、Go 模板、原生 CSS/JS、本地化 ECharts / Bootstrap Icons / Inter
- 后台：Python 3 标准库 HTTPServer + pymysql，无 Web 框架
- 存储：MySQL 8.0
- 部署：Nginx 反向代理 + 静态托管

## 部署概要

1. 安装 MySQL 8.0 并创建数据库；首次启动 `admin.py` 会自动建表
2. 在服务器准备凭证（**不入库**）：`/opt/boke-admin/config.json`（`secret`、`salt`、`password_hash`）与 `/opt/boke-admin/db.pass`
3. 通过环境变量设置初始账户后启动后台（账户建成后可移除）：
   ```bash
   BOKE_ROOT_PASS=<管理员密码> BOKE_READONLY_PASS=<只读密码> python3 admin.py
   ```
4. Nginx 将 `/admin/` 反代到 `127.0.0.1:8080`，静态目录指向 `blog/public/`
5. 设置 `BOKE_HOST`（服务器 SSH 别名）与 `HUGO_BASEURL`（站点地址）后运行 `./deploy.sh`

> 依赖：`pip install pymysql`
