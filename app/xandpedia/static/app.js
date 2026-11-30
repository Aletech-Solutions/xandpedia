/* XandPedia front-end: plain JS, every feature is optional (pages work without it). */
(function () {
'use strict';
var doc = document, root = doc.documentElement, body = doc.body;
var D = body.dataset, SECTION = D.section || '', KIND = D.kind || '', WLANG = D.wlang || 'en';

function $(s, r) { return (r || doc).querySelector(s); }
function $$(s, r) { return Array.prototype.slice.call((r || doc).querySelectorAll(s)); }
function el(tag, cls, text) { var e = doc.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
function lsGet(k, d) { try { var v = localStorage.getItem(k); return v == null ? d : v; } catch (e) { return d; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
function jget(k, d) { try { return JSON.parse(lsGet(k, '')) || d; } catch (e) { return d; } }
function mq(q) { return window.matchMedia ? window.matchMedia(q).matches : false; }
function raf(fn) { var t = false; return function () { if (t) return; t = true; requestAnimationFrame(function () { t = false; fn(); }); }; }
function dec(s) { try { return decodeURIComponent(s); } catch (e) { return s; } }

/* ------------------------------------------------------------ language, theme, text size, width */
if (SECTION === 'wiki') lsSet('xp-lang', WLANG);
var langs = $$('.secnav .lang').map(function (a) { return a.textContent.trim().toLowerCase(); });
var SLANG = lsGet('xp-lang', WLANG);
if (langs.indexOf(SLANG) < 0) SLANG = WLANG;
$$('form input[name=lang]').forEach(function (i) { if (SECTION !== 'wiki') i.value = SLANG; });

var tb = $('#theme');
if (tb) tb.onclick = function () {
  var cur = root.getAttribute('data-theme');
  var dark = cur ? cur === 'dark' : mq('(prefers-color-scheme: dark)');
  var nx = dark ? 'light' : 'dark'; root.setAttribute('data-theme', nx); lsSet('xp-theme', nx);
};
function fs(delta) {
  var v = parseFloat(getComputedStyle(root).getPropertyValue('--fs')) || 1;
  v = Math.max(0.8, Math.min(1.6, Math.round((v + delta) * 100) / 100));
  root.style.setProperty('--fs', v); lsSet('xp-fs', v);
}
var fsm = $('#fsm'), fsp = $('#fsp'), wid = $('#wid');
if (fsm) fsm.onclick = function () { fs(-0.1); };
if (fsp) fsp.onclick = function () { fs(0.1); };
if (wid) {
  var syncW = function () { wid.setAttribute('aria-pressed', root.getAttribute('data-width') === 'narrow' ? 'true' : 'false'); };
  syncW();
  wid.onclick = function () {
    var n = root.getAttribute('data-width') === 'narrow' ? '' : 'narrow';
    if (n) root.setAttribute('data-width', n); else root.removeAttribute('data-width');
    lsSet('xp-width', n); syncW();
  };
}

/* ------------------------------------------------------------ search: "/" shortcut + unified autocomplete */
function typing(t) { return t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable); }
doc.addEventListener('keydown', function (e) {
  if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && !typing(doc.activeElement)) {
    var q = $('[data-home]') || $('#q');
    if (q) { e.preventDefault(); q.focus(); q.select(); }
  }
});

function setupSearch(input, list, form) {
  var items = [], opts = [], sel = -1, seq = 0, timer = null, ctl = null;
  list.setAttribute('role', 'listbox');
  function hide() { list.hidden = true; sel = -1; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); }
  function mark(i) {
    opts.forEach(function (o, k) { o.classList.toggle('sel', k === i); o.setAttribute('aria-selected', k === i ? 'true' : 'false'); });
    sel = i;
    if (i >= 0) { input.setAttribute('aria-activedescendant', opts[i].id); opts[i].scrollIntoView({ block: 'nearest' }); }
    else input.removeAttribute('aria-activedescendant');
  }
  function go(i) {
    if (i < 0 || i >= items.length || items[i].all) { form.submit(); return; }
    location.href = items[i].u;
  }
  var LABEL = { wiki: 'Wikipedia', qa: 'Q&A', howto: 'How-to' };
  function show(data, q) {
    items = data.slice(); items.push({ all: true, t: 'Search everything for “' + q + '”', s: 'all' });
    list.innerHTML = ''; opts = [];
    var last = '';
    items.forEach(function (s, i) {
      if (s.s !== last && s.s !== 'all') { var g = el('li', 'gh', LABEL[s.s] || s.s); g.setAttribute('role', 'presentation'); list.appendChild(g); }
      last = s.s;
      var li = el('li', s.all ? 'all' : '', s.t); li.id = 'sg' + i; li.setAttribute('role', 'option');
      if (s.h) li.appendChild(el('small', '', s.s === 'wiki' ? '→ ' + s.h : s.h));
      li.addEventListener('mousedown', function (e) { e.preventDefault(); go(i); });
      list.appendChild(li); opts.push(li);
    });
    list.hidden = false; input.setAttribute('aria-expanded', 'true'); sel = -1;
  }
  input.addEventListener('input', function () {
    clearTimeout(timer);
    var v = input.value.trim();
    if (!v) { hide(); return; }
    timer = setTimeout(function () {
      var my = ++seq; if (ctl && ctl.abort) ctl.abort();
      ctl = window.AbortController ? new AbortController() : null;
      var l = (form.querySelector('input[name=lang]') || {}).value || SLANG;
      fetch('/api/suggest-all?lang=' + encodeURIComponent(l) + '&q=' + encodeURIComponent(v), ctl ? { signal: ctl.signal } : {})
        .then(function (r) { return r.json(); })
        .then(function (d) { if (my === seq && doc.activeElement === input) show(d, v); })
        .catch(function () {});
    }, 90);
  });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (list.hidden || !opts.length) return;
      e.preventDefault();
      var n = sel + (e.key === 'ArrowDown' ? 1 : -1);
      mark(n < 0 ? opts.length - 1 : n >= opts.length ? 0 : n);
    } else if (e.key === 'Enter' && sel >= 0 && !list.hidden) { e.preventDefault(); go(sel); }
    else if (e.key === 'Escape') { if (!list.hidden) { hide(); e.preventDefault(); } else input.blur(); }
  });
  input.addEventListener('blur', function () { setTimeout(hide, 120); });
}
var hq = $('#q');
if (hq) setupSearch(hq, $('#sug'), hq.form);
var big = $('[data-home]');
if (big) {
  var ul0 = el('ul', 'sug'); ul0.hidden = true; big.form.appendChild(ul0);
  setupSearch(big, ul0, big.form);
  if (mq('(hover: hover)')) big.focus();
}

