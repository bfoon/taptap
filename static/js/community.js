/* TapTap Community — reactions, polls, follow, answers, mentions, composer, edits, reports, live "new" pills. */
(function () {
  'use strict';
  var root = document.querySelector('[data-community]');
  if (!root) return;
  var ACT = root.getAttribute('data-act'), CSRF = root.getAttribute('data-csrf');

  function toast(text, bad) {
    var t = document.createElement('div');
    t.className = 'position-fixed bottom-0 start-50 translate-middle-x mb-4 px-3 py-2 rounded-pill shadow fw-bold small ' + (bad ? 'bg-danger text-white' : 'bg-dark text-white');
    t.style.zIndex = 2000; t.textContent = text; document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 2600);
  }
  function post(data) {
    var fd = new FormData();
    Object.keys(data).forEach(function (k) { if (data[k] !== undefined && data[k] !== null) fd.append(k, data[k]); });
    return fetch(ACT, { method: 'POST', body: fd, headers: { 'X-CSRFToken': CSRF, 'X-Requested-With': 'XMLHttpRequest' }, credentials: 'same-origin' })
      .then(function (r) { return r.json().catch(function () { return { ok: false, message: 'TapTap could not do that (' + r.status + ').' }; }); })
      .then(function (d) { if (!d.ok) { toast(d.message || 'That did not work.', true); throw d; } return d; });
  }
  function ids(el) { return { post: el.getAttribute('data-post') || undefined, reply: el.getAttribute('data-reply') || undefined }; }

  // ── reactions ──
  function paintRx(holder, counts, mine) {
    if (!holder) return;
    var p = holder.getAttribute('data-post'), r = holder.getAttribute('data-reply');
    holder.innerHTML = '';
    Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a]; }).forEach(function (e) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = e === mine ? 'mine' : ''; b.textContent = e + ' ' + counts[e];
      b.setAttribute('data-react', e); if (p) b.setAttribute('data-post', p); if (r) b.setAttribute('data-reply', r);
      holder.appendChild(b);
    });
  }
  document.addEventListener('click', function (ev) {
    var pick = ev.target.closest('[data-pick]');
    document.querySelectorAll('.cm-pick.open').forEach(function (x) { if (!pick || x !== pick.parentNode) x.classList.remove('open'); });
    if (pick) { pick.parentNode.classList.toggle('open'); return; }

    var rx = ev.target.closest('[data-react]');
    if (rx) {
      var who = ids(rx);
      post({ action: 'react', emoji: rx.getAttribute('data-react'), post: who.reply ? undefined : who.post, reply: who.reply }).then(function (d) {
        if (rx.classList.contains('cm-vote')) {
          rx.classList.toggle('mine', d.mine === '👍');
          var n = rx.querySelector('[data-n]'); if (n) n.textContent = d.counts['👍'] || 0;
          return;
        }
        var sel = who.reply ? '[data-rx][data-reply="' + who.reply + '"]' : '[data-rx][data-post="' + who.post + '"]';
        paintRx(document.querySelector(sel), d.counts, d.mine);
      }).catch(function () {});
      return;
    }

    var v = ev.target.closest('[data-vote]');
    if (v) {
      var box = v.closest('[data-poll]');
      post({ action: 'vote', post: box.getAttribute('data-poll'), option: v.getAttribute('data-vote') }).then(function (d) {
        var tot = box.querySelector('.tot');
        box.innerHTML = '';
        var best = Math.max.apply(null, d.poll.rows.map(function (o) { return o.n; }));
        d.poll.rows.forEach(function (o) {
          var el = document.createElement('div');
          el.className = 'op' + (o.mine ? ' mine' : '') + (best && o.n === best ? ' lead' : '');
          el.innerHTML = '<i class="bar" style="width:0"></i><span><b></b><em></em></span>';
          el.querySelector('b').textContent = o.text + (o.mine ? ' ✓' : '');
          el.querySelector('em').textContent = o.pct + '%';
          box.appendChild(el);
          setTimeout(function () { el.querySelector('.bar').style.width = o.pct + '%'; }, 30);
        });
        if (tot) { tot.textContent = d.poll.total + ' vote' + (d.poll.total === 1 ? '' : 's') + ' · thanks for voting'; box.appendChild(tot); }
      }).catch(function () {});
      return;
    }

    var f = ev.target.closest('[data-follow]');
    if (f) {
      var on = !f.classList.contains('on');
      post({ action: on ? 'follow' : 'unfollow', post: f.getAttribute('data-follow') }).then(function () {
        f.classList.toggle('on', on);
        f.querySelector('i').className = 'bi ' + (on ? 'bi-bookmark-fill' : 'bi-bookmark');
        toast(on ? 'Following — you will hear about new replies' : 'Not following any more');
      }).catch(function () {});
      return;
    }

    var sh = ev.target.closest('[data-share]');
    if (sh) {
      var url = location.origin + sh.getAttribute('data-share');
      if (navigator.share && /Mobi|Android/i.test(navigator.userAgent)) { navigator.share({ url: url }).catch(function () {}); return; }
      (navigator.clipboard ? navigator.clipboard.writeText(url) : Promise.reject()).then(function () { toast('Link copied'); }, function () { prompt('Copy the link', url); });
      return;
    }

    var ans = ev.target.closest('[data-answer]');
    if (ans) {
      post({ action: 'answer', post: ans.getAttribute('data-post'), reply: ans.getAttribute('data-answer') }).then(function (d) {
        toast(d.answer ? '✅ Marked as the answer — thank you!' : 'Answer mark removed');
        setTimeout(function () { location.reload(); }, 700);
      }).catch(function () {});
      return;
    }

    var del = ev.target.closest('[data-delete]');
    if (del) {
      if (!confirm('Delete this for everyone?')) return;
      var w = ids(del);
      post({ action: 'delete', post: w.reply ? undefined : w.post, reply: w.reply }).then(function (d) {
        if (d.go) { location.href = d.go; return; }
        var el = document.getElementById('r' + w.reply); if (el) el.remove();
        toast('Deleted');
      }).catch(function () {});
      return;
    }

    var rep = ev.target.closest('[data-report]');
    if (rep) {
      var m = document.getElementById('cmReport');
      if (!m || !window.bootstrap) return;
      m._target = ids(rep);
      bootstrap.Modal.getOrCreateInstance(m).show();
      return;
    }
    if (ev.target.closest('[data-send-report]')) {
      var md = document.getElementById('cmReport'), t = md._target || {};
      var reason = (md.querySelector('input[name=cm_reason]:checked') || {}).value || 'other';
      post({ action: 'report', post: t.reply ? undefined : t.post, reply: t.reply, reason: reason, note: md.querySelector('[data-report-note]').value }).then(function () {
        bootstrap.Modal.getOrCreateInstance(md).hide(); toast('Thank you — the TapTap team will look at it');
      }).catch(function () {});
      return;
    }

    var st = ev.target.closest('[data-staff]');
    if (st) {
      var val = st.getAttribute('data-value') || '';
      if (st.getAttribute('data-ask')) { val = prompt(st.getAttribute('data-ask'), st.getAttribute('data-default') || ''); if (val === null) return; }
      var s2 = ids(st);
      post({ action: st.getAttribute('data-staff'), post: s2.post, reply: s2.reply, value: val }).then(function () { toast('Done'); setTimeout(function () { location.reload(); }, 500); }).catch(function () {});
      return;
    }

    var to = ev.target.closest('[data-reply-to]');
    if (to) {
      var box2 = document.getElementById('replybox'); if (!box2) return;
      box2.querySelector('[name=parent]').value = to.getAttribute('data-reply-to');
      box2.querySelector('[data-to-name]').textContent = to.getAttribute('data-name');
      box2.classList.add('replying');
      var ta = box2.querySelector('textarea');
      var uid = to.getAttribute('data-uid'), nm = to.getAttribute('data-name');
      if (uid && nm && ta.value.indexOf('@' + nm) < 0) { ta.value = '@' + nm + ' ' + ta.value; addMention(box2, uid); }
      ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
      return;
    }
    if (ev.target.closest('[data-cancel-to]')) {
      var b3 = document.getElementById('replybox'); b3.classList.remove('replying'); b3.querySelector('[name=parent]').value = ''; return;
    }

    var ep = ev.target.closest('[data-edit-post],[data-edit-reply]');
    if (ep) { editInline(ep); return; }

    if (ev.target.closest('[data-open-compose]')) { openCompose(); return; }
    var intro = ev.target.closest('[data-intro]');
    if (intro) {
      openCompose();
      var c = document.getElementById('compose');
      c.querySelector('input[name=kind][value=post]').checked = true; kindChanged();
      var sp = c.querySelector('select[name=space]'); if (sp.querySelector('option[value=general]')) sp.value = 'general';
      c.querySelector('[name=title]').value = intro.getAttribute('data-intro');
      var bd = c.querySelector('[name=body]');
      bd.value = 'Hi everyone! 👋\n\nWhere my Wi-Fi is: \nHow long I have been doing this: \nWhat I would like to learn: ';
      bd.focus();
    }
  });

  // ── inline edit ──
  function editInline(btn) {
    var isReply = btn.hasAttribute('data-edit-reply');
    var id = btn.getAttribute(isReply ? 'data-edit-reply' : 'data-edit-post');
    var holder = isReply ? document.getElementById('r' + id) : document.getElementById('p' + id);
    if (!holder || holder.querySelector('.cm-editing')) return;
    var body = holder.querySelector('[data-body]');
    var title = isReply ? null : holder.querySelector('.cm-title');
    var raw = body ? body.getAttribute('data-raw') || '' : '';
    var form = document.createElement('div');
    form.className = 'cm-editing mt-2';
    form.innerHTML = (isReply ? '' : '<input class="form-control mb-2" maxlength="140" placeholder="Title">') +
      '<textarea class="form-control" rows="5" maxlength="6000"></textarea><div class="d-flex gap-2 mt-2"><button type="button" class="btn btn-sm btn-primary">Save</button><button type="button" class="btn btn-sm btn-light">Cancel</button></div>';
    if (!isReply) form.querySelector('input').value = title ? title.textContent.trim() : '';
    form.querySelector('textarea').value = raw;
    (body || (title || holder.querySelector('.cm-kind'))).insertAdjacentElement('afterend', form);
    if (body) body.hidden = true;
    form.querySelector('.btn-light').onclick = function () { form.remove(); if (body) body.hidden = false; };
    form.querySelector('.btn-primary').onclick = function () {
      var data = { action: 'edit', body: form.querySelector('textarea').value };
      if (isReply) data.reply = id; else { data.post = id; data.title = form.querySelector('input').value; }
      post(data).then(function () { location.reload(); }).catch(function () {});
    };
  }

  // ── composer ──
  var compose = document.getElementById('compose');
  function openCompose() { if (!compose) return; compose.classList.add('is-open'); var t = compose.querySelector('[name=body]'); if (t) setTimeout(function () { t.focus(); }, 30); }
  var HINT = { post: ['Title (optional for a post)', 'Everyone in the community can see this.'],
               question: ['Your question in one line', 'You are told when someone answers — choose the reply that solved it.'],
               tip: ['Your tip in one line', 'Share what worked for you — people can react and save it.'],
               poll: ['The poll question', 'People vote, then see the results.'],
               idea: ['Your idea for TapTap in one line', 'Others vote for it; the TapTap team says when it is planned.'],
               win: ['What happened? (optional)', 'A new hotspot, a record day — let people celebrate with you!'],
               announce: ['News title', 'Pinned at the top and sent to every phone.'] };
  function kindChanged() {
    if (!compose) return;
    var k = (compose.querySelector('input[name=kind]:checked') || {}).value || 'post';
    var h = HINT[k] || HINT.post;
    compose.querySelector('[data-title]').placeholder = h[0];
    compose.querySelector('[data-kind-hint]').textContent = h[1];
    compose.querySelector('[data-opts]').hidden = k !== 'poll';
    var an = compose.querySelector('[data-announce-only]'); if (an) an.hidden = k !== 'announce';
    compose.querySelector('[data-similar-box]').hidden = true;
    if (k === 'idea') { var sp = compose.querySelector('select[name=space]'); if (sp.querySelector('option[value=ideas]')) sp.value = 'ideas'; }
    if (k === 'announce') { var sp2 = compose.querySelector('select[name=space]'); if (sp2.querySelector('option[value=news]')) sp2.value = 'news'; }
  }
  if (compose) {
    compose.addEventListener('change', function (e) { if (e.target.name === 'kind') kindChanged(); });
    compose.querySelector('[data-add-opt]').addEventListener('click', function () {
      var box = compose.querySelector('[data-opts]'), n = box.querySelectorAll('[data-opt]').length;
      if (n >= 6) return;
      var d = document.createElement('div'); d.className = 'opt';
      d.innerHTML = '<input class="form-control form-control-sm" data-opt maxlength="80" placeholder="Choice ' + (n + 1) + '">';
      this.parentNode.insertBefore(d, this);
    });
    compose.addEventListener('submit', function (e) {
      var k = (compose.querySelector('input[name=kind]:checked') || {}).value;
      if (k === 'poll') {
        var opts = Array.prototype.map.call(compose.querySelectorAll('[data-opt]'), function (i) { return i.value.trim(); }).filter(Boolean);
        if (opts.length < 2) { e.preventDefault(); toast('A poll needs at least 2 choices', true); return; }
        compose.querySelector('[name=options]').value = opts.join('\n');
      }
      var b = compose.querySelector('[data-submit]'); b.disabled = true; b.textContent = 'Posting…';
    });
    var simT = null, simUrl = root.getAttribute('data-similar');
    compose.querySelector('[data-title]').addEventListener('input', function () {
      var k = (compose.querySelector('input[name=kind]:checked') || {}).value, q = this.value, box = compose.querySelector('[data-similar-box]');
      clearTimeout(simT);
      if (k !== 'question' || q.length < 8) { box.hidden = true; return; }
      simT = setTimeout(function () {
        fetch(simUrl + '?q=' + encodeURIComponent(q), { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
          if (!d.rows || !d.rows.length) { box.hidden = true; return; }
          box.innerHTML = '<b>Already asked — maybe it is answered:</b>';
          d.rows.forEach(function (x) {
            var a = document.createElement('a'); a.href = '/community/p/' + x.id + '/'; a.target = '_blank';
            a.textContent = (x.solved ? '✅ ' : '💬 ') + x.title + ' (' + x.replies + ')'; box.appendChild(a);
          });
          box.hidden = false;
        }).catch(function () {});
      }, 450);
    });
    if (location.hash === '#new') openCompose();
  }

  // ── photo previews ──
  document.querySelectorAll('[data-photos]').forEach(function (inp) {
    inp.addEventListener('change', function () {
      var form = inp.closest('form'), box = form.querySelector('[data-previews]'), max = inp.hasAttribute('data-one') ? 1 : 4;
      box.innerHTML = '';
      if (inp.files.length > max) { toast('Up to ' + max + ' photo' + (max > 1 ? 's' : ''), true); inp.value = ''; return; }
      Array.prototype.forEach.call(inp.files, function (f) {
        var img = document.createElement('img'); img.src = URL.createObjectURL(f); img.alt = f.name; box.appendChild(img);
      });
    });
  });

  // ── @mentions ──
  var PEOPLE = root.getAttribute('data-people');
  function addMention(form, uid) {
    if (form.querySelector('input[name=mentions][value="' + uid + '"]')) return;
    var h = document.createElement('input'); h.type = 'hidden'; h.name = 'mentions'; h.value = uid; form.appendChild(h);
  }
  var pop = null, popFor = null, popIdx = 0, popRows = [], mentT = null;
  function closePop() { if (pop) pop.remove(); pop = null; popFor = null; }
  function choose(row) {
    var ta = popFor, pos = ta.selectionStart, before = ta.value.slice(0, pos), at = before.lastIndexOf('@');
    ta.value = before.slice(0, at) + '@' + row.name + ' ' + ta.value.slice(pos);
    var np = at + row.name.length + 2; ta.setSelectionRange(np, np);
    addMention(ta.closest('form'), row.id);
    closePop(); ta.focus();
  }
  function paintPop() {
    pop.innerHTML = '';
    popRows.forEach(function (r, i) {
      var b = document.createElement('button'); b.type = 'button'; b.className = i === popIdx ? 'on' : '';
      b.innerHTML = '<span class="cm-av sm" style="background:#1769e0"></span><span></span>';
      b.firstChild.textContent = r.initials; b.lastChild.textContent = r.name + ' ' + (r.level || '');
      b.addEventListener('mousedown', function (e) { e.preventDefault(); choose(r); });
      pop.appendChild(b);
    });
  }
  document.querySelectorAll('[data-mention]').forEach(function (ta) {
    ta.addEventListener('input', function () {
      var before = ta.value.slice(0, ta.selectionStart), m = /(^|\s)@([\wÀ-ɏ .'-]{0,24})$/.exec(before);
      if (!m || !PEOPLE) { closePop(); return; }
      var q = m[2].replace(/\s+$/, '');
      clearTimeout(mentT);
      mentT = setTimeout(function () {
        fetch(PEOPLE + (PEOPLE.indexOf('?') < 0 ? '?' : '&') + 'q=' + encodeURIComponent(q), { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
          popRows = d.people || [];
          if (!popRows.length) { closePop(); return; }
          if (!pop) { pop = document.createElement('div'); pop.className = 'cm-mention'; document.body.appendChild(pop); }
          popFor = ta; popIdx = 0;
          var r = ta.getBoundingClientRect();
          pop.style.left = (r.left + window.scrollX) + 'px';
          pop.style.top = (r.bottom + window.scrollY + 4) + 'px';
          paintPop();
        }).catch(function () {});
      }, 180);
    });
    ta.addEventListener('keydown', function (e) {
      if (!pop || popFor !== ta) return;
      if (e.key === 'ArrowDown') { popIdx = (popIdx + 1) % popRows.length; paintPop(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { popIdx = (popIdx - 1 + popRows.length) % popRows.length; paintPop(); e.preventDefault(); }
      else if (e.key === 'Enter' || e.key === 'Tab') { choose(popRows[popIdx]); e.preventDefault(); }
      else if (e.key === 'Escape') { closePop(); }
    });
    ta.addEventListener('blur', function () { setTimeout(closePop, 150); });
  });
  document.querySelectorAll('#replybox').forEach(function (f) {
    f.addEventListener('submit', function () { var b = f.querySelector('button.btn-primary'); if (b) { b.disabled = true; b.textContent = 'Sending…'; } });
    f.querySelector('textarea').addEventListener('keydown', function (e) { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) f.requestSubmit(); });
  });

  // ── live: new posts / new replies / unread ──
  var PULSE = root.getAttribute('data-pulse'), pill = document.querySelector('[data-newpill]');
  function pulse() {
    if (!PULSE || document.hidden) return;
    var pid = root.getAttribute('data-post-page'), q = pid ? ('post=' + pid + '&after=' + root.getAttribute('data-after')) : ('since=' + encodeURIComponent(root.getAttribute('data-since') || ''));
    fetch(PULSE + '?' + q, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
      var n = pid ? d.replies : d.posts;
      if (n > 0 && pill) {
        pill.textContent = pid ? (n + ' new repl' + (n === 1 ? 'y' : 'ies') + ' — show') : (n + ' new post' + (n === 1 ? '' : 's') + ' — show');
        pill.classList.add('show');
      }
      document.querySelectorAll('[data-unread]').forEach(function (b) { b.textContent = d.unread; b.hidden = !d.unread; });
    }).catch(function () {});
  }
  if (pill) pill.addEventListener('click', function () {
    var pid = root.getAttribute('data-post-page');
    if (pid) { location.hash = ''; location.reload(); } else { location.href = location.pathname + location.search.replace(/([?&])page=\d+&?/, '$1'); }
  });
  if (PULSE) setInterval(pulse, root.getAttribute('data-post-page') ? 20000 : 60000);

  // ── a reply linked from a notification: show it ──
  if (/^#r\d+$/.test(location.hash)) {
    var el = document.querySelector(location.hash);
    if (el) { el.classList.add('hl'); setTimeout(function () { el.scrollIntoView({ block: 'center' }); }, 60); }
  }
})();
