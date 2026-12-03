/* Presentation only: navigation delegates to the existing page handlers. */
(() => {
  'use strict';
  const themeStorageKey = 'workbench-theme-v3';
  const readTheme = () => {
    try {
      const saved = localStorage.getItem(themeStorageKey);
      return saved === 'dark' ? 'dark' : 'light';
    }
    catch (error) { return 'light'; }
  };
  const applyTheme = theme => {
    const next = theme === 'light' ? 'light' : 'dark';
    document.documentElement.dataset.uiTheme = next;
    if (document.body) document.body.dataset.uiTheme = next;
    window.dispatchEvent(new CustomEvent('workbench:theme-change', { detail:{theme:next} }));
  };
  applyTheme(readTheme());
  window.addEventListener('storage', event => {
    if (event.key === themeStorageKey || event.key === null) applyTheme(readTheme());
  });
  const pageSurface = document.documentElement.dataset.uiSurface || document.body?.dataset.uiSurface;
  if (!pageSurface || window.__workbenchUiInstalled) return;
  window.__workbenchUiInstalled = true;
  const surface = pageSurface;
  // The default entrance is the research journey; explicit analysis hashes keep every tool reachable.
  if (surface === 'analysis' && !location.hash && !new URLSearchParams(location.search).has('analysis')) {
    const run = new URLSearchParams(location.search).get('run');
    location.replace('/research' + (run ? '?run=' + encodeURIComponent(run) : ''));
    return;
  }
  document.documentElement.setAttribute('data-ui-booting', '');
  const visibilityMotions = new WeakMap();
  window.__workbenchUiAnimateVisibility = (element, open, kind = 'panel') => {
    if (!element) return Promise.resolve();
    const previous = visibilityMotions.get(element);
    if (!previous && ((open && !element.hidden) || (!open && element.hidden))) return Promise.resolve();
    if (previous?.open === open) return previous.promise;
    const style = !element.hidden ? getComputedStyle(element) : null;
    const current = style ? {opacity:style.opacity,transform:style.transform} : null;
    previous?.animation.cancel();
    if (previous) visibilityMotions.delete(element);
    if (open) element.hidden = false;
    element.inert = !open;
    if (matchMedia('(prefers-reduced-motion: reduce)').matches || typeof element.animate !== 'function') {
      element.hidden = !open;
      return Promise.resolve();
    }
    const isBackdrop = kind === 'backdrop';
    const enter = isBackdrop
      ? {opacity:0}
      : kind === 'drawer'
        ? {opacity:0,transform:'translateX(-14px)'}
        : {opacity:0,transform:'scale(.985)'};
    const exit = isBackdrop
      ? {opacity:0}
      : kind === 'drawer'
        ? {opacity:0,transform:'translateX(-18px)'}
        : {opacity:0,transform:'scale(.99)'};
    const from = current ?? enter;
    const to = open ? {opacity:1,transform:'none'} : exit;
    const animation = element.animate([from,to], {
      duration:isBackdrop ? 130 : kind === 'drawer' ? 180 : 150,
      easing:open ? 'cubic-bezier(.2,.72,.2,1)' : 'cubic-bezier(.4,0,1,1)',
      fill:'both'
    });
    const state = {open,animation,promise:null};
    state.promise = animation.finished.then(() => {
      if (visibilityMotions.get(element) !== state) return;
      if (!open) element.hidden = true;
      element.inert = !open;
      visibilityMotions.delete(element);
      animation.cancel();
    }, () => {});
    visibilityMotions.set(element,state);
    return state.promise;
  };
  let userIntentAt = -Infinity, startup = true, pending = 0, settling = 0, showTimer = 0, hideTimer = 0, contentEnterTimer = 0;
  let loader, loaderLabel, loadingFocus, loaderShownAt = 0, initialEntranceAvailable = true, revealContentOnExit = false;
  const finishLoadingExit = () => {
    if (!loader || pending) { loader?.classList.remove('is-exiting'); return; }
    loader.hidden = true;
    loader.classList.remove('is-exiting');
    startup = false;
    userIntentAt = -Infinity;
    document.body.removeAttribute('data-ui-loading');
    document.body.removeAttribute('aria-busy');
    if (document.activeElement === loader && loadingFocus?.isConnected && !loadingFocus.closest('[inert],[hidden],.hidden')) loadingFocus.focus({preventScroll:true});
    loadingFocus = null;
    // Data refreshes may use the loader, but only the first page load reveals the
    // whole workspace. Journey panes handle their own actual navigation entrance.
    const revealContent = revealContentOnExit;
    revealContentOnExit = false;
    if (revealContent && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      document.body.setAttribute('data-ui-content-entering', '');
      contentEnterTimer = setTimeout(() => document.body.removeAttribute('data-ui-content-entering'), 460);
    }
  };
  const setLoadingVisible = visible => {
    if (!loader) return;
    if (visible) {
      clearTimeout(hideTimer);
      hideTimer = 0;
      clearTimeout(contentEnterTimer);
      contentEnterTimer = 0;
      document.body.removeAttribute('data-ui-content-entering');
      if (!loader.hidden) { loader.classList.remove('is-exiting'); return; }
      revealContentOnExit = startup && initialEntranceAvailable;
      initialEntranceAvailable = false;
      loader.hidden = false;
      loader.classList.remove('is-exiting');
      document.body.setAttribute('data-ui-loading', '');
      loaderShownAt = performance.now();
      loadingFocus = document.activeElement;
      document.body.setAttribute('aria-busy', 'true');
      loader.focus({preventScroll:true});
      return;
    }
    if (loader.hidden || loader.classList.contains('is-exiting') || hideTimer) return;
    const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const exit = () => {
      if (pending || loader.hidden) return;
      loader.classList.add('is-exiting');
      if (reducedMotion) finishLoadingExit();
      else hideTimer = setTimeout(() => { hideTimer = 0; finishLoadingExit(); }, 240);
    };
    const remaining = reducedMotion ? 0 : Math.max(0, 320 - (performance.now() - loaderShownAt));
    if (remaining) hideTimer = setTimeout(() => { hideTimer = 0; exit(); }, remaining);
    else exit();
  };
  const originalFetch = window.fetch.bind(window);
  const isApi = input => {
    try { const url = new URL(typeof input === 'string' || input instanceof URL ? input : input.url, location.href); return url.origin === location.origin && url.pathname.startsWith('/api/v1/'); } catch { return false; }
  };
  const isChatApi = input => {
    try { const url = new URL(typeof input === 'string' || input instanceof URL ? input : input.url, location.href); return url.origin === location.origin && /^\/api\/v1\/research\/runs\/[^/]+\/chat(?:\/|$)/.test(url.pathname); } catch { return false; }
  };
  const updateLoading = () => {
    clearTimeout(showTimer);
    clearTimeout(settling);
    settling = 0;
    if (!loader) return;
    // A response can immediately schedule another read or a render in the next
    // frame. Keep one overlay across that work instead of fading between reads.
    if (!pending) {
      settling = setTimeout(() => { settling = 0; if (!pending) setLoadingVisible(false); }, 240);
      return;
    }
    if (!loader.hidden) { setLoadingVisible(true); return; }
    showTimer = setTimeout(() => { if (pending) setLoadingVisible(true); }, 140);
  };
  const hasForegroundWork = () => startup || pending > 0 || (loader && !loader.hidden) || performance.now() - userIntentAt < 1500;
  // Hold complete operations through JSON parsing, dependent reads and renders.
  // Releasing twice is safe, including an error path followed by finally.
  window.__workbenchUiAcquireLoading = (label, {foregroundOnly = false} = {}) => {
    if (foregroundOnly && !hasForegroundWork()) return () => {};
    pending += 1;
    if (loaderLabel && label) loaderLabel.textContent = label;
    updateLoading();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      pending = Math.max(0, pending - 1);
      updateLoading();
    };
  };
  window.fetch = function(input, options) {
    const foreground = isApi(input) && !isChatApi(input) && hasForegroundWork();
    if (!foreground) return originalFetch(input, options);
    const method = String(options?.method || (typeof input === 'object' && input.method) || 'GET').toUpperCase();
    const release = window.__workbenchUiAcquireLoading(method === 'GET' ? '正在读取工作空间数据' : '正在提交操作，请等待后端响应');
    try {
      return originalFetch(input, options).then(response => { release(); return response; }, error => { release(); throw error; });
    } catch (error) { release(); throw error; }
  };
  // Chat owns its inline progress. Its controls must not arm the global loader
  // for follow-up run/stage reads when a streamed tool call completes.
  const isChatInteraction = target => target instanceof Element && !!target.closest('#ui-research-chat,.chat-modal');
  for (const type of ['click', 'submit']) document.addEventListener(type, event => {
    if (isChatInteraction(event.target)) { userIntentAt = -Infinity; return; }
    if (event.target instanceof Element && event.target.closest('button,form,input[type=submit]')) userIntentAt = performance.now();
  }, true);
  document.addEventListener('keydown', event => {
    if (isChatInteraction(event.target)) userIntentAt = -Infinity;
    if (loader && !loader.hidden && ['Tab','Enter',' ','Escape'].includes(event.key)) { event.preventDefault(); event.stopImmediatePropagation(); loader.focus({preventScroll:true}); }
  }, true);
  document.addEventListener('change', event => {
    if (isChatInteraction(event.target)) { userIntentAt = -Infinity; return; }
    if (event.target instanceof HTMLSelectElement) userIntentAt = performance.now();
  }, true);
  const icons = {
    research:'<rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8M8 12h8M8 16h4"/>',
    dashboard:'<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="11" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><path d="M14 18h7"/>',
    data:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 4 16 4 16 0V5M4 12v7c0 4 16 4 16 0v-7"/>',
    market:'<path d="M4 4v16h17M7 14l4-5 4 3 5-7"/>',
    voc:'<path d="M21 11a8 8 0 0 1-8 8H7l-4 3V11a9 9 0 0 1 18 0Z"/><path d="M8 9h8M8 13h5"/>',
    galaxy:'<ellipse cx="12" cy="12" rx="10" ry="4" transform="rotate(-30 12 12)"/><ellipse cx="12" cy="12" rx="10" ry="4" transform="rotate(45 12 12)"/><circle cx="12" cy="12" r="1"/>',
    opportunities:'<path d="M9 18h6M10 21h4M8 14a7 7 0 1 1 8 0l-1 3H9Z"/>',
    radar:'<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><path d="m12 12 7-7"/>',
    planning:'<path d="M5 4h10l4 4v12H5Z M14 4v5h5M9 13h6M9 17h4"/>',
    validation:'<path d="M8 4h8v9a5 5 0 0 1-10 0V7M9 20l3-3 3 3"/>',
    system:'<path d="M4 4h16v6H4ZM4 14h16v6H4ZM8 7h.01M8 17h.01"/>',
  };
  const icon = name => '<span class="ui-nav-icon" aria-hidden="true"><svg viewBox="0 0 24 24">' + icons[name] + '</svg></span>';
  const navItem = (id,label,tag='') => '<a class="ui-nav-link" data-ui-page="' + id + '" href="' + (id === 'research' ? '/research' : id === 'comments' ? '/douyin-comments' : id === 'galaxy' ? '/review.html' : '/#' + id) + '">' + icon(id==='comments'?'voc':id) + '<span>' + label + '</span>' + (tag ? '<small class="ui-nav-tag">' + tag + '</small>' : '') + '</a>';
  const navGroup = (title,items) => '<div class="ui-nav-group"><div class="ui-nav-group-title">' + title + '</div>' + items.join('') + '</div>';
  const journeyLabels = { brief: '新建研究', 'collection-social': '社交媒体数据抓取', 'collection-commerce': '电商平台数据抓取', decision: '选品决策', deep: '单品深研', planning: '产品优化', discussion: '结果问答', history: '研究记录', sources: '原始资料与导入', system: '设置与执行' };
  let sidebar, utilityPanel, updateNavDrop = () => {}, navLayoutFrame = 0, navNeedsReveal = false;
  const setNavAttribute = (element,name,value) => {
    if (value === null) { if (element.hasAttribute(name)) element.removeAttribute(name); }
    else if (element.getAttribute(name) !== value) element.setAttribute(name,value);
  };
  const scheduleNavLayout = (reveal = false) => {
    navNeedsReveal = navNeedsReveal || reveal;
    if (navLayoutFrame) return;
    navLayoutFrame = requestAnimationFrame(() => {
      navLayoutFrame = 0;
      const shouldReveal = navNeedsReveal;
      navNeedsReveal = false;
      updateNavDrop(shouldReveal);
    });
  };
  const journeyItem = (key, glyph = 'research') => '<a class="ui-nav-link" data-ui-journey="' + key + '" href="/research#journey-' + key + '">' + icon(glyph) + '<span class="ui-nav-copy"><span class="ui-nav-label">' + journeyLabels[key] + '</span><small class="ui-nav-status" aria-live="polite"></small></span></a>';
  const canonicalJourney = key => key === 'scope' ? 'brief' : key;
  let currentJourney = canonicalJourney(/^#journey-([\w-]+)$/.exec(window.location.hash)?.[1] || 'collection-social');
  const revealCurrentJourney = () => {
    if (surface !== 'research' || !sidebar) return;
    scheduleNavLayout(true);
  };
  const syncJourney = (key = currentJourney) => {
    key = canonicalJourney(key);
    if (!sidebar || !Object.prototype.hasOwnProperty.call(journeyLabels, key)) return;
    currentJourney = key;
    const base = window.location.pathname + window.location.search;
    sidebar.querySelectorAll('[data-ui-journey]').forEach(link => {
      if (surface === 'research') {
        setNavAttribute(link,'href',base + '#journey-' + link.dataset.uiJourney);
      }
      setNavAttribute(link,'aria-current',surface === 'research' && link.dataset.uiJourney === key ? 'page' : null);
    });
    revealCurrentJourney();
    scheduleNavLayout();
  };
  window.addEventListener('resize', revealCurrentJourney, { passive:true });
  window.addEventListener('workbench:journey', event => syncJourney(event.detail?.route || event.detail?.key));
  // Work activity is independent of the pane currently being viewed. Chat
  // owns its turn state; periodic research snapshots must not clear it.
  let journeyRunId = null, journeyStatuses = {}, journeyActivity = {}, journeyErrors = {}, journeyStates = {}, chatOutcome = null;
  const chatActivity = new Map();
  const chatWorking = detail => detail?.busy === true && ['queued','running','streaming','pending','submitted','accepted'].includes(detail.status);
  const updateJourneyActivity = () => {
    if (!sidebar) return;
    const conversations = [...chatActivity.values()], answering = conversations.some(chatWorking);
    sidebar.querySelectorAll('.ui-primary-nav [data-ui-journey]').forEach(link => {
      const key = link.dataset.uiJourney, target = link.querySelector('.ui-nav-status');
      const semantic = key === 'discussion' ? chatOutcome?.navState : journeyStates[key];
      const error = key === 'discussion' ? (semantic === 'error' ? {label:'回答异常',message:chatOutcome.error || ''} : null) : journeyErrors[key] || (semantic === 'error' ? {label:'阶段失败',message:''} : null);
      const working = key === 'discussion' ? answering : journeyActivity[key] === true || semantic === 'working';
      const navState = error ? 'error' : working ? 'working' : semantic === 'completed' ? 'completed' : 'idle';
      const label = error?.label || (key === 'discussion' ? answering ? '正在回答' : navState === 'completed' ? '回答已完成' : journeyStatuses[key] || '多轮对话' : journeyStatuses[key]);
      if (target && typeof label === 'string' && target.textContent !== label) target.textContent = label;
      if (link.dataset.working !== String(working)) link.dataset.working = String(working);
      if (link.dataset.error !== String(!!error)) link.dataset.error = String(!!error);
      if (link.dataset.navState !== navState) link.dataset.navState = navState;
      if (error) {
        const message = typeof error === 'string' ? error : error.message || '';
        const summary = (error.label || '研究异常') + (message ? '：' + message : '');
        setNavAttribute(link,'title',summary);
        setNavAttribute(link,'aria-label',journeyLabels[key] + '，' + summary);
      } else {
        setNavAttribute(link,'title',null);
        setNavAttribute(link,'aria-label',null);
      }
      setNavAttribute(link,'aria-busy',String(working));
    });
  };
  const setJourneyRun = runId => {
    if (journeyRunId === runId) return;
    journeyRunId = runId;
    journeyStatuses = {};
    journeyActivity = {};
    journeyErrors = {};
    journeyStates = {};
    chatOutcome = null;
    chatActivity.clear();
    updateJourneyActivity();
  };
  window.addEventListener('workbench:research-context', event => {
    setJourneyRun(event.detail?.run?.id || null);
  });
  window.addEventListener('workbench:journey-status', event => {
    const detail = event.detail;
    if (!detail || typeof detail !== 'object') return;
    const currentRun = window.__workbenchResearchContext?.()?.id || null;
    if (detail.runId !== currentRun) return;
    setJourneyRun(currentRun);
    journeyStatuses = detail;
    for (const [key,label] of Object.entries(detail.labels || {})) {
      if (!Object.prototype.hasOwnProperty.call(journeyLabels,key) || typeof label !== 'string') continue;
      journeyLabels[key] = label;
      sidebar?.querySelectorAll('[data-ui-journey="' + key + '"] .ui-nav-label').forEach(node => {
        if (node.textContent !== label) node.textContent = label;
      });
    }
    journeyActivity = detail.working || {};
    journeyStates = detail.states || {};
    updateJourneyActivity();
    scheduleNavLayout();
  });
  window.addEventListener('workbench:journey-errors', event => {
    const detail = event.detail;
    if (!detail || typeof detail !== 'object') return;
    const currentRun = window.__workbenchResearchContext?.()?.id || null;
    if (detail.runId !== currentRun) return;
    setJourneyRun(currentRun);
    journeyErrors = detail.errors || {};
    updateJourneyActivity();
  });
  window.addEventListener('workbench:chat-activity', event => {
    const detail = event.detail;
    const currentRun = window.__workbenchResearchContext?.()?.id || null;
    if (!detail || !currentRun || detail.runId !== currentRun) return;
    setJourneyRun(currentRun);
    const key = detail.conversationId || '__draft__';
    if (Array.isArray(detail.workingConversationIds)) {
      chatActivity.clear();
      for (const id of detail.workingConversationIds) chatActivity.set(String(id), {busy:true,status:'running'});
    } else if (chatWorking(detail)) chatActivity.set(key, {busy:true,status:detail.status});
    else chatActivity.delete(key);
    const terminal = detail.navState || (['completed','succeeded'].includes(detail.status) ? 'completed' : ['failed','error','errored','interrupted'].includes(detail.status) ? 'error' : 'idle');
    chatOutcome = ['completed','error'].includes(terminal) ? {navState:terminal,error:detail.error || ''} : null;
    updateJourneyActivity();
  });
  document.addEventListener('click', event => {
    const link = event.target instanceof Element ? event.target.closest('a[data-ui-journey]') : null;
    if (!link || !sidebar || (!sidebar.contains(link) && !utilityPanel?.contains(link)) || surface !== 'research' || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const key = link.dataset.uiJourney;
    if (typeof window.__workbenchJourneyNavigate === 'function') window.__workbenchJourneyNavigate(key);
    else { window.location.hash = 'journey-' + key; syncJourney(key); }
  });
  const titles = {research:'商品研究工作台',comments:'抖音评论采集',dashboard:'经营驾驶舱',data:'数据中心',market:'市场洞察',voc:'消费者洞察',galaxy:'评论星云',opportunities:'商品机会池',radar:'竞品雷达',planning:'商品企划',validation:'上市验证',system:'系统与执行'};
  const validGalaxyHref = () => {
    const actual = document.getElementById('reviewGalaxy');
    if (actual?.getAttribute('href')) { const url = new URL(actual.getAttribute('href'),location.origin); if(url.origin === location.origin && url.pathname === '/review.html' && url.searchParams.has('run_id'))return url.pathname + url.search; }
    const project = document.getElementById(surface === 'analysis' ? 'projSelect' : 'project')?.value;
    return '/review.html' + (project && /^\d+$/.test(project) ? '?project_id=' + encodeURIComponent(project) : '');
  };
  const setup = () => {
    sidebar = document.createElement('aside'); sidebar.className='ui-sidebar ui-top-navigation'; sidebar.id='ui-sidebar'; sidebar.setAttribute('aria-label','应用导航');
    sidebar.innerHTML = '<div class="ui-top-identity"><a class="ui-logo" href="/research"><span class="ui-logo-mark" aria-hidden="true">✳</span><span>商品企划<small>Product intelligence</small></span></a><div class="ui-project-nav-slot" hidden></div></div><nav class="ui-primary-nav" aria-label="研究流程"><span class="ui-nav-glass" aria-hidden="true"></span><span class="ui-nav-drop" aria-hidden="true" hidden></span><div class="ui-primary-scroll"><div class="ui-primary-track">' +
    journeyItem('collection-social','voc') + journeyItem('collection-commerce','market') + journeyItem('decision','opportunities') + journeyItem('discussion','voc') +
    '</div></div></nav><div class="ui-navigation-actions"><button type="button" class="ui-utility-toggle" aria-label="更多工作空间入口" aria-expanded="false" aria-controls="ui-utility-panel"><span aria-hidden="true">•••</span></button></div><nav id="ui-utility-panel" class="ui-utility-panel" aria-label="更多工作空间入口" hidden>' +
    navGroup('研究任务',[journeyItem('brief','research'),journeyItem('history','dashboard'),journeyItem('deep','voc'),journeyItem('planning','planning')]) +
    navGroup('工作空间',[journeyItem('sources','data'),journeyItem('system','system')]) +
    (surface === 'analysis' ? navGroup('分析工具',[navItem('dashboard','经营驾驶舱'),navItem('data','数据中心'),navItem('market','市场洞察'),navItem('voc','消费者洞察'),navItem('opportunities','商品机会池'),navItem('radar','竞品雷达','待开发'),navItem('planning','商品企划','待开发'),navItem('validation','上市验证','待开发'),navItem('system','系统与执行')]) : navGroup('工具入口',[navItem('dashboard','分析工具'), ...(surface === 'comments' ? [navItem('comments','当前采集工具')] : [])])) + '</nav>';
    const themeToggle = document.createElement('button');
    themeToggle.type = 'button';
    themeToggle.className = 'ui-theme-toggle';
    themeToggle.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"></circle><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"></path></svg>';
    sidebar.querySelector('.ui-navigation-actions').prepend(themeToggle);
    document.body.prepend(sidebar);
    applyTheme(document.documentElement.dataset.uiTheme);
    const syncThemeToggle = () => {
      const light = document.documentElement.dataset.uiTheme === 'light';
      const label = light ? '切换到深色模式' : '切换到浅色模式';
      themeToggle.setAttribute('aria-label', label);
      themeToggle.title = label;
      themeToggle.setAttribute('aria-pressed', String(light));
      themeToggle.innerHTML = light
        ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.2 15.1A8.5 8.5 0 0 1 8.9 3.8 8.5 8.5 0 1 0 20.2 15.1Z"></path></svg>'
        : '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"></circle><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"></path></svg>';
    };
    themeToggle.addEventListener('click', () => {
      const next = document.documentElement.dataset.uiTheme === 'light' ? 'dark' : 'light';
      try { localStorage.setItem(themeStorageKey, next); } catch (error) {}
      applyTheme(next);
    });
    window.addEventListener('workbench:theme-change', syncThemeToggle);
    syncThemeToggle();
    utilityPanel=sidebar.querySelector('.ui-utility-panel');
    document.body.append(utilityPanel);
    const backdrop=document.createElement('button'); backdrop.className='ui-nav-backdrop'; backdrop.type='button'; backdrop.tabIndex=-1; backdrop.setAttribute('aria-label','关闭导航'); document.body.append(backdrop);
    const top=document.createElement('div'); top.className='ui-topline';
    top.innerHTML='<div class="ui-breadcrumb"><button type="button" class="ui-menu" aria-label="打开应用导航" aria-expanded="false" aria-controls="ui-sidebar">☰</button><span>工作空间</span><span aria-hidden="true">/</span><strong id="ui-current-title"></strong></div><div class="ui-topline-actions"><span class="ui-workspace-label">LOCAL WORKSPACE</span><a class="ui-galaxy-link" data-ui-page="galaxy" href="/review.html">评论星云 ↗</a></div>';
    document.body.append(top);
    loader=document.createElement('div'); loader.className='ui-request-loader'; loader.hidden=true; loader.tabIndex=-1; loader.setAttribute('role','status'); loader.setAttribute('aria-live','polite'); loader.setAttribute('aria-atomic','true');
    loader.innerHTML='<div class="ui-loader-orbit" aria-hidden="true"><div class="ui-loader-ring"></div><div class="ui-loader-word">'+Array.from('Generating').map((c,i)=>'<span style="--letter-index:'+i+'">'+c+'</span>').join('')+'</div></div><p>正在读取工作空间数据</p>';
    document.body.append(loader); loaderLabel=loader.querySelector('p');
    if (location.protocol !== 'file:') setLoadingVisible(true);
    document.documentElement.removeAttribute('data-ui-booting');
    updateLoading();
    const menu=sidebar.querySelector('.ui-utility-toggle'), utility=utilityPanel;
    const setMenu=(open,returnFocus=false)=>{document.body.classList.toggle('ui-nav-open',open);setNavAttribute(menu,'aria-expanded',String(open));window.__workbenchUiAnimateVisibility(utility,open);if(returnFocus)menu.focus();if(open)utility.querySelector('a')?.focus();};
    window.addEventListener('workbench:journey', () => setMenu(false));
    setMenu(false); menu.onclick=()=>setMenu(menu.getAttribute('aria-expanded')!=='true'); backdrop.onclick=()=>setMenu(false,true);
    document.addEventListener('pointerdown',event=>{if(menu.getAttribute('aria-expanded')==='true'&&!sidebar.contains(event.target)&&!utility.contains(event.target))setMenu(false);});
    utility.addEventListener('click',event=>{if(event.target.closest('a'))setMenu(false);});
    document.addEventListener('keydown',event=>{if(event.key==='Escape'&&document.body.classList.contains('ui-nav-open')){event.preventDefault();setMenu(false,true);}});
    const primary=sidebar.querySelector('.ui-primary-nav'),scroller=primary.querySelector('.ui-primary-scroll'),drop=primary.querySelector('.ui-nav-drop');
    if (typeof window.__workbenchLiquidMount === 'function') window.__workbenchLiquidMount(primary,drop);
    updateNavDrop=(reveal=false)=>{
      const selected=primary.querySelector('[aria-current=page]');
      if(!selected){if(!drop.hidden)drop.hidden=true;return;}
      let rect=selected.getBoundingClientRect();
      const base=primary.getBoundingClientRect(),viewport=scroller.getBoundingClientRect();
      const scrollLeft=scroller.scrollLeft,clientWidth=scroller.clientWidth,scrollWidth=scroller.scrollWidth;
      const shouldScroll=reveal&&surface==='research'&&scrollWidth>clientWidth&&(rect.left<viewport.left||rect.right>viewport.right);
      const nextScroll=shouldScroll?Math.max(0,Math.min(scrollWidth-clientWidth,scrollLeft+rect.left-viewport.left-(clientWidth-rect.width)/2)):scrollLeft;
      if(nextScroll!==scrollLeft){scroller.scrollLeft=nextScroll;rect=selected.getBoundingClientRect();}
      const width=rect.width+'px',height=rect.height+'px',transform='translate('+ (rect.left-base.left-primary.clientLeft) +'px, '+ (rect.top-base.top-primary.clientTop) +'px)';
      if(drop.hidden)drop.hidden=false;
      if(drop.style.width!==width)drop.style.width=width;
      if(drop.style.height!==height)drop.style.height=height;
      if(drop.style.transform!==transform)drop.style.transform=transform;
    };
    scroller.addEventListener('scroll',()=>scheduleNavLayout(),{passive:true});
    scroller.addEventListener('wheel',event=>{if(event.deltaY)event.preventDefault();},{passive:false});
    let headerHeight='';
    const syncHeaderLayout=()=>{const height=Math.ceil(sidebar.getBoundingClientRect().height)+'px';if(height!==headerHeight){headerHeight=height;document.documentElement.style.setProperty('--ui-header-height',height);}scheduleNavLayout(true);};
    const headerObserver=new ResizeObserver(syncHeaderLayout);headerObserver.observe(primary);headerObserver.observe(sidebar);syncHeaderLayout();window.addEventListener('resize',syncHeaderLayout,{passive:true});document.fonts?.ready.then(syncHeaderLayout);
    const syncCurrent=()=>{
      const current=surface==='research'?'research':surface==='comments'?'comments':document.querySelector('.page.active')?.id.replace('page-','')||'dashboard';
    const title=document.getElementById('ui-current-title'),label=surface==='research'?'商品研究':titles[current]||'商品企划';if(title.textContent!==label)title.textContent=label;
      sidebar.querySelectorAll('[data-ui-page]').forEach(link=>setNavAttribute(link,'aria-current',link.dataset.uiPage===current?'page':null));
    const galaxyHref=validGalaxyHref();document.querySelectorAll('a[data-ui-page="galaxy"]').forEach(link=>setNavAttribute(link,'href',galaxyHref));
    syncJourney();
    };
    const navigate=id=>{if(id==='system')window.showSystem?.();else document.querySelector('#mainnav .nav-item[data-page="'+id+'"]')?.click();history.replaceState(null,'',location.pathname+location.search+'#'+id);syncCurrent();};
    document.addEventListener('click',event=>{
      const link=event.target instanceof Element?event.target.closest('a[data-ui-page]'):null;if(!link||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
      const id=link.dataset.uiPage;if(id==='galaxy'){setNavAttribute(link,'href',validGalaxyHref());return;}
      if(surface==='analysis'&&!['research','comments'].includes(id)){event.preventDefault();navigate(id);setMenu(false);window.scrollTo({top:0,behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'instant':'smooth'});}
    });
    if(surface==='analysis'){
      const observer=new MutationObserver(syncCurrent);document.querySelectorAll('.page').forEach(page=>observer.observe(page,{attributes:true,attributeFilter:['class']}));
      const fromHash=()=>{const id=location.hash.slice(1);if(id&&titles[id]&&!['research','comments','galaxy'].includes(id))navigate(id);};addEventListener('hashchange',fromHash);fromHash();
    }
    const reviewLink=document.getElementById('reviewGalaxy');if(reviewLink)new MutationObserver(syncCurrent).observe(reviewLink,{attributes:true,attributeFilter:['href']});
    for(const id of ['projSelect','project']) { const select=document.getElementById(id); if(select) { select.addEventListener('change',syncCurrent); new MutationObserver(syncCurrent).observe(select,{childList:true}); } }
    syncCurrent();
    const wrapTables=()=>document.querySelectorAll(surface==='research'?'.layout table':'main table').forEach(table=>{if(table.closest('.ui-table-wrap,.table-scroll'))return;const wrap=document.createElement('div');wrap.className='ui-table-wrap';table.before(wrap);wrap.append(table);});
    wrapTables();const content=document.querySelector(surface==='research'?'.layout':'main');if(content)new MutationObserver(wrapTables).observe(content,{childList:true,subtree:true});
    if(surface==='research'){
      // Reports remain sandboxed. This only themes a read-only copy of the registered HTML.
      const reportCss='html{color-scheme:dark;background:#000000;color:#eef0f4}body{margin:24px auto;max-width:1120px;padding:0 20px;background:transparent;color:#e2e5ec;font:14px/1.8 system-ui,Microsoft YaHei,sans-serif}h1,h2,h3{color:#eef0f4;letter-spacing:-.025em}h1{font-size:25px}h2{margin-top:32px;font-size:19px}p{color:#aab0be}a{color:#d6dfec}pre{background:rgba(255,255,255,.025);color:#bac1cf;border:1px solid rgba(255,255,255,.1);border-radius:12px;padding:18px;white-space:pre-wrap;overflow-wrap:anywhere}.notice{background:rgba(227,187,122,.05);color:#ddc8a5;border:1px solid rgba(227,187,122,.2);border-radius:12px}.scroll{max-width:100%;overflow:auto;border:1px solid rgba(255,255,255,.1);border-radius:12px;scrollbar-width:thin}table{border-collapse:collapse;font-size:12px}td,th{border:1px solid rgba(255,255,255,.09);padding:11px;min-width:90px}th{background:#151821;color:#eef0f4}td{color:#b8bfcd}tbody tr:nth-child(even){background:rgba(255,255,255,.018)}svg{width:100%;max-width:760px;border:1px solid rgba(255,255,255,.08);border-radius:14px}svg>rect[fill="#f5f8fb"]{fill:#0d101a}svg text[fill="#14262f"]{fill:#e2e5ec}svg text[fill="#52636c"]{fill:#a0a8b8}svg text[fill="#935208"]{fill:#e3bb7a}@media(max-width:600px){body{padding:0 12px;margin:16px auto}h1{font-size:21px}pre{padding:12px;font-size:11px}}';
      const reportViewCss=reportCss.replace('background:#000000','background:rgba(0,0,0,.64)');
      const strictPolicy="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
      const pendingReports=new Map();
      const escapeAttr=value=>value.replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;');
      const placeholder=message=>'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+escapeAttr(strictPolicy)+'"><style>'+reportViewCss+'</style></head><body><p>'+message+'</p></body></html>';
      const scanReports=()=>{
        for(const [frame,job] of pendingReports)if(!frame.isConnected||frame.getAttribute('src')!==job.src){job.controller.abort();pendingReports.delete(frame);}
        document.querySelectorAll('iframe.stage-preview').forEach(frame=>{
          const src=frame.getAttribute('src');if(!src||frame.dataset.uiReportSrc===src)return;
          let url;try{url=new URL(src,location.href);}catch{return;}
          if(url.origin!==location.origin||!/^https?:$/.test(url.protocol)||url.username||url.password||!new RegExp('^/api/v1/research/runs/[^/]+/artifacts/[^/]+/preview$').test(url.pathname)||url.search||url.hash||frame.getAttribute('sandbox')!=='')return;
          frame.dataset.uiReportSrc=src;frame.dataset.uiReportState='loading';frame.srcdoc=placeholder('正在读取阶段结果…');
          const controller=new AbortController(),job={src,controller};pendingReports.set(frame,job);
          const current=()=>frame.isConnected&&frame.getAttribute('src')===src&&pendingReports.get(frame)===job;
          originalFetch(url.href,{credentials:'same-origin',redirect:'error',signal:controller.signal}).then(async response=>{
            if(!response.ok||!response.headers.get('content-type')?.includes('text/html'))throw Error('Preview unavailable');
            const source=await response.text();if(!current())return;
            const doc=new DOMParser().parseFromString(source,'text/html');
            // HTTP sandbox and frame-ancestors are enforced by the existing iframe, not meta.
            const policy=(response.headers.get('content-security-policy')||'').split(';').map(part=>part.trim()).filter(part=>part&&!/^(sandbox|frame-ancestors|report-uri|report-to)(?: |$)/i.test(part)).join('; ');
            for(const value of [policy,strictPolicy].filter(Boolean)){const meta=doc.createElement('meta');meta.httpEquiv='Content-Security-Policy';meta.content=value;doc.head.prepend(meta);}
            doc.querySelectorAll('base').forEach(base=>base.remove());
            const style=doc.createElement('style');style.dataset.workbenchReport='theme';style.textContent=reportViewCss;doc.head.append(style);
            const themed='<!doctype html>'+doc.documentElement.outerHTML;
            frame.srcdoc=themed;frame.dataset.uiReportState='ready';
          }).catch(error=>{if(current()&&error.name!=='AbortError'){frame.dataset.uiReportState='error';frame.srcdoc=placeholder('阶段结果暂时无法读取，请使用上方完整 HTML 链接查看或刷新重试。');}}).finally(()=>{if(pendingReports.get(frame)===job)pendingReports.delete(frame);});
        });
      };
      const result=document.getElementById('result');if(result){new MutationObserver(scanReports).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['src']});scanReports();}
      const reportDialog=document.getElementById('ui-stage-report-dialog'),reportFrame=reportDialog?.querySelector('iframe'),reportExpand=reportDialog?.querySelector('[data-report-expand]');
      if(reportDialog&&reportFrame&&reportExpand){
        const reportUrl=value=>{try{const url=new URL(value,location.href);return url.origin===location.origin&&!url.username&&!url.password&&!url.search&&!url.hash&&/^\/api\/v1\/research\/runs\/[^/]+\/artifacts\/[^/]+\/preview$/.test(url.pathname)?url:null;}catch{return null;}};
        const clearReport=()=>{reportFrame.removeAttribute('src');reportFrame.removeAttribute('srcdoc');delete reportFrame.dataset.uiReportSrc;delete reportFrame.dataset.uiReportState;reportDialog.dataset.expanded='false';reportExpand.textContent='全屏';reportExpand.title='全屏阅读';reportExpand.setAttribute('aria-expanded','false');document.body.classList.remove('ui-report-open');};
        document.addEventListener('click',event=>{
          const link=event.target instanceof Element?event.target.closest('a[data-ui-report-open]'):null;if(!link||event.button!==0||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
          const url=reportUrl(link.href);if(!url)return;event.preventDefault();clearReport();
          reportDialog.querySelector('#ui-stage-report-title').textContent=link.closest('.stage-report-entry')?.querySelector('span')?.textContent||'完整研究报告';
          document.body.classList.add('ui-report-open');reportDialog.showModal();reportFrame.src=url.href;
        });
        reportExpand.addEventListener('click',()=>{const expanded=reportDialog.dataset.expanded!=='true';reportDialog.dataset.expanded=String(expanded);reportExpand.textContent=expanded?'还原':'全屏';reportExpand.title=expanded?'还原报告大小':'全屏阅读';reportExpand.setAttribute('aria-expanded',String(expanded));});
        reportDialog.querySelector('[data-report-close]').addEventListener('click',()=>reportDialog.close());
        reportDialog.addEventListener('click',event=>{if(event.target===reportDialog)reportDialog.close();});
        reportDialog.addEventListener('cancel',event=>{event.preventDefault();reportDialog.close();});
        window.addEventListener('keydown',event=>{if(event.key==='Escape'&&reportDialog.open){event.preventDefault();reportDialog.close();}},true);
        reportDialog.addEventListener('close',clearReport);
      }
    }
    window.__workbenchUiSnapshot=()=>({surface,pending,loaderVisible:!loader.hidden,active:surface==='analysis'?document.querySelector('.page.active')?.id.replace('page-',''):sidebar.querySelector('[aria-current="page"]')?.dataset.uiPage,menuOpen:document.body.classList.contains('ui-nav-open')});
  };
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',setup,{once:true});else setup();
})();