/* ------------------------------------------------------------ progress bar + back to top */
if (KIND) {
  var prog = el('div', 'prog'); prog.setAttribute('aria-hidden', 'true'); body.appendChild(prog);
  var tp = el('button', 'totop', '↑'); tp.type = 'button'; tp.title = 'Back to top'; tp.setAttribute('aria-label', 'Back to top'); tp.hidden = true;
  tp.onclick = function () { window.scrollTo({ top: 0, behavior: mq('(prefers-reduced-motion: reduce)') ? 'auto' : 'smooth' }); };
  body.appendChild(tp);
  var upd = raf(function () {
    var h = root.scrollHeight - window.innerHeight, y = window.scrollY || root.scrollTop;
    prog.style.width = (h > 0 ? Math.min(100, y / h * 100) : 0) + '%';
    tp.hidden = y < 700;
  });
  window.addEventListener('scroll', upd, { passive: true }); window.addEventListener('resize', upd); upd();
}

/* ------------------------------------------------------------ remembering: recent pages + bookmarks */
function pageInfo() {
  var h = $('h1.title'); if (!h) return null;
  var p = location.pathname, s = '';
  if (KIND === 'article') s = WLANG.toUpperCase();
  else if (KIND === 'question') { var m = /^\/qa\/([^/]+)\//.exec(p); s = m ? (($('.qmeta') || {}).textContent || '').split('·').pop().trim() || m[1] : 'Q&A'; }
  else if (KIND === 'howto') s = 'How-to';
  return { u: p, t: h.textContent.trim(), k: KIND, s: s };
}
function plist(key) { var l = jget(key, []); return Array.isArray(l) ? l : []; }
var info = KIND ? pageInfo() : null;
if (info) {
  var rc = plist('xp-recent').filter(function (x) { return x.u !== info.u; });
  rc.unshift({ u: info.u, t: info.t, k: info.k, s: info.s, at: Date.now() });
  lsSet('xp-recent', JSON.stringify(rc.slice(0, 30)));
  var star = el('button', 'star'); star.type = 'button';
  var isbm = function () { return plist('xp-bm').some(function (x) { return x.u === info.u; }); };
  var paint0 = function () {
    var on = isbm(); star.textContent = on ? '★' : '☆';
    star.title = on ? 'Remove bookmark' : 'Bookmark this page';
    star.setAttribute('aria-label', star.title); star.setAttribute('aria-pressed', on ? 'true' : 'false'); star.classList.toggle('on', on);
  };
  star.onclick = function () {
    var l = plist('xp-bm');
    if (isbm()) l = l.filter(function (x) { return x.u !== info.u; });
    else l.unshift({ u: info.u, t: info.t, k: info.k, s: info.s, at: Date.now() });
    lsSet('xp-bm', JSON.stringify(l.slice(0, 200))); paint0();
  };
  paint0();
  $('h1.title').appendChild(star);
}
var mine = $('#mine');
if (mine) {
  var render = function () {
    var bm = plist('xp-bm'), rc2 = plist('xp-recent');
    var box = function (id, title, list, key, limit) {
      var b = $(id); b.innerHTML = '';
      if (!list.length) return;
      var h = el('h2', '', title);
      var clr = el('button', 'lnk', 'clear'); clr.type = 'button';
      clr.onclick = function () { lsSet(key, '[]'); render(); };
      h.appendChild(clr); b.appendChild(h);
      var ul = el('ul', 'mylist');
      list.slice(0, limit).forEach(function (x) {
        var li = el('li'), a = el('a', '', x.t); a.href = x.u; li.appendChild(a);
        if (x.s) li.appendChild(el('small', '', x.s));
        ul.appendChild(li);
      });
      b.appendChild(ul);
    };
    box('#bm-box', '★ Bookmarks', bm, 'xp-bm', 12);
    box('#rc-box', 'Recently viewed', rc2, 'xp-recent', 8);
    mine.hidden = !(bm.length || rc2.length);
  };
  render();
}

/* ------------------------------------------------------------ articles */
var content = $('.article .content');
if (content) {
  /* sticky TOC: highlight the section being read */
  var tocLinks = $$('.toc a[href^="#"]');
  if (tocLinks.length) {
    var heads = tocLinks.map(function (a) { return doc.getElementById(dec(a.getAttribute('href').slice(1))); });
    var curA = null;
    var spy = raf(function () {
      var idx = -1;
      for (var i = 0; i < heads.length; i++) {
        if (heads[i] && heads[i].getBoundingClientRect().top < 110) idx = i; else if (heads[i] && heads[i].getBoundingClientRect().top >= 110) break;
      }
      var a = idx >= 0 ? tocLinks[idx] : null;
      if (a === curA) return;
      if (curA) { curA.classList.remove('cur'); curA.removeAttribute('aria-current'); }
      curA = a;
      if (a) {
        a.classList.add('cur'); a.setAttribute('aria-current', 'true');
        var nav = a.closest('.toc');
        if (nav && nav.scrollHeight > nav.clientHeight + 4) {
          var r = a.getBoundingClientRect(), nr = nav.getBoundingClientRect();
          if (r.top < nr.top + 30 || r.bottom > nr.bottom - 30) nav.scrollTop += r.top - nr.top - nr.height / 2;
        }
      }
    });
    window.addEventListener('scroll', spy, { passive: true }); spy();
    var det = $('.toc details');
    if (det && mq('(max-width: 1000px)')) det.open = false;
  }

  var UF = 'onbeforematch' in doc.createElement('div');
  /* phones: collapsible h2 sections and collapsed infoboxes */
  if (mq('(max-width: 700px)')) {
    var kids = Array.prototype.slice.call(content.children), cur = null, secs = [];
    kids.forEach(function (n) {
      if (n.tagName === 'H2') {
        var wrap = el('div', 'secbody'); n.parentNode.insertBefore(wrap, n.nextSibling);
        n.classList.add('sech'); n.tabIndex = 0; n.setAttribute('role', 'button');
        cur = { h: n, b: wrap }; secs.push(cur);
      } else if (cur) cur.b.appendChild(n);
    });
    var setOpen = function (s, open) {
      s.h.setAttribute('aria-expanded', open ? 'true' : 'false'); s.h.classList.toggle('open', open);
      if (open) s.b.removeAttribute('hidden'); else s.b.setAttribute('hidden', UF ? 'until-found' : '');
    };
    secs.forEach(function (s) {
      setOpen(s, false);
      var tog = function () { setOpen(s, s.b.hasAttribute('hidden')); };
      s.h.addEventListener('click', function (e) { if (e.target.closest('a')) return; tog(); });
      s.h.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); tog(); } });
      s.b.addEventListener('beforematch', function () { setOpen(s, true); });
    });
    var reveal = function (id) {
      var t = id && doc.getElementById(id); if (!t) return;
      var b = t.closest('.secbody');
      if (b) secs.forEach(function (s) { if (s.b === b) setOpen(s, true); });
      else if (t.classList.contains('sech')) setOpen(secs.filter(function (s) { return s.h === t; })[0], true);
      t.scrollIntoView();
    };
    doc.addEventListener('click', function (e) {
      var a = e.target.closest && e.target.closest('a[href^="#"]');
      if (a) reveal(dec(a.getAttribute('href').slice(1)));
    });
    window.addEventListener('hashchange', function () { reveal(dec(location.hash.slice(1))); });
    if (location.hash) setTimeout(function () { reveal(dec(location.hash.slice(1))); }, 0);
    window.addEventListener('beforeprint', function () {
      secs.forEach(function (s) { setOpen(s, true); }); $$('.infobox').forEach(function (i) { i.classList.remove('collapsed'); });
    });
    $$('.infobox').forEach(function (ib) {
      var t = $('.ibtitle', ib) || ib.firstElementChild; if (!t) return;
      ib.classList.add('collapsed'); t.tabIndex = 0; t.setAttribute('role', 'button'); t.setAttribute('aria-expanded', 'false');
      var tog = function () { var c = ib.classList.toggle('collapsed'); t.setAttribute('aria-expanded', c ? 'false' : 'true'); };
      t.addEventListener('click', tog);
      t.addEventListener('keydown', function (e) { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); tog(); } });
    });
  }

  /* hover preview of internal links (desktop only) */
  if (mq('(hover: hover) and (min-width: 900px)')) {
    var pre = '/' + WLANG + '/wiki/', cache = {}, pv = null, showT = null, hideT = null, cur2 = null;
    var kill = function () { clearTimeout(showT); clearTimeout(hideT); if (pv) { pv.remove(); pv = null; } cur2 = null; };
    var place = function (a) {
      var r = a.getBoundingClientRect(), w = Math.min(340, window.innerWidth - 20);
      pv.style.width = w + 'px';
      pv.style.left = Math.max(10, Math.min(r.left, window.innerWidth - w - 10)) + 'px';
      var h = pv.offsetHeight;
      pv.style.top = (r.bottom + h + 14 < window.innerHeight ? r.bottom + 6 : Math.max(10, r.top - h - 6)) + 'px';
    };
    var openPv = function (a, d) {
      kill(); cur2 = a;
      pv = el('div', 'pv'); pv.setAttribute('role', 'tooltip');
      pv.appendChild(el('b', '', d.title)); pv.appendChild(el('p', '', d.extract || ''));
      pv.addEventListener('mouseenter', function () { clearTimeout(hideT); });
      pv.addEventListener('mouseleave', function () { hideT = setTimeout(kill, 150); });
      body.appendChild(pv); place(a);
    };
    var sel2 = '.article .content a[href^="' + pre + '"]';
    doc.addEventListener('mouseover', function (e) {
      var a = e.target.closest && e.target.closest(sel2);
      if (!a) return;
      clearTimeout(hideT);
      if (a === cur2) return;
      clearTimeout(showT);
      var path = a.getAttribute('href').slice(pre.length).split('#')[0].split('?')[0];
      if (!path) return;
      showT = setTimeout(function () {
        var go = function (d) { if (d && d.extract && a.matches(':hover')) openPv(a, d); };
        if (path in cache) { go(cache[path]); return; }
        fetch('/' + WLANG + '/summary/' + path).then(function (r) { return r.ok ? r.json() : null; })
          .then(function (d) { cache[path] = d; go(d); }).catch(function () { cache[path] = null; });
      }, 380);
    });
    doc.addEventListener('mouseout', function (e) {
      var a = e.target.closest && e.target.closest(sel2);
      if (a) { clearTimeout(showT); hideT = setTimeout(kill, 180); }
    });
    doc.addEventListener('keydown', function (e) { if (e.key === 'Escape') kill(); });
    window.addEventListener('scroll', kill, { passive: true });
  }
}

