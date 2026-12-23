(function () {
  'use strict';

  // 在桌面窗口里（iframe）自动切到嵌入模式，避免套两层侧栏
  if (window.top !== window.self && !/[?&]embed=1/.test(location.search)) {
    var q = location.search ? location.search + '&embed=1' : '?embed=1';
    location.replace(location.pathname + q);
    return;
  }

  var UPLOAD_URL = '/admin/upload';

  function upload(file, onDone, onFail) {
    var fd = new FormData();
    fd.append('file', file);
    var meta = document.querySelector('meta[name=csrf]');
    var field = document.querySelector('input[name=csrf]');
    fd.append('csrf', meta ? meta.content : (field ? field.value : ''));

    fetch(UPLOAD_URL, { method: 'POST', body: fd, credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d && d.url) onDone(d.url);
        else onFail((d && d.error) || '上传失败');
      })
      .catch(function () { onFail('上传失败'); });
  }

  /* ---------- 复制路径（媒体库） ---------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-copy]'), function (btn) {
    btn.addEventListener('click', function () {
      var text = btn.getAttribute('data-copy');
      var old = btn.textContent;

      function ok() {
        btn.textContent = '已复制';
        setTimeout(function () { btn.textContent = old; }, 1400);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(ok, function () {});
      } else {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); ok(); } catch (e) {}
        document.body.removeChild(ta);
      }
    });
  });

  /* ---------- 复制绝对链接（网盘分享链接） ---------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-copy-abs]'), function (btn) {
    btn.addEventListener('click', function () {
      var text = location.origin + btn.getAttribute('data-copy-abs');
      var old = btn.textContent;

      function ok() {
        btn.textContent = '已复制';
        setTimeout(function () { btn.textContent = old; }, 1400);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(ok, function () {});
      } else {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); ok(); } catch (e) {}
        document.body.removeChild(ta);
      }
    });
  });

  /* ---------- 网盘上传提示 ---------- */
  var panForm = document.getElementById('panUploadForm');
  if (panForm) {
    panForm.addEventListener('submit', function () {
      var btn = panForm.querySelector('button[type=submit]');
      var hint = document.getElementById('panUploadHint');
      if (btn) {
        btn.disabled = true;
        btn.textContent = '上传中…';
      }
      if (hint) hint.textContent = '大文件上传可能需要几分钟，请勿关闭页面。';
    });
  }

  /* ---------- 网盘列表：排序 / 分页 / 批量删除 ---------- */
  var panList = document.getElementById('panList');
  if (panList) {
    var panItems = Array.prototype.slice.call(panList.querySelectorAll('.pan-item'));
    var panSort = document.getElementById('panSort');
    var panPrev = document.getElementById('panPrev');
    var panNext = document.getElementById('panNext');
    var panPageInfo = document.getElementById('panPageInfo');
    var pickAll = document.getElementById('panPickAll');
    var batchDel = document.getElementById('panBatchDel');
    var PER = 20;
    var page = 0;

    function panApply() {
      var mode = panSort ? panSort.value : 'new';
      var sorted = panItems.slice().sort(function (a, b) {
        if (mode === 'size') return (+b.dataset.size || 0) - (+a.dataset.size || 0);
        if (mode === 'dl') return (+b.dataset.dl || 0) - (+a.dataset.dl || 0);
        if (mode === 'name') return (a.dataset.name || '').localeCompare(b.dataset.name || '', 'zh');
        return (b.dataset.created || '').localeCompare(a.dataset.created || '');
      });
      var pages = Math.max(1, Math.ceil(sorted.length / PER));
      if (page >= pages) page = pages - 1;
      sorted.forEach(function (li, i) {
        li.hidden = !(i >= page * PER && i < (page + 1) * PER);
        panList.appendChild(li);
      });
      if (panPageInfo) panPageInfo.textContent = '共 ' + sorted.length + ' 个 · 第 ' + (page + 1) + ' / ' + pages + ' 页';
      if (panPrev) panPrev.disabled = page === 0;
      if (panNext) panNext.disabled = page >= pages - 1;
    }

    if (panSort) panSort.addEventListener('change', function () { page = 0; panApply(); });
    if (panPrev) panPrev.addEventListener('click', function () { if (page > 0) { page--; panApply(); } });
    if (panNext) panNext.addEventListener('click', function () { page++; panApply(); });

    function panPicked() {
      return Array.prototype.filter.call(panList.querySelectorAll('.pan-pick-box'), function (b) {
        return b.checked;
      }).map(function (b) { return b.value; });
    }
    function refreshPick() {
      var sel = panPicked();
      if (batchDel) {
        batchDel.hidden = sel.length === 0;
        batchDel.textContent = '删除选中（' + sel.length + '）';
      }
    }
    panList.addEventListener('change', function (e) {
      if (e.target.classList && e.target.classList.contains('pan-pick-box')) refreshPick();
    });
    if (pickAll) pickAll.addEventListener('change', function () {
      Array.prototype.forEach.call(panList.querySelectorAll('.pan-pick-box'), function (b) {
        b.checked = pickAll.checked && !b.closest('.pan-item').hidden;
      });
      refreshPick();
    });
    if (batchDel) batchDel.addEventListener('click', function () {
      var sel = panPicked();
      if (!sel.length) return;
      if (!window.confirm('删除选中的 ' + sel.length + ' 个文件？文件本体也会一起删掉，不可恢复')) return;
      var f = document.createElement('form');
      f.method = 'POST';
      f.action = '/admin/pan-batch-delete';
      var csrfEl = document.querySelector('input[name=csrf]');
      [['csrf', csrfEl ? csrfEl.value : ''], ['ids', sel.join(',')]].forEach(function (kv) {
        var i = document.createElement('input');
        i.type = 'hidden';
        i.name = kv[0];
        i.value = kv[1];
        f.appendChild(i);
      });
      document.body.appendChild(f);
      f.submit();
    });

    panApply();
  }

  /* ---------- 媒体库批量上传 ---------- */
  var mediaInput = document.getElementById('mediaInput');
  var uploadHint = document.getElementById('uploadHint');

  if (mediaInput) {
    mediaInput.addEventListener('change', function () {
      var files = Array.prototype.slice.call(mediaInput.files || []);
      if (!files.length) return;

      var done = 0;
      var failed = 0;
      if (uploadHint) uploadHint.textContent = '上传中 0 / ' + files.length;

      files.forEach(function (f) {
        upload(f, function () {
          done++;
          if (uploadHint) uploadHint.textContent = '上传中 ' + (done + failed) + ' / ' + files.length;
          if (done + failed === files.length) location.reload();
        }, function (msg) {
          failed++;
          if (uploadHint) uploadHint.textContent = '有 ' + failed + ' 张失败：' + msg;
          if (done + failed === files.length && done > 0) location.reload();
        });
      });

      mediaInput.value = '';
    });
  }

  /* ---------- 封面图上传 ---------- */
  var coverInput = document.getElementById('coverInput');
  var coverField = document.getElementById('coverField');
  var coverPreview = document.getElementById('coverPreview');
  if (coverInput && coverField) {
    coverInput.addEventListener('change', function () {
      var f = coverInput.files && coverInput.files[0];
      if (!f) return;
      setState('封面上传中…');
      upload(f, function (url) {
        coverField.value = url;
        if (coverPreview) coverPreview.innerHTML = '<img src="' + url + '" alt="封面">';
        setState('封面上传成功，记得保存', 'dirty');
      }, function (msg) {
        setState(msg, 'dirty');
      });
      coverInput.value = '';
    });
    var coverClear = document.getElementById('coverClear');
    if (coverClear) coverClear.addEventListener('click', function () {
      coverField.value = '';
      if (coverPreview) coverPreview.innerHTML = '<span class="ph">无封面</span>';
      setState('已清除封面，记得保存', 'dirty');
    });
  }

  /* ---------- 头像上传 ---------- */
  var avatarInput = document.getElementById('avatarInput');

  if (avatarInput) {
    avatarInput.addEventListener('change', function () {
      var f = avatarInput.files && avatarInput.files[0];
      if (!f) return;

      var preview = document.getElementById('avatarPreview');
      var field = document.getElementById('avatarField');
      if (preview) preview.innerHTML = '<span class="ph">上传中…</span>';

      upload(f, function (url) {
        if (field) field.value = url;
        if (preview) preview.innerHTML = '<img src="' + url + '" alt="头像">';
      }, function (msg) {
        if (preview) preview.innerHTML = '<span class="ph">' + msg + '</span>';
      });

      avatarInput.value = '';
    });
  }

  /* ---------- 展开/收起（更新日志行内编辑） ---------- */
  Array.prototype.forEach.call(document.querySelectorAll('[data-toggle]'), function (btn) {
    btn.addEventListener('click', function () {
      var el = document.getElementById(btn.getAttribute('data-toggle'));
      if (!el) return;
      el.hidden = !el.hidden;
      if (!el.hidden) {
        var first = el.querySelector('input, textarea');
        if (first) first.focus();
      }
    });
  });

  /* ---------- 图片预览 ---------- */
  Array.prototype.forEach.call(document.querySelectorAll('.media-thumb img'), function (img) {
    img.addEventListener('click', function () {
      var lb = document.createElement('div');
      lb.className = 'lightbox';
      var big = document.createElement('img');
      big.src = img.getAttribute('src');
      lb.appendChild(big);
      document.body.appendChild(lb);

      function shut() {
        if (lb.parentNode) lb.parentNode.removeChild(lb);
        document.removeEventListener('keydown', onKey);
      }
      function onKey(e) { if (e.key === 'Escape') shut(); }

      lb.addEventListener('click', shut);
      document.addEventListener('keydown', onKey);
    });
  });

  /* ---------- 批量选择 ---------- */
  var batchBar = document.getElementById('batchBar');
  var boxes = document.querySelectorAll('.pick-box');
  if (batchBar && boxes.length) {
    var counter = document.getElementById('batchCount');
    var csrfEl = document.querySelector('input[name=csrf]');

    function picked() {
      return Array.prototype.filter.call(boxes, function (b) { return b.checked; })
        .map(function (b) { return b.value; });
    }

    function refreshBatch() {
      var sel = picked();
      batchBar.hidden = sel.length === 0;
      if (counter) counter.textContent = '已选 ' + sel.length + ' 篇';
    }

    Array.prototype.forEach.call(boxes, function (b) {
      b.addEventListener('change', refreshBatch);
    });

    var clearBtn = document.getElementById('batchClear');
    if (clearBtn) {
      clearBtn.addEventListener('click', function () {
        Array.prototype.forEach.call(boxes, function (b) { b.checked = false; });
        refreshBatch();
      });
    }

    Array.prototype.forEach.call(document.querySelectorAll('[data-batch]'), function (btn) {
      btn.addEventListener('click', function () {
        var action = btn.getAttribute('data-batch');
        var sel = picked();
        if (!sel.length) return;
        if (action === 'delete' && !window.confirm('删除选中的 ' + sel.length + ' 篇？不可恢复')) return;

        var f = document.createElement('form');
        f.method = 'POST';
        f.action = '/admin/batch';
        [['csrf', csrfEl ? csrfEl.value : ''], ['action', action], ['slugs', sel.join(',')]]
          .forEach(function (kv) {
            var i = document.createElement('input');
            i.type = 'hidden';
            i.name = kv[0];
            i.value = kv[1];
            f.appendChild(i);
          });
        document.body.appendChild(f);
        f.submit();
      });
    });
  }

  /* ---------- 编辑器 ---------- */
  var src = document.getElementById('src');
  if (!src) return;

  var form = document.getElementById('postForm');
  var preview = document.getElementById('preview');
  var bodyField = document.getElementById('bodyField');
  var state = document.getElementById('saveState');
  var fileInput = document.getElementById('fileInput');

  /* ---------- 站点真实样式预览 ---------- */
  var siteCss = null;   /* null = 还没加载过 */
  var pvContent = null;

  function siteCssReady(cb) {
    if (siteCss !== null) return cb(siteCss);
    fetch('/', { credentials: 'same-origin' })
      .then(function (r) { return r.text(); })
      .then(function (t) {
        var m = t.match(/<link[^>]*rel=stylesheet[^>]*href=([^ >]+)/i) ||
                t.match(/<link[^>]*href=([^ >]+)[^>]*rel=stylesheet/i);
        var href = m ? m[1].replace(/["']/g, '') : '';
        siteCss = href.indexOf('/') === 0 ? location.origin + href : href;
        cb(siteCss);
      })
      .catch(function () { siteCss = ''; cb(''); });
  }

  function buildPreviewDoc() {
    var doc = preview.contentDocument;
    doc.open();
    doc.write('<!doctype html><html><head><meta charset="utf-8">' +
      '<base href="' + location.origin + '/">' +
      (siteCss ? '<link rel="stylesheet" href="' + siteCss + '">' : '') +
      '<style>body{max-width:780px;margin:0 auto;padding:30px 22px;}' +
      'img{max-width:100%;height:auto;}</style>' +
      '</head><body><div class="content"><article>' +
      '<p style="color:#999">加载站点样式…</p></article></div></body></html>');
    doc.close();
    pvContent = doc.querySelector('.content');
  }

  function render() {
    if (!preview) return;
    var html = window.marked ? window.marked.parse(src.value)
                             : '<pre>' + src.value.replace(/</g, '&lt;') + '</pre>';
    if (preview.tagName === 'IFRAME') {
      siteCssReady(function () {
        if (!pvContent) buildPreviewDoc();
        if (pvContent) pvContent.innerHTML = html;
      });
    } else {
      preview.innerHTML = html;
    }
  }

  function setState(text, cls) {
    if (!state) return;
    state.textContent = text;
    state.className = 'save-state' + (cls ? ' ' + cls : '');
  }

  function wrapSelection(before, after, fallback) {
    var s = src.selectionStart;
    var e = src.selectionEnd;
    var sel = src.value.slice(s, e) || fallback || '文本';
    src.value = src.value.slice(0, s) + before + sel + after + src.value.slice(e);
    src.focus();
    src.selectionStart = s + before.length;
    src.selectionEnd = s + before.length + sel.length;
    setState('未保存', 'dirty');
    render();
  }

  function insertAtCursor(text) {
    var s = src.selectionStart;
    src.value = src.value.slice(0, s) + text + src.value.slice(src.selectionEnd);
    src.selectionStart = src.selectionEnd = s + text.length;
    src.focus();
    setState('未保存', 'dirty');
    render();
  }

  src.addEventListener('input', function () {
    render();
    setState('未保存', 'dirty');
  });

  /* ---------- 粘贴截图直接上传 ---------- */
  src.addEventListener('paste', function (e) {
    var items = (e.clipboardData || {}).items;
    if (!items) return;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (it.kind === 'file' && /^image\//.test(it.type)) {
        e.preventDefault();
        var f = it.getAsFile();
        if (!f) return;
        setState('图片上传中…');
        upload(f, function (url) {
          insertAtCursor('![](' + url + ')\n');
          setState('图片已插入，记得保存', 'dirty');
        }, function (msg) {
          setState(msg, 'dirty');
        });
        return;
      }
    }
  });

  Array.prototype.forEach.call(document.querySelectorAll('[data-wrap]'), function (btn) {
    btn.addEventListener('click', function () {
      var mark = btn.getAttribute('data-wrap');
      wrapSelection(mark, mark, '文字');
    });
  });

  var linkBtn = document.querySelector('[data-link]');
  if (linkBtn) {
    linkBtn.addEventListener('click', function () {
      var url = window.prompt('链接地址', 'https://');
      if (!url) return;
      wrapSelection('[', '](' + url + ')', '链接文字');
    });
  }

  function save() {
    bodyField.value = src.value;
    setState('保存中…');
    form.submit();
  }

  var saveBtn = document.getElementById('btnSave');
  if (saveBtn) saveBtn.addEventListener('click', save);

  document.addEventListener('keydown', function (e) {
    if ((e.metaKey || e.ctrlKey) && (e.key === 's' || e.key === 'S')) {
      e.preventDefault();
      save();
    }
  });

  if (fileInput) {
    var upBtn = document.getElementById('btnUpload');
    if (upBtn) upBtn.addEventListener('click', function () { fileInput.click(); });

    fileInput.addEventListener('change', function () {
      var f = fileInput.files && fileInput.files[0];
      if (!f) return;

      setState('上传中…');
      upload(f, function (url) {
        insertAtCursor('![](' + url + ')\n');
        setState('图片已插入，记得保存', 'dirty');
      }, function (msg) {
        setState(msg, 'dirty');
      });

      fileInput.value = '';
    });
  }

  render();
})();

