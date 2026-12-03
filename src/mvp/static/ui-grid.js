/* Adapted from 21st/网格.txt. Decorative only: no application state or requests. */
(function () {
  'use strict';
  function mount() {
    var body = document.body;
    if (!body || !body.hasAttribute('data-ui-surface') || body.dataset.uiSurface === 'galaxy' || document.querySelector('.ui-grid-canvas')) return;
    var canvas = document.createElement('canvas');
    canvas.className = 'ui-grid-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    canvas.setAttribute('role', 'presentation');
    canvas.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:-1;background:#ffffff;';
    var ctx = canvas.getContext('2d', { alpha: false });
    if (!ctx) return;
    body.prepend(canvas);
    var motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    var width = 0, height = 0, dpr = 1, spacing = 45, nodes = [], raf = 0;
    var reduced = motion.matches, visible = !document.hidden, stopped = false;
    var covered = body.classList.contains('ui-galaxy-active') || body.classList.contains('ui-analysis-active');
    var previousFrame = 0, frameCount = 0, connectionChecks = 0, connections = 0;
    var radius = 175, maxDisplacement = 19, connectionDistance = 64, maxNodes = 1100;
    var gridConfig = { size: 1.8, opacity: 1.85, spacing: 45 };
    function gridPalette() {
      if (document.documentElement.dataset.uiTheme === 'light' && body.dataset.uiSurface === 'research') {
        return { background:'#fafafa', line:'161,161,170', point:'113,113,122', lineOpacity:0.34, pointOpacity:0.24 };
      }
      return document.documentElement.dataset.uiTheme === 'light'
        ? { background:'#ffffff', line:'161,161,170', point:'113,113,122', lineOpacity:0.42, pointOpacity:0.32 }
        : { background:'#000000', line:'219,224,234', point:'226,231,240', lineOpacity:1, pointOpacity:1 };
    }
    function gridNumber(value, fallback, minValue, maxValue) { var number = Number(value); return Number.isFinite(number) ? Math.min(maxValue, Math.max(minValue, number)) : fallback; }
    function readGridSettings() {
      var next = {};
      try { next = JSON.parse(localStorage.getItem('workbench-grid-settings') || '{}') || {}; } catch (error) {}
      return { size: gridNumber(next.size, 1.8, 0.5, 3.5), opacity: gridNumber(next.opacity, 1.85, 0.35, 2.5), spacing: gridNumber(next.spacing, 45, 28, 80) };
    }
    function applyGridSettings(next) {
      gridConfig.size = gridNumber(next && next.size, gridConfig.size, 0.5, 3.5);
      gridConfig.opacity = gridNumber(next && next.opacity, gridConfig.opacity, 0.35, 2.5);
      gridConfig.spacing = gridNumber(next && next.spacing, gridConfig.spacing, 28, 80);
      spacing = gridConfig.spacing;
    }
    gridConfig = readGridSettings();
    applyGridSettings(gridConfig);
    var mouse = { x: -1000, y: -1000, previousX: -1000, previousY: -1000, active: false };

    function resetMouse() {
      mouse.x = mouse.previousX = -1000;
      mouse.y = mouse.previousY = -1000;
      mouse.active = false;
    }
    function resetNodes() {
      nodes.forEach(function (node) { node.x = node.baseX; node.y = node.baseY; });
    }
    function resize() {
      width = Math.max(1, window.innerWidth);
      height = Math.max(1, window.innerHeight);
      dpr = Math.min(window.devicePixelRatio || 1, width <= 760 ? 1.25 : 1.5);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      spacing = gridConfig.spacing;
      while ((Math.ceil(width / spacing) + 1) * (Math.ceil(height / spacing) + 1) > maxNodes) spacing += 5;
      connectionDistance = Math.max(64, spacing * 1.42);
      nodes = [];
      for (var i = 0; i <= Math.ceil(width / spacing); i++) {
        for (var j = 0; j <= Math.ceil(height / spacing); j++) {
          nodes.push({ x: i * spacing, y: j * spacing, baseX: i * spacing, baseY: j * spacing,
            radius: (1.05 + ((i * 13 + j * 17) % 11) / 16) * gridConfig.size,
            label: (i * 7).toString(16).toUpperCase() + ':' + (j * 11).toString(16).toUpperCase(),
            pulse: ((i * 1.618 + j * 2.414) % 6.283) });
        }
      }
      resetMouse();
      previousFrame = 0;
      draw();
      start();
    }
    function update(dt) {
      mouse.previousX = mouse.x; mouse.previousY = mouse.y;
      // Follow a small target offset directly so the points ease without spring overshoot.
      var blend = reduced ? 1 : 1 - Math.exp(-dt * 6.5);
      nodes.forEach(function (node) {
        node.pulse += dt * 0.72;
        var dx = node.baseX - mouse.x, dy = node.baseY - mouse.y;
        var distance = Math.hypot(dx, dy);
        var falloff = mouse.active && !reduced && distance < radius ? 1 - distance / radius : 0;
        var influence = falloff * falloff * (3 - 2 * falloff);
        var drift = maxDisplacement * influence;
        var targetX = node.baseX + (distance > 0.1 ? dx / distance * drift : 0);
        var targetY = node.baseY + (distance > 0.1 ? dy / distance * drift : 0);
        node.x += (targetX - node.x) * blend;
        node.y += (targetY - node.y) * blend;
      });
    }
    function draw() {
      var palette = gridPalette();
      ctx.fillStyle = palette.background;
      ctx.fillRect(0, 0, width, height);
      var buckets = new Map();
      nodes.forEach(function (node, index) {
        var key = Math.floor(node.x / connectionDistance) + ',' + Math.floor(node.y / connectionDistance);
        if (!buckets.has(key)) buckets.set(key, []);
        buckets.get(key).push(index);
      });
      connectionChecks = 0; connections = 0;
      ctx.lineWidth = 0.7;
      nodes.forEach(function (node, index) {
        var bx = Math.floor(node.x / connectionDistance), by = Math.floor(node.y / connectionDistance);
        for (var x = bx - 1; x <= bx + 1; x++) {
          for (var y = by - 1; y <= by + 1; y++) {
            var nearby = buckets.get(x + ',' + y);
            if (!nearby) continue;
            nearby.forEach(function (otherIndex) {
              if (otherIndex <= index) return;
              connectionChecks++;
              var other = nodes[otherIndex], dx = node.x - other.x, dy = node.y - other.y;
              var distanceSq = dx * dx + dy * dy;
              if (distanceSq >= connectionDistance * connectionDistance) return;
              var alpha = (1 - Math.sqrt(distanceSq) / connectionDistance) * 0.17 * palette.lineOpacity;
              ctx.strokeStyle = 'rgba(' + palette.line + ',' + alpha + ')';
              ctx.beginPath(); ctx.moveTo(node.x, node.y); ctx.lineTo(other.x, other.y); ctx.stroke();
              connections++;
            });
          }
        }
      });
      nodes.forEach(function (node) {
        var distance = mouse.active && !reduced ? Math.hypot(mouse.x - node.x, mouse.y - node.y) : Infinity;
        var falloff = distance < radius ? 1 - distance / radius : 0;
        var influence = falloff * falloff * (3 - 2 * falloff);
        var pulse = reduced ? 0 : Math.sin(node.pulse);
        var alpha = Math.min(0.99, (0.2 + pulse * 0.05 + influence * 0.15) * gridConfig.opacity * palette.pointOpacity);
        ctx.fillStyle = 'rgba(' + palette.point + ',' + alpha + ')';
        ctx.beginPath(); ctx.arc(node.x, node.y, Math.max(0.5, node.radius + influence * 0.3 + pulse * 0.1), 0, Math.PI * 2); ctx.fill();
      });
      frameCount++;
    }
    window.addEventListener('workbench:theme-change', draw);
    function tick(now) {
      raf = 0;
      if (stopped || !visible || reduced || covered) return;
      if (!previousFrame || now - previousFrame >= 32) {
        var dt = previousFrame ? Math.min(0.05, (now - previousFrame) / 1000) : 1 / 30;
        previousFrame = now; update(dt); draw();
      }
      raf = requestAnimationFrame(tick);
    }
    function start() {
      if (!stopped && visible && !reduced && !covered && !raf) raf = requestAnimationFrame(tick);
    }
    function pause() {
      cancelAnimationFrame(raf); raf = 0; previousFrame = 0;
    }
    function pointerMove(event) {
      if (reduced || !visible || covered || event.pointerType === 'touch') return;
      if (!mouse.active) { mouse.previousX = event.clientX; mouse.previousY = event.clientY; }
      mouse.x = event.clientX; mouse.y = event.clientY; mouse.active = true;
    }
    function ensureGridSettings() {
      if (!document.body || document.body.dataset.uiSurface !== 'research') return;
      var pane = document.querySelector('[data-ui-journey-pane=system]');
      if (!pane || pane.querySelector('[data-grid-settings]')) return;
      var LT = String.fromCharCode(60), GT = String.fromCharCode(62);
      var panel = document.createElement('section');
      panel.className = 'ui-grid-settings';
      panel.setAttribute('data-grid-settings', '');
      panel.innerHTML = LT + 'div class=' + String.fromCharCode(34) + 'ui-grid-settings-head' + String.fromCharCode(34) + GT +
        LT + 'div' + GT + LT + 'strong' + GT + '背景点阵' + LT + '/strong' + GT +
        LT + 'p' + GT + '拖动预览，点击保存后下次打开仍会保留。' + LT + '/p' + GT + LT + '/div' + GT +
        LT + 'span class=' + String.fromCharCode(34) + 'ui-grid-settings-status' + String.fromCharCode(34) + ' data-grid-status' + GT + '未保存' + LT + '/span' + GT + LT + '/div' + GT +
        LT + 'div class=' + String.fromCharCode(34) + 'ui-grid-settings-grid' + String.fromCharCode(34) + GT +
        LT + 'label class=' + String.fromCharCode(34) + 'ui-grid-setting' + String.fromCharCode(34) + GT + LT + 'span' + GT + '小点大小' + LT + 'output data-grid-output=' + String.fromCharCode(34) + 'size' + String.fromCharCode(34) + GT + LT + '/output' + GT + LT + '/span' + GT + LT + 'input type=' + String.fromCharCode(34) + 'range' + String.fromCharCode(34) + 'min=' + String.fromCharCode(34) + '0.5' + String.fromCharCode(34) + 'max=' + String.fromCharCode(34) + '3.5' + String.fromCharCode(34) + ' step=' + String.fromCharCode(34) + '0.05' + String.fromCharCode(34) + ' data-grid-setting=' + String.fromCharCode(34) + 'size' + String.fromCharCode(34) + GT + LT + '/label' + GT +
        LT + 'label class=' + String.fromCharCode(34) + 'ui-grid-setting' + String.fromCharCode(34) + GT + LT + 'span' + GT + '点阵亮度' + LT + 'output data-grid-output=' + String.fromCharCode(34) + 'opacity' + String.fromCharCode(34) + GT + LT + '/output' + GT + LT + '/span' + GT + LT + 'input type=' + String.fromCharCode(34) + 'range' + String.fromCharCode(34) + 'min=' + String.fromCharCode(34) + '0.35' + String.fromCharCode(34) + 'max=' + String.fromCharCode(34) + '2.5' + String.fromCharCode(34) + ' step=' + String.fromCharCode(34) + '0.05' + String.fromCharCode(34) + ' data-grid-setting=' + String.fromCharCode(34) + 'opacity' + String.fromCharCode(34) + GT + LT + '/label' + GT +
        LT + 'label class=' + String.fromCharCode(34) + 'ui-grid-setting' + String.fromCharCode(34) + GT + LT + 'span' + GT + '点阵间距' + LT + 'output data-grid-output=' + String.fromCharCode(34) + 'spacing' + String.fromCharCode(34) + GT + LT + '/output' + GT + LT + '/span' + GT + LT + 'input type=' + String.fromCharCode(34) + 'range' + String.fromCharCode(34) + 'min=' + String.fromCharCode(34) + '28' + String.fromCharCode(34) + 'max=' + String.fromCharCode(34) + '80' + String.fromCharCode(34) + ' step=' + String.fromCharCode(34) + '1' + String.fromCharCode(34) + ' data-grid-setting=' + String.fromCharCode(34) + 'spacing' + String.fromCharCode(34) + GT + LT + '/label' + GT + LT + '/div' + GT +
        LT + 'div class=' + String.fromCharCode(34) + 'ui-grid-settings-actions' + String.fromCharCode(34) + GT + LT + 'button type=' + String.fromCharCode(34) + 'button' + String.fromCharCode(34) + ' data-grid-save' + GT + '保存设置' + LT + '/button' + GT + LT + 'button type=' + String.fromCharCode(34) + 'button' + String.fromCharCode(34) + ' data-grid-reset' + GT + '恢复默认' + LT + '/button' + GT + LT + '/div' + GT + LT + '/section' + GT;
      var status = panel.querySelector('[data-grid-status]');
      var values = function () { return { size: Number(panel.querySelector('[data-grid-setting=size]').value), opacity: Number(panel.querySelector('[data-grid-setting=opacity]').value), spacing: Number(panel.querySelector('[data-grid-setting=spacing]').value) }; };
      var render = function () { ['size', 'opacity', 'spacing'].forEach(function (key) { var input = panel.querySelector('[data-grid-setting=' + key + ']'); var output = panel.querySelector('[data-grid-output=' + key + ']'); input.value = String(gridConfig[key]); output.textContent = key === 'spacing' ? String(Math.round(gridConfig[key])) + ' px' : Number(gridConfig[key]).toFixed(2); }); };
      var preview = function () { applyGridSettings(values()); window.dispatchEvent(new CustomEvent('workbench:grid-settings', { detail: values() })); render(); status.textContent = '预览中'; };
      panel.querySelectorAll('input[type=range]').forEach(function (input) { input.addEventListener('input', preview); });
      panel.querySelector('[data-grid-save]').addEventListener('click', function () { var next = values(); localStorage.setItem('workbench-grid-settings', JSON.stringify(next)); applyGridSettings(next); render(); status.textContent = '已保存'; });
      panel.querySelector('[data-grid-reset]').addEventListener('click', function () { localStorage.removeItem('workbench-grid-settings'); applyGridSettings({ size: 1.8, opacity: 1.85, spacing: 45 }); render(); status.textContent = '已恢复默认'; });
      pane.appendChild(panel);
      render();
    }
    function changedMotion() {
      reduced = motion.matches; pause(); resetMouse(); resetNodes(); draw(); start();
    }
    function changedVisibility() {
      visible = !document.hidden; pause(); resetMouse(); start();
    }
    function changedJourney(event) {
      var nextCovered = body.classList.contains('ui-analysis-active') || event.detail?.key === 'galaxy2';
      if (covered === !!nextCovered) return;
      covered = !!nextCovered; pause(); resetMouse(); start();
    }
    function pointerOut(event) { if (!event.relatedTarget) resetMouse(); }
    function pageHide() { pause(); stopped = true; resetMouse(); }
    function pageShow() { stopped = false; visible = !document.hidden; previousFrame = 0; start(); }
    window.addEventListener('resize', resize, { passive: true });
    window.addEventListener('pointermove', pointerMove, { passive: true });
    window.addEventListener('pointerout', pointerOut, { passive: true });
    window.addEventListener('blur', resetMouse);
    window.addEventListener('pagehide', pageHide);
    window.addEventListener('pageshow', pageShow);
    window.addEventListener('workbench:journey', changedJourney);
    window.addEventListener('workbench:grid-settings', function (event) { applyGridSettings(event.detail || {}); resize(); ensureGridSettings(); });
    var gridSettingsObserver = new MutationObserver(ensureGridSettings);
    gridSettingsObserver.observe(document.body, { childList: true, subtree: true });
    ensureGridSettings();
    document.addEventListener('visibilitychange', changedVisibility);
    motion.addEventListener('change', changedMotion);
    if (!Object.prototype.hasOwnProperty.call(window, '__uiGridSnapshot')) {
      Object.defineProperty(window, '__uiGridSnapshot', { configurable: false, writable: false, value: function () {
        return Object.freeze({ width: width, height: height, dpr: dpr, spacing: spacing, nodeCount: nodes.length,
          running: !!raf && visible && !reduced && !stopped && !covered, reducedMotion: reduced, visible: visible, covered: covered,
          frameCount: frameCount, connectionChecks: connectionChecks, connections: connections, pointerActive: mouse.active,
          nodes: Object.freeze(nodes.map(function (node) { return Object.freeze({ x: node.x, y: node.y, baseX: node.baseX, baseY: node.baseY }); })) });
      } });
    }
    resize();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, { once: true });
  else mount();
}());