/* ------------------------------------------------------------ Q&A and How-to: code copy, long answers, checklist */
function copyText(text, btn) {
  var o = btn.textContent;
  var done = function () { btn.textContent = 'Copied'; setTimeout(function () { btn.textContent = o; }, 1400); };
  var fallback = function () {
    var t = el('textarea'); t.value = text; t.style.cssText = 'position:fixed;opacity:0'; body.appendChild(t); t.select();
    try { doc.execCommand('copy'); done(); } catch (e) { btn.textContent = 'Press Ctrl+C'; }
    t.remove();
  };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
}
$$('.content pre').forEach(function (pre) {
  var w = el('div', 'codewrap'); pre.parentNode.insertBefore(w, pre); w.appendChild(pre);
  var b = el('button', 'copy', 'Copy'); b.type = 'button'; b.setAttribute('aria-label', 'Copy code to clipboard');
  b.onclick = function () { copyText(pre.textContent.replace(/\n$/, ''), b); };
  w.appendChild(b);
});

var LONG = 620;
$$('.post.a').forEach(function (post) {
  var c = $('.content', post);
  if (!c || c.scrollHeight <= LONG + 160) return;
  var btn = el('button', 'showmore', 'Show more'); btn.type = 'button';
  var set = function (collapsed) {
    c.classList.toggle('clamp', collapsed); btn.textContent = collapsed ? 'Show more' : 'Show less';
    btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  };
  c.style.setProperty('--clamp', LONG + 'px');
  btn.onclick = function () { var was = c.classList.contains('clamp'); set(!was); if (!was) post.scrollIntoView({ block: 'start' }); };
  c.parentNode.insertBefore(btn, c.nextSibling);
  set(location.hash !== '#' + post.id);
  window.addEventListener('hashchange', function () { if (location.hash === '#' + post.id) set(false); });
  window.addEventListener('beforeprint', function () { set(false); });
});

