(function () {
  'use strict';

  var root = document.documentElement;

  /* ---------- 主题切换 ---------- */
  function isDark() {
    return root.dataset.theme === 'dark';
  }

  var toggle = document.querySelector('.theme-toggle');
  if (toggle) {
    toggle.addEventListener('click', function () {
      var next = isDark() ? 'light' : 'dark';
      root.dataset.theme = next;
      try { localStorage.setItem('theme', next); } catch (e) {}
      toggle.setAttribute('aria-label', next === 'dark' ? '切到浅色' : '切到深色');
    });
  }

  var mq = window.matchMedia('(prefers-color-scheme: dark)');
  if (mq.addEventListener) {
    mq.addEventListener('change', function (e) {
      var saved = null;
      try { saved = localStorage.getItem('theme'); } catch (err) {}
      if (!saved) root.dataset.theme = e.matches ? 'dark' : 'light';
    });
  }

  /* ---------- 阅读进度 ---------- */
  var bar = document.querySelector('.progress');
  if (bar) {
    var tick = function () {
      var h = document.documentElement.scrollHeight - window.innerHeight;
      var p = h > 0 ? (window.scrollY / h) * 100 : 0;
      bar.style.width = (p > 100 ? 100 : p < 0 ? 0 : p) + '%';
    };
    window.addEventListener('scroll', tick, { passive: true });
    window.addEventListener('resize', tick);
    tick();
  }

  /* ---------- 回到顶部 ---------- */
  var totop = document.querySelector('.totop');
  if (totop) {
    var onScroll = function () {
      if (window.scrollY > 460) totop.classList.add('show');
      else totop.classList.remove('show');
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
    totop.addEventListener('click', function () {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
  }

  /* ---------- 代码复制 ---------- */
  var blocks = document.querySelectorAll('.content .highlight, .content pre');
  Array.prototype.forEach.call(blocks, function (block) {
    if (block.parentNode && block.parentNode.classList.contains('code-wrap')) return;

    var pre = block.tagName === 'PRE' ? block : block.querySelector('pre');
    if (!pre) return;

    var wrap = document.createElement('div');
    wrap.className = 'code-wrap';
    block.parentNode.insertBefore(wrap, block);
    wrap.appendChild(block);

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'copy-btn';
    btn.textContent = '复制';

    btn.addEventListener('click', function () {
      var text = pre.innerText;

      function done() {
        btn.textContent = '已复制';
        btn.classList.add('done');
        setTimeout(function () {
          btn.textContent = '复制';
          btn.classList.remove('done');
        }, 1600);
      }

      function fallback() {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); done(); } catch (e) {}
        document.body.removeChild(ta);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, fallback);
      } else {
        fallback();
      }
    });

    wrap.appendChild(btn);
  });

  /* ---------- 目录折叠 ---------- */
  var toc = document.querySelector('[data-toc]');
  if (toc) {
    var tocBtn = toc.querySelector('.toc-toggle');
    var setToc = function (v) {
      toc.classList.toggle('open', v);
      if (tocBtn) tocBtn.setAttribute('aria-expanded', v ? 'true' : 'false');
    };
    setToc(window.matchMedia('(min-width: 900px)').matches);
    if (tocBtn) {
      tocBtn.addEventListener('click', function () {
        setToc(!toc.classList.contains('open'));
      });
    }
  }

  /* ---------- 首页统计：访问量从后台取 ---------- */
  (function () {
    var el = document.getElementById('statVisits');
    if (!el) return;
    fetch('/admin/api/stats')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && typeof d.visits !== 'undefined') el.textContent = d.visits;
      })
      .catch(function () {});
  })();

  /* ---------- 访客记录（每次打开页面记一条，后端 5 分钟内同页去重） ---------- */
  (function () {
    try {
      var fd = new FormData();
      fd.append('path', location.pathname);
      fd.append('ref', document.referrer || '');
      if (navigator.sendBeacon) {
        navigator.sendBeacon('/admin/api/visit', fd);
      } else {
        fetch('/admin/api/visit', { method: 'POST', body: fd, keepalive: true })
          .catch(function () {});
      }
    } catch (e) {}
  })();

  /* ---------- 入场动画 ---------- */
  (function () {
    var els = document.querySelectorAll('.reveal');
    if (!els.length) return;

    function showAll() {
      for (var i = 0; i < els.length; i++) els[i].classList.add('in');
    }

    try {
      if (!('IntersectionObserver' in window)) { showAll(); return; }
      var io = new IntersectionObserver(function (entries) {
        entries.forEach(function (e) {
          if (e.isIntersecting) {
            e.target.classList.add('in');
            io.unobserve(e.target);
          }
        });
      }, { threshold: 0.1, rootMargin: '0px 0px -30px 0px' });
      for (var i = 0; i < els.length; i++) io.observe(els[i]);
      // 兜底：3 秒后仍未触发的全部显示
      setTimeout(showAll, 3000);
    } catch (err) {
      showAll();
    }
  })();

  /* ---------- 玻璃镜面高光跟随指针 ---------- */
  if (window.matchMedia('(hover: hover) and (pointer: fine)').matches) {
    var glasses = document.querySelectorAll('.glass');
    Array.prototype.forEach.call(glasses, function (el) {
      el.addEventListener('pointermove', function (e) {
        var r = el.getBoundingClientRect();
        if (!r.width || !r.height) return;
        el.style.setProperty('--mx', ((e.clientX - r.left) / r.width * 100).toFixed(1) + '%');
        el.style.setProperty('--my', ((e.clientY - r.top) / r.height * 100).toFixed(1) + '%');
      }, { passive: true });
    });
  }


  /* ---------- 命令面板（Ctrl / Cmd + K） ---------- */
  var cmdk = document.getElementById('cmdk');
  if (cmdk) {
    var cmdInput = document.getElementById('cmdk-input');
    var cmdList = document.getElementById('cmdk-list');
    var cmdCount = document.getElementById('cmdk-count');
    var pages = [
      { t: '首页', u: '/', k: '页面' },
      { t: '笔记', u: '/posts/', k: '页面' },
      { t: '归档', u: '/archives/', k: '页面' },
      { t: '项目', u: '/projects/', k: '页面' },
      { t: '标签', u: '/tags/', k: '页面' },
      { t: '统计', u: '/stats/', k: '页面' },
      { t: '关于', u: '/about/', k: '页面' }
    ];
    var posts = [];
    var items = [];
    var active = 0;

    var escHtml = function (x) {
      return String(x).replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
    };

    fetch('/index.json').then(function (r) { return r.json(); }).then(function (d) {
      posts = d.map(function (x) { return { t: x.title, u: x.url, k: '文章', d: x.date }; });
      if (!cmdk.hidden) render();
    }).catch(function () {});

    function build(q) {
      q = (q || '').trim().toLowerCase();
      var list = pages.concat(posts);
      if (q) {
        list = list.filter(function (x) { return x.t.toLowerCase().indexOf(q) > -1; });
      } else {
        list = pages.concat(posts.slice(0, 5));
      }
      return list.slice(0, 30);
    }

    function render() {
      items = build(cmdInput.value);
      active = 0;
      if (cmdCount) cmdCount.textContent = items.length;
      cmdList.innerHTML = items.map(function (x, i) {
        return '<li class="cmdk-item' + (i === 0 ? ' is-active' : '') + '" data-url="' + x.u + '">' +
          '<span class="ci-kind">' + x.k + '</span>' +
          '<span class="ci-title">' + escHtml(x.t) + '</span>' +
          (x.d ? '<span class="ci-date">' + x.d.slice(5) + '</span>' : '') +
          '</li>';
      }).join('');
    }

    function setActive(i) {
      var nodes = cmdList.querySelectorAll('.cmdk-item');
      if (!nodes.length) return;
      active = (i + nodes.length) % nodes.length;
      Array.prototype.forEach.call(nodes, function (n, idx) {
        n.classList.toggle('is-active', idx === active);
        if (idx === active && n.scrollIntoView) n.scrollIntoView({ block: 'nearest' });
      });
    }

    function openCmdk() {
      cmdk.hidden = false;
      document.body.style.overflow = 'hidden';
      cmdInput.value = '';
      render();
      setTimeout(function () { cmdInput.focus(); }, 30);
    }

    function closeCmdk() {
      cmdk.hidden = true;
      document.body.style.overflow = '';
    }

    document.addEventListener('keydown', function (e) {
      var meta = e.metaKey || e.ctrlKey;
      if (meta && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault();
        if (cmdk.hidden) openCmdk(); else closeCmdk();
        return;
      }
      if (cmdk.hidden) return;
      if (e.key === 'Escape') { e.preventDefault(); closeCmdk(); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); setActive(active + 1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(active - 1); }
      else if (e.key === 'Enter') {
        var node = cmdList.querySelector('.cmdk-item.is-active');
        if (node) { e.preventDefault(); location.href = node.getAttribute('data-url'); }
      }
    });

    Array.prototype.forEach.call(document.querySelectorAll('[data-cmdk-open]'), function (b) {
      b.addEventListener('click', openCmdk);
    });
    Array.prototype.forEach.call(document.querySelectorAll('[data-cmdk-close]'), function (b) {
      b.addEventListener('click', closeCmdk);
    });

    cmdInput.addEventListener('input', render);
    cmdList.addEventListener('click', function (e) {
      var li = e.target.closest ? e.target.closest('.cmdk-item') : null;
      if (li) location.href = li.getAttribute('data-url');
    });
    cmdList.addEventListener('mousemove', function (e) {
      var li = e.target.closest ? e.target.closest('.cmdk-item') : null;
      if (!li) return;
      var idx = Array.prototype.indexOf.call(cmdList.children, li);
      if (idx > -1 && idx !== active) setActive(idx);
    });
  }

  /* ---------- 图片灯箱 ---------- */
  Array.prototype.forEach.call(document.querySelectorAll('.content img'), function (img) {
    img.addEventListener('click', function () {
      var lb = document.createElement('div');
      lb.className = 'lightbox';
      var big = document.createElement('img');
      big.src = img.currentSrc || img.src;
      big.alt = img.alt || '';
      lb.appendChild(big);
      document.body.appendChild(lb);
      document.body.style.overflow = 'hidden';

      function shut() {
        if (lb.parentNode) lb.parentNode.removeChild(lb);
        document.body.style.overflow = '';
        document.removeEventListener('keydown', onKey);
      }
      function onKey(e) { if (e.key === 'Escape') shut(); }

      lb.addEventListener('click', shut);
      document.addEventListener('keydown', onKey);
    });
  });

  /* ---------- 实时在线人数（10 秒心跳） ---------- */
  (function () {
    var el = document.getElementById('navOnlineNum');
    if (!el) return;
    function pollOnline() {
      fetch('/admin/api/online', { cache: 'no-store' })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          if (d && typeof d.online === 'number') el.textContent = d.online;
        })
        .catch(function () {});
    }
    pollOnline();
    setInterval(pollOnline, 10000);
  })();

  /* ---------- 公告条 ---------- */
  (function () {
    var bar = document.getElementById('siteNotice');
    if (!bar) return;
    var key = 'notice:' + (bar.getAttribute('data-text') || '');
    try {
      if (localStorage.getItem(key) === '1') { bar.hidden = true; return; }
    } catch (e) {}
    var btn = document.getElementById('noticeClose');
    if (btn) btn.addEventListener('click', function () {
      bar.hidden = true;
      try { localStorage.setItem(key, '1'); } catch (e) {}
    });
  })();

  /* ---------- 导航滑动指示条 ---------- */
  (function () {
    var menu = document.querySelector('.menu');
    var slide = document.querySelector('.nav-slide');
    if (!menu || !slide) return;

    function move(el) {
      if (!el) { slide.classList.remove('on'); return; }
      slide.classList.add('on');
      slide.style.left = el.offsetLeft + 'px';
      slide.style.width = el.offsetWidth + 'px';
    }

    move(menu.querySelector('a.active'));

    Array.prototype.forEach.call(menu.querySelectorAll('a'), function (a) {
      a.addEventListener('click', function () { move(a); });
    });

    var rT;
    window.addEventListener('resize', function () {
      clearTimeout(rT);
      rT = setTimeout(function () { move(menu.querySelector('a.active')); }, 150);
    });
  })();

  /* ---------- 文章点赞 + 阅读量（状态以服务端为准） ---------- */
  (function () {
    var article = document.querySelector('article.article[data-slug]');
    var btn = document.getElementById('likeBtn');
    var cnt = document.getElementById('likeCount');
    var vc = document.getElementById('viewCount');

    if (article) {
      var slug = article.getAttribute('data-slug') || '';
      var label = btn ? btn.querySelector('span') : null;

      function flash(text) {
        if (!btn) return;
        btn.classList.add('thanks');
        if (label) label.textContent = text;
        setTimeout(function () {
          btn.classList.remove('thanks');
          if (label) label.textContent = btn.classList.contains('liked') ? '已赞' : '点赞';
        }, 1600);
      }

      function apply(d) {
        if (cnt && d.likes != null) cnt.textContent = d.likes;
        if (vc && d.views != null) vc.textContent = d.views;
        if (btn) {
          var on = !!d.liked || !!d.dedup;
          btn.classList.toggle('liked', on);
          if (label) label.textContent = on ? '已赞' : '点赞';
        }
      }

      if (slug) {
        fetch('/admin/api/like?slug=' + encodeURIComponent(slug))
          .then(function (r) { return r.json(); })
          .then(apply)
          .catch(function () { if (cnt) cnt.textContent = ''; });
      }

      if (btn) {
        btn.addEventListener('click', function () {
          if (!slug) return;
          btn.classList.add('liked');
          fetch('/admin/api/like', {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
            body: 'slug=' + encodeURIComponent(slug)
          })
            .then(function (r) { return r.json(); })
            .then(function (d) {
              apply(d);
              flash(d.dedup ? '已经赞过啦' : '感谢点赞 +1');
            })
            .catch(function () {
              btn.classList.remove('liked');
              flash('点赞失败，稍后再试');
            });
        });
      }
    }

    /* 列表页：批量填充每篇的阅读量 */
    var viewEls = document.querySelectorAll('[data-views]');
    if (viewEls.length) {
      fetch('/admin/api/views')
        .then(function (r) { return r.json(); })
        .then(function (d) {
          Array.prototype.forEach.call(viewEls, function (s) {
            var k = s.getAttribute('data-views');
            s.textContent = (d && d[k] ? d[k].views : 0) + ' 次阅读';
          });
        })
        .catch(function () {
          Array.prototype.forEach.call(viewEls, function (s) { s.textContent = ''; });
        });
    }
  })();

  /* ---------- 复制链接 ---------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-share]'), function (btn) {
    btn.addEventListener('click', function () {
      var url = location.href.split('#')[0];
      var label = btn.querySelector('span');

      function done() {
        btn.classList.add('is-done');
        if (label) label.textContent = '已复制';
        setTimeout(function () {
          btn.classList.remove('is-done');
          if (label) label.textContent = '复制链接';
        }, 1800);
      }

      function fallback() {
        var ta = document.createElement('textarea');
        ta.value = url;
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); done(); } catch (e) {}
        document.body.removeChild(ta);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(done, fallback);
      } else {
        fallback();
      }
    });
  });

  /* ---------- 阅读量埋点（每篇文章每个浏览器只记一次） ---------- */
  var art = document.querySelector('[data-slug]');
  if (art) {
    var slug = art.getAttribute('data-slug');
    var key = 'v:' + slug;
    var seen = false;
    try { seen = !!localStorage.getItem(key); } catch (e) {}
    if (!seen) {
      var fd = new FormData();
      fd.append('slug', slug);
      fetch('/admin/api/hit', { method: 'POST', body: fd, keepalive: true })
        .then(function () { try { localStorage.setItem(key, '1'); } catch (e) {} })
        .catch(function () {});
    }
  }

  /* ---------- 搜索 ---------- */
  var input = document.getElementById('search-input');
  if (input) {
    var results = document.getElementById('search-results');
    var hint = document.querySelector('.search-hint');
    var index = [];

    function esc(s) {
      return String(s).replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
    }

    function setHint(t) { if (hint) hint.textContent = t; }

    fetch('/index.json')
      .then(function (r) { return r.json(); })
      .then(function (d) {
        index = d;
        setHint('共 ' + d.length + ' 篇，输入关键词开始找');
        if (input.value.trim()) render();
      })
      .catch(function () { setHint('索引加载失败，刷新试试'); });

    function render() {
      var q = input.value.trim().toLowerCase();
      if (!q) {
        results.innerHTML = '';
        setHint('共 ' + index.length + ' 篇，输入关键词开始找');
        return;
      }

      var hits = index.filter(function (p) {
        var hay = (p.title + ' ' + (p.summary || '') + ' ' + (p.tags || []).join(' ')).toLowerCase();
        return hay.indexOf(q) > -1;
      }).slice(0, 20);

      setHint(hits.length ? '找到 ' + hits.length + ' 篇' : '没有匹配的内容');

      if (!hits.length) {
        results.innerHTML = '<div class="empty">换个词试试？</div>';
        return;
      }

      results.innerHTML = hits.map(function (p) {
        var s = p.summary || '';
        var i = s.toLowerCase().indexOf(q);
        var excerpt = i > -1 ? s.slice(Math.max(0, i - 24), i + 96) : s.slice(0, 104);
        return '<a class="result glass" href="' + p.url + '">' +
          '<h3>' + esc(p.title) + '</h3>' +
          '<p>' + esc(excerpt) + (s.length > excerpt.length ? '…' : '') + '</p>' +
          '</a>';
      }).join('');
    }

    var timer;
    input.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(render, 110);
    });

    var q0 = new URLSearchParams(location.search).get('q');
    if (q0) { input.value = q0; render(); }
    input.focus();
  }
})();
