---
title: "这个站是怎么搭起来的"
date: 2026-10-30T16:00:00+08:00
draft: false
tags: ["建站", "Hugo", "Nginx", "CSS"]
categories: ["折腾记录"]
series: ["把博客搭起来"]
description: "从一台上不了台面的小服务器，到一个有毛玻璃效果的博客：技术选型、实现细节和踩到的坑。"
---

## 为什么不用 WordPress

手里只有一台 2 核 2G 的机器。这个配置跑 MySQL + PHP 是能跑，但内存会一直贴着上限走，稍微来点并发就开始换页。

| 方案 | 常驻内存 | 有没有后台 | 适合什么 |
| --- | --- | --- | --- |
| 静态站（Hugo + Nginx） | 十几 MB | 没有，本地写作 | 以写为主，流量不大 |
| WordPress（LNMP） | 400 MB 起 | 有图形后台 | 要网页端管理、要插件生态 |

静态站还有个隐性好处：文章是纯 Markdown，哪天换服务器，打包拷走就行，不会被数据库绑死。

## 三层，各管各的

整个站就三部分，职责分得很干净：

```text
Hugo          把 Markdown 变成 HTML（构建期）
Nginx         把 HTML 发出去（运行期）
CSS           玻璃和光斑（浏览器里）
```

没有前端框架，没有数据库，没有后台。页面是构建时生成的静态文件，服务器只负责读文件、回响应。

## 毛玻璃怎么做的

效果看着玄，原理就一句：**让元素半透明，再模糊它背后的东西**。

```css
.glass {
  background: rgba(255, 255, 255, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.78);
  -webkit-backdrop-filter: blur(22px) saturate(180%);
  backdrop-filter: blur(22px) saturate(180%);
}
```

`backdrop-filter` 是关键那一行。`blur()` 的值决定糊的程度，`saturate()` 是让透过去的颜色更艳一点——不加这一项，玻璃会显得发灰、发脏。

但光有模糊还不够。如果背景是一块纯色，模糊前后视觉上没区别，看不出"玻璃感"。所以背景得先有东西：

```css
.glow {
  position: fixed;
  border-radius: 50%;
  filter: blur(90px);
  opacity: 0.7;
  z-index: 0;
}

.glow-1 { background: radial-gradient(circle, #9fb9ff, transparent 70%); }
```

页面上叠了三个这样的光斑（蓝、粉、青），都是 `position: fixed`，滚动时不动。玻璃卡片浮在它们上面，`backdrop-filter` 就把光斑的颜色揉开再透过——这才是那个"磨砂"的观感。

两个容易踩的点：

> **一、光斑要在玻璃下面。** 玻璃元素必须在不透明层之上，否则 `backdrop-filter` 模糊的是空气。
>
> **二、`backdrop-filter` 很吃性能。** 大面积使用会掉帧，尤其在低端手机上。所以只在卡片和导航上用，正文区域保持普通背景。

## 部署

写文章 → 构建 → 推上去，中间用一条脚本串起来：

```bash
#!/usr/bin/env bash
set -euo pipefail

hugo --minify --cleanDestinationDir

cd public
tar czf - . | ssh myserver \
  'rm -rf /var/www/site && mkdir -p /var/www/site && tar xzf - -C /var/www/site'
```

`tar` 走 SSH 管道，比 `scp -r` 快，而且不用两边都装 rsync。`set -euo pipefail` 是保险：任何一步失败就停，不会出现"构建失败了但把旧站删了"这种事。

服务器那边 Nginx 只要一个配置块：

```nginx
server {
    listen 80 default_server;
    root /var/www/site;
    index index.html;

    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;

    location ~* \.(css|js|png|jpg|svg|woff2)$ {
        expires 7d;
    }
}
```

## 踩到的坑

装完 Nginx 访问一直是默认测试页，查了半天：

```text
nginx: [warn] conflicting server name "_" on 0.0.0.0:80, ignored
```

原因是 `nginx.conf` 主配置里自带了一个 `server` 块，和新写的站点抢同一个 `default_server`。它被标成 `ignored`，实际上先加载的那个反而生效了。把主配置里原有的 `server` 块注释掉，问题消失。

这个 `warn` 很容易被当成"无害提示"忽略掉。教训是：`nginx -t` 的输出要一字一句看，`ignored` 往往意味着你的配置没生效。

## 还剩什么

- 还没接评论，先空着
- 没域名，暂时用 IP 访问，自然也没有 HTTPS
- 文章多了要加分页

先这样，能用就行。
