// Aliyun NoCaptcha PC (g.alicdn.com/sd/ncpc/nc.js, nc_pc.js) reduced to what the solver meets:
// the nc_<i>_ DOM, the drag handler (clientX only; mousemove/mouseup on document; snap back when
// released short), and the verdict classes. Parameters (query string):
//   index=N   the nc index (default 1)          mount=MS   render the widget after MS ms
//   mode=ok   pass: btn_ok, then tell the parent (baxia hides the dialog and resends)
//   mode=warn fail: btn_warn on the handle, nc_err on its parent; esc=100|200|260 then shows that harder
//             challenge (#nc_<i>_clickCaptcha, #nc_<i>_imgCaptcha, #nc_<i>_cc .nc-cc-body), as nc_pc.js does
//   mode=block   hard block after the drag (code 300): .errloading with (error:XXXXXX)
//   mode=blocknow  that block already showing      mode=stuck  pass, but the dialog never closes
//   mode=nowidget  never render a slider           extra=PX   the handle must go PX further than it can
//   delay=MS  verification time (default 300)      cover=1    a transparent layer over the slider
(function () {
  const P = new URLSearchParams(location.search);
  const I = P.get('index') || '1';
  const mode = P.get('mode') || 'ok';
  const delay = +(P.get('delay') || 300);
  const mount = +(P.get('mount') || 0);
  const extra = +(P.get('extra') || 0);
  const cover = P.get('cover') === '1';
  const esc = P.get('esc');
  const pre = 'nc_' + I + '_';
  const top = window.top;
  if (top !== window) top.__watch(document, 'punish');
  const root = window.__ncRoot;
  top.__verifications = 0;

  const css = document.createElement('style');
  // The rules of nc_pc.js's own stylesheet that decide geometry and stacking (handle z 2 over text z 1).
  css.textContent = [
    '.nc_wrapper { width: 300px; }',
    '.nc_scale { width: auto; height: 34px; background: #e8e8e8; position: relative; margin: 0; padding: 0; }',
    '.nc_scale .nc_bg { position: absolute; height: 100%; left: 0; width: 0; background: #7ac23c; }',
    '.nc_scale span { text-align: center; width: 40px; height: 32px; line-height: 32px; border: 1px solid #ccc;',
    '  position: absolute; left: 0; cursor: move; background: #fff; z-index: 2; }',
    '.nc_scale span.nc-lang-cnt { float: none; width: auto; height: auto; border: none; position: static;',
    '  cursor: inherit; background: none; z-index: 0; display: inline; }',
    '.nc_scale .scale_text { width: 100%; height: 100%; text-align: center; position: absolute; z-index: 1;',
    '  background: transparent; color: #9c9c9c; line-height: 34px; font-size: 12px; cursor: pointer; }',
    '.nc_scale .btn_ok, .nc_scale .btn_warn { z-index: 3; }',
    '.nc_scale .button_move { transition: left .5s; }',
    '.errloading { width: 290px; padding: 8px; border: 1px solid #f60; }',
  ].join('\n');
  document.head.appendChild(css);

  function render() {
    if (mode === 'nowidget') { root.innerHTML = '<p>loading...</p>'; return; }
    if (mode === 'blocknow') { block(); return; }
    root.innerHTML =
      '<div id="' + pre + 'wrapper" class="nc_wrapper">' +
      '<div id="' + pre + 'n1t" class="nc_scale">' +
      '<div id="' + pre + '_bg" class="nc_bg"></div>' +
      '<span id="' + pre + 'n1z" class="nc_iconfont btn_slide">&gt;</span>' +
      '<div id="' + pre + '_scale_text" class="scale_text"><span class="nc-lang-cnt">Please slide to verify</span></div>' +
      '</div></div>' +
      // nc_pc.js's template carries the harder challenges hidden (and #nc_<i>_cc empty) from the start.
      '<div id="' + pre + 'clickCaptcha" class="clickCaptcha" style="display:none;height:200px"></div>' +
      '<div id="' + pre + 'imgCaptcha" class="imgCaptcha" style="display:none;height:80px"><input type="text"></div>' +
      '<div id="' + pre + 'cc"></div>' +
      '<a id="' + pre + 'refresh1" href="#refresh" style="display:block;margin-top:8px">refresh</a>';
    if (cover) {
      root.style.position = 'relative';
      root.insertAdjacentHTML('beforeend', '<div id="overlay" style="position:absolute;left:0;top:0;right:0;bottom:0;z-index:10"></div>');
    }
    bind();
  }

  function block() {
    root.innerHTML = '<div class="errloading"><i class="nc_iconfont icon_warn">!</i>Sorry, we have detected unusual traffic. ' +
      'Please <a id="' + pre + 'refresh1" href="#refresh">refresh</a> and try again.(error:aB3xYz)</div>';
  }

  function bind() {
    const btn = document.getElementById(pre + 'n1z');
    const bar = document.getElementById(pre + 'n1t');
    const bg = document.getElementById(pre + '_bg');
    const txt = document.getElementById(pre + '_scale_text');
    // nc_pc.js makeScale: s.btn.onmousedown = s.txt.onmousedown = o
    btn.onmousedown = txt.onmousedown = function (ev) {
      const v = ev.clientX, b = btn.offsetWidth, y = bar.offsetWidth - b + extra, k = btn.offsetLeft;
      const x = bar.getBoundingClientRect().left;
      function move(e) {
        const t = e.clientX, o = Math.min(y, Math.max(-2, k + (t - v)));
        top.__moves.push([t, Math.round(e.timeStamp)]);
        btn.style.left = o + 'px';
        bg.style.width = Math.max(0, o) + 'px';
        const i = x + bar.offsetWidth;
        if (t >= i && (o < y || t - k < y)) { up(); return; }
        const a = btn.getBoundingClientRect().left;
        if (o === y || t - a - b === y) finish();
      }
      function up() {
        const t = parseInt(btn.style.left, 10);
        if (t < y) {
          btn.classList.add('button_move');
          btn.style.left = '0px';
          bg.style.width = '0px';
          setTimeout(() => btn.classList.remove('button_move'), 500);
        }
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
      }
      function finish() {
        btn.onmousedown = txt.onmousedown = null;
        document.removeEventListener('mousemove', move);
        document.removeEventListener('mouseup', up);
        verify(btn);
      }
      document.addEventListener('mousemove', move);
      document.addEventListener('mouseup', up);
    };
  }

  // onScaleReady -> analyze.jsonp -> onScaleReadyCallback
  function verify(btn) {
    top.__verifications += 1;
    document.getElementById(pre + '_scale_text').innerHTML = '<b>Verifying...</b>';
    setTimeout(() => {
      if (mode === 'ok' || mode === 'stuck') {
        btn.className = 'nc_iconfont btn_ok';
        document.getElementById(pre + '_scale_text').innerHTML = '<b>Verified</b>';
        if (mode === 'ok') setTimeout(() => window.parent.postMessage('child@=_=@' + encodeURIComponent('{"queryToken":"x"}'), '*'), 150);
      } else if (mode === 'warn') {
        btn.classList.add('nc_iconfont', 'btn_warn');
        btn.parentNode.classList.add('nc_err');
        // onScale100/200 fetch their challenge first (jsonp), so it shows a moment after the warning.
        if (esc) setTimeout(() => {
          if (esc === '100') document.getElementById(pre + 'clickCaptcha').style.display = 'block';
          if (esc === '200') document.getElementById(pre + 'imgCaptcha').style.display = 'block';
          if (esc === '260') document.getElementById(pre + 'cc').innerHTML = '<div class="nc-cc-body">pick the images</div>';
        }, 150);
      } else if (mode === 'block') {
        block();
      }
    }, delay);
  }

  if (mount) setTimeout(render, mount); else render();
})();
