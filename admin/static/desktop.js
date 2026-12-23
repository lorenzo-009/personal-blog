(function () {
  'use strict';

  var layer = document.getElementById('winLayer');
  var tbTasks = document.getElementById('tbTasks');
  var startBtn = document.getElementById('btnStart');
  var startMenu = document.getElementById('startMenu');
  var clockEl = document.getElementById('clock');

  var wins = {};
  var zTop = 100;
  var openCount = 0;

  /* ---------- 时钟 ---------- */

  function tick() {
    if (!clockEl) return;
    var d = new Date();
    var p = function (n) { return n < 10 ? '0' + n : n; };
    clockEl.innerHTML = p(d.getHours()) + ':' + p(d.getMinutes()) +
      '<br>' + (d.getMonth() + 1) + '/' + d.getDate();
  }
  tick();
  setInterval(tick, 15000);

  /* ---------- 焦点 ---------- */

  function refresh() {
    var keys = Object.keys(wins);
    keys.forEach(function (k) {
      var w = wins[k];
      w.btn.classList.toggle('active', !w.el.classList.contains('min') && w.active);
    });
  }

  function focusWin(key) {
    var w = wins[key];
    if (!w) return;
    Object.keys(wins).forEach(function (k) { wins[k].active = false; });
    w.active = true;
    w.el.style.zIndex = ++zTop;
    w.el.classList.remove('min');
    refresh();
  }

  /* ---------- 打开窗口 ---------- */

  function openApp(key, title, url) {
    if (wins[key]) {
      focusWin(key);
      return;
    }

    var el = document.createElement('div');
    el.className = 'win';

    var vw = window.innerWidth;
    var vh = layer.clientHeight;
    var w = Math.min(920, Math.max(520, vw - 180));
    var h = Math.min(620, Math.max(360, vh - 90));
    var step = (openCount % 6) * 26;

    el.style.width = w + 'px';
    el.style.height = h + 'px';
    el.style.left = Math.max(16, Math.round((vw - w) / 2 + step - 50)) + 'px';
    el.style.top = Math.max(12, Math.round((vh - h) / 2 + step - 40)) + 'px';

    el.innerHTML =
      '<div class="win-bar">' +
        '<span class="win-title"></span>' +
        '<div class="win-btns">' +
          '<button type="button" data-act="min" title="最小化">&#8211;</button>' +
          '<button type="button" data-act="max" title="最大化">&#9723;</button>' +
          '<button type="button" data-act="close" title="关闭">&#10005;</button>' +
        '</div>' +
      '</div>' +
      '<div class="win-body"><iframe src="' + url + '" loading="lazy"></iframe></div>';

    el.querySelector('.win-title').textContent = title;
    layer.appendChild(el);

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'tb-task';
    btn.textContent = title;
    tbTasks.appendChild(btn);

    wins[key] = { el: el, btn: btn, active: true, maxed: false, prev: null };
    openCount++;

    // 拖动
    var bar = el.querySelector('.win-bar');
    bar.addEventListener('mousedown', function (e) {
      if (e.target.closest('button')) return;
      if (el.classList.contains('max')) return;
      focusWin(key);

      var sx = e.clientX;
      var sy = e.clientY;
      var ox = el.offsetLeft;
      var oy = el.offsetTop;

      function move(ev) {
        var nx = ox + ev.clientX - sx;
        var ny = oy + ev.clientY - sy;
        nx = Math.max(-w + 120, Math.min(vw - 120, nx));
        ny = Math.max(0, Math.min(vh - 40, ny));
        el.style.left = nx + 'px';
        el.style.top = ny + 'px';
      }

      function up() {
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
      }

      document.addEventListener('mousemove', move);
      document.addEventListener('mouseup', up);
      e.preventDefault();
    });

    // 窗口内点击置顶
    el.addEventListener('mousedown', function () { focusWin(key); });

    // 按钮
    el.querySelector('[data-act="min"]').addEventListener('click', function (e) {
      e.stopPropagation();
      el.classList.add('min');
      wins[key].active = false;
      refresh();
    });

    el.querySelector('[data-act="max"]').addEventListener('click', function (e) {
      e.stopPropagation();
      if (el.classList.contains('max')) {
        el.classList.remove('max');
        if (wins[key].prev) {
          el.style.left = wins[key].prev.left;
          el.style.top = wins[key].prev.top;
          el.style.width = wins[key].prev.width;
          el.style.height = wins[key].prev.height;
        }
      } else {
        wins[key].prev = {
          left: el.style.left, top: el.style.top,
          width: el.style.width, height: el.style.height
        };
        el.classList.add('max');
      }
      focusWin(key);
    });

    el.querySelector('[data-act="close"]').addEventListener('click', function (e) {
      e.stopPropagation();
      closeWin(key);
    });

    btn.addEventListener('click', function () {
      var w2 = wins[key];
      if (!w2) return;
      if (w2.el.classList.contains('min')) {
        focusWin(key);
      } else if (w2.active) {
        w2.el.classList.add('min');
        w2.active = false;
        refresh();
      } else {
        focusWin(key);
      }
    });

    focusWin(key);
  }

  function closeWin(key) {
    var w = wins[key];
    if (!w) return;
    if (w.el.parentNode) w.el.parentNode.removeChild(w.el);
    if (w.btn.parentNode) w.btn.parentNode.removeChild(w.btn);
    delete wins[key];
    refresh();
  }

  /* ---------- 图标与开始菜单 ---------- */

  function bindApp(selector) {
    Array.prototype.forEach.call(document.querySelectorAll(selector), function (el) {
      el.addEventListener('click', function () {
        openApp(el.getAttribute('data-app'), el.getAttribute('data-title'),
                el.getAttribute('data-url'));
        hideMenu();
      });
    });
  }

  bindApp('.dicon');
  bindApp('.sm-app');

  /* ---------- 开始菜单 ---------- */

  function hideMenu() {
    if (!startMenu) return;
    startMenu.hidden = true;
    if (startBtn) startBtn.classList.remove('on');
  }

  function toggleMenu() {
    if (!startMenu) return;
    var willShow = startMenu.hidden;
    startMenu.hidden = !willShow;
    if (startBtn) startBtn.classList.toggle('on', willShow);
  }

  if (startBtn) {
    startBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      toggleMenu();
    });
  }

  document.addEventListener('click', function (e) {
    if (!startMenu || startMenu.hidden) return;
    if (startMenu.contains(e.target)) return;
    hideMenu();
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') hideMenu();
  });

  /* ---------- 双击空白处关闭所有窗口（可选，按住 Alt） ---------- */

  document.addEventListener('dblclick', function (e) {
    if (e.altKey && (e.target === document.body || e.target.classList.contains('desk-wall'))) {
      Object.keys(wins).forEach(closeWin);
    }
  });
})();