/* ---------- 拖动排序（文章 / 项目） ---------- */
(function () {
  function enableDragReorder(list, itemSel, url, idAttr) {
    if (!list || list.getAttribute('data-drag-applied')) return;
    list.setAttribute('data-drag-applied', '1');
    var items = list.querySelectorAll(itemSel);
    if (!items.length) return;
    var dragging = null;

    function submitOrder() {
      var order = Array.prototype.map.call(list.querySelectorAll(itemSel), function (li) {
        return li.getAttribute(idAttr);
      });
      var csrfEl = document.querySelector('input[name=csrf]');
      var f = document.createElement('form');
      f.method = 'POST';
      f.action = url;
      [['csrf', csrfEl ? csrfEl.value : ''], ['order', order.join(',')]].forEach(function (kv) {
        var i = document.createElement('input');
        i.type = 'hidden';
        i.name = kv[0];
        i.value = kv[1];
        f.appendChild(i);
      });
      document.body.appendChild(f);
      f.submit();
    }

    Array.prototype.forEach.call(items, function (li) {
      li.addEventListener('dragstart', function (e) {
        dragging = li;
        li.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/plain', ''); } catch (err) {}
      });
      li.addEventListener('dragend', function () {
        li.classList.remove('dragging');
        submitOrder();
      });
      li.addEventListener('dragover', function (e) {
        e.preventDefault();
        if (!dragging || li === dragging) return;
        var rect = li.getBoundingClientRect();
        var after = (e.clientY - rect.top) > rect.height / 2;
        if (after) {
          if (li.nextSibling !== dragging) list.insertBefore(dragging, li.nextSibling);
        } else if (dragging !== li.previousSibling) {
          list.insertBefore(dragging, li);
        }
      });
    });
  }
  enableDragReorder(document.querySelector('ul[data-drag="posts"]'), 'li.post', '/admin/posts-reorder', 'data-slug');
  enableDragReorder(document.querySelector('ul[data-drag="projects"]'), 'li.proj-item', '/admin/projects-reorder', 'data-id');

  var mBtn = document.getElementById('mobileMenuBtn');
  if (mBtn) {
    mBtn.addEventListener('click', function () {
      var sb = document.querySelector('.sidebar');
      if (sb) sb.classList.toggle('open');
    });
  }
})();

/* ---------- 账户更改密码（弹窗两次输入） ---------- */
window.changePw = function (btn) {
  var f = btn.form;
  var name = f.getAttribute('data-name') || '该账户';
  var p1 = window.prompt('为「' + name + '」设置新密码（至少 3 位）：');
  if (p1 === null) return false;
  if (p1.length < 3) { window.alert('密码至少 3 位'); return false; }
  var p2 = window.prompt('再输入一遍确认：');
  if (p2 === null) return false;
  if (p1 !== p2) { window.alert('两次输入不一致'); return false; }
  f.querySelector('input[name=password]').value = p1;
  return true;
};