var ck = $('.howto[data-checklist]');
if (ck) {
  var steps = $$('.steps > li', ck);
  if (steps.length) {
    var key = 'xp-ck:' + (/^\/howto\/a\/(\d+)/.exec(location.pathname) || [0, location.pathname])[1];
    var st = jget(key, {}); if (!st || typeof st !== 'object') st = {};
    var done = {}; (st.done || []).forEach(function (i) { done[i] = 1; });
    var bar = el('div', 'ckbar');
    var tgl = el('button', 'ckbtn', 'Checklist mode'); tgl.type = 'button'; tgl.setAttribute('aria-pressed', 'false');
    var cnt = el('span', 'ckcount'); cnt.setAttribute('aria-live', 'polite');
    var rst = el('button', 'lnk', 'reset'); rst.type = 'button';
    bar.appendChild(tgl); bar.appendChild(cnt); bar.appendChild(rst);
    var anchor = $('.meth, .steps', ck); anchor.parentNode.insertBefore(bar, anchor);
    var save = function () { lsSet(key, JSON.stringify({ on: ck.classList.contains('ck'), done: Object.keys(done).map(Number) })); };
    var paint = function () {
      var n = 0;
      steps.forEach(function (li, i) { var d = !!done[i]; li.classList.toggle('done', d); boxes[i].checked = d; if (d) n++; });
      cnt.textContent = ck.classList.contains('ck') ? n + ' of ' + steps.length + ' steps done' : '';
      rst.hidden = !ck.classList.contains('ck') || !n;
    };
    var boxes = steps.map(function (li, i) {
      var cb = el('input', 'ckbox'); cb.type = 'checkbox'; cb.setAttribute('aria-label', 'Step ' + (i + 1) + ' done');
      cb.onchange = function () { if (cb.checked) done[i] = 1; else delete done[i]; save(); paint(); };
      li.insertBefore(cb, li.firstChild); return cb;
    });
    var mode = function (on) { ck.classList.toggle('ck', on); tgl.setAttribute('aria-pressed', on ? 'true' : 'false'); save(); paint(); };
    tgl.onclick = function () { mode(!ck.classList.contains('ck')); };
    rst.onclick = function () { done = {}; save(); paint(); };
    mode(!!st.on);
  }
}
})();
