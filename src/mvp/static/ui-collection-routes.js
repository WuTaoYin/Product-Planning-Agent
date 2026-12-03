/* Per-research collection choices. Providers and readiness come from the backend. */
(() => {
  'use strict';
  if (document.documentElement.dataset.uiSurface !== 'research') return;

  const API = '/api/v1/research';
  const groups = [
    { title: '社交内容与评论', platforms: ['douyin', 'xiaohongshu', 'bilibili', 'weibo'] },
    { title: '电商商品', platforms: ['taobao', 'tmall', 'jd'] },
  ];
  const names = { douyin: '抖音', xiaohongshu: '小红书', bilibili: 'B站', weibo: '微博', taobao: '淘宝', tmall: '天猫', jd: '京东' };
  const node = (tag, text, className) => {
    const result = document.createElement(tag);
    if (text !== undefined) result.textContent = text;
    if (className) result.className = className;
    return result;
  };
  const researchState = () => typeof state === 'undefined' ? null : state;
  const model = { capabilities: null, draft: {}, saved: {}, selected: {}, runId: null, busy: false, message: '', error: false };
  const views = [];
  let mounted = false;

  const routing = () => model.capabilities?.collection_routes || {};
  const defaults = () => Object.fromEntries(Object.entries(routing()).map(([platform, info]) => [platform, info.default]));
  const optionFor = (platform, value) => routing()[platform]?.options?.find(option => option.id === value);
  const routesEqual = (a, b) => Object.keys({ ...a, ...b }).every(key => a[key] === b[key]);
  const changed = () => !routesEqual(model.selected, model.saved);
  const supportedRunPlatforms = () => researchState()?.run?.settings?.platforms || Object.keys(names);

  function lockReason() {
    const current = researchState();
    const run = current?.run;
    if (!run) return '请先选择一个研究任务。';
    if (run.mode !== 'live' || run.synthetic) return '当前使用历史数据或模拟回测，无需在线采集。';
    if (current.mutating || model.busy) return '正在保存或处理任务，请稍候。';
    const dispatch = run.agent_dispatch || {};
    if (['running', 'queued', 'active', 'starting', 'cancelling'].includes(run.status) ||
        ['pending', 'queued', 'running', 'active', 'dispatching'].includes(dispatch.status) ||
        run.execution_owner?.state === 'running' ||
        (typeof dispatchActive === 'function' && dispatchActive(run))) return '当前任务正在执行，结束或暂停后可调整采集方式。';
    if (dispatch.status === 'unknown' || dispatch.requires_reconciliation ||
        (typeof dispatchUncertain === 'function' && dispatchUncertain(run))) return '请先核对当前任务的执行状态，再调整采集方式。';
    if (['sampling_append_request', 'source_retry_request', 'comment_retry_request'].some(key => run[key])) return '已有未完成的采集请求，处理完成后可调整采集方式。';
    return '';
  }

  function setCapabilities(capabilities) {
    model.capabilities = capabilities || null;
    model.draft = { ...defaults(), ...model.draft };
    for (const view of views) buildRows(view);
    sync(true);
  }

  function statusText(option) {
    if (!option || option.available === false) return '暂未接入';
    if (option.configured === true) return '已配置';
    if (option.requires_browser) return '需本地登录';
    return '待配置';
  }

  function buildRows(view) {
    view.groups.replaceChildren();
    view.rows = [];
    const supported = view.kind === 'run' ? supportedRunPlatforms() : Object.keys(names);
    for (const group of groups) {
      const section = node('section', undefined, 'ui-collection-route-group');
      section.append(node('h3', group.title));
      let count = 0;
      for (const platform of group.platforms) {
        if (!supported.includes(platform)) continue;
        const info = routing()[platform];
        const field = node('fieldset', undefined, 'ui-collection-route-row');
        field.dataset.collectionPlatform = platform;
        field.append(node('legend', names[platform]));
        const choices = node('div', undefined, 'ui-collection-route-choices');
        const inputs = [];
        for (const value of ['local', 'api']) {
          const option = optionFor(platform, value);
          const label = node('label', undefined, 'ui-collection-route-option');
          const input = node('input');
          input.type = 'radio';
          input.name = 'collection-route-' + view.kind + '-' + platform;
          input.value = value;
          input.setAttribute('aria-describedby', 'collection-route-detail-' + view.kind + '-' + platform);
          const copy = node('span');
          copy.append(node('strong', option?.label || (value === 'local' ? '本地 Skill' : 'API')),
            node('small', statusText(option)));
          label.append(input, copy);
          input.addEventListener('change', () => {
            if (!input.checked || input.disabled) return;
            const target = view.kind === 'draft' ? model.draft : model.selected;
            target[platform] = value;
            model.message = '';
            model.error = false;
            refreshViews();
          });
          choices.append(label);
          inputs.push({ input, option, value });
        }
        const detail = node('p', undefined, 'ui-collection-route-detail');
        detail.id = 'collection-route-detail-' + view.kind + '-' + platform;
        field.append(choices, detail);
        section.append(field);
        view.rows.push({ platform, info, inputs, detail });
        count += 1;
      }
      if (count) view.groups.append(section);
    }
  }

  function chooseAll(view, value) {
    if ((view.kind === 'run' && lockReason()) || !model.capabilities) return;
    const target = view.kind === 'draft' ? model.draft : model.selected;
    for (const { platform } of view.rows) {
      if (optionFor(platform, value)?.available !== false && optionFor(platform, value)) target[platform] = value;
    }
    model.message = '';
    model.error = false;
    refreshViews();
  }

  function makeView(kind) {
    const root = node(kind === 'draft' ? 'div' : 'section', undefined, 'ui-collection-routes' + (kind === 'run' ? ' card' : ''));
    root.id = 'ui-collection-routes-' + kind;
    root.setAttribute('aria-label', kind === 'draft' ? '新研究采集方式' : '当前研究采集方式');
    const heading = node('div', undefined, 'ui-collection-route-heading');
    heading.append(node(kind === 'draft' ? 'h3' : 'h2', '采集方式'),
      node('p', '逐个平台选择 API 或本地 Skill，可混合使用。', 'subtle'));
    const tools = node('div', undefined, 'ui-collection-route-tools');
    const local = node('button', '全部使用本地');
    const api = node('button', '全部使用 API');
    for (const button of [local, api]) button.type = 'button';
    tools.append(local, api);
    const container = node('div', undefined, 'ui-collection-route-groups');
    const note = node('p', '社交 API 使用 TikHub 采评论，搜索与内容审核沿用本地流程；电商 API 使用 Zen Studio。本地方式需对应平台登录会话。', 'ui-collection-route-note');
    const footer = node('div', undefined, 'ui-collection-route-footer');
    const feedback = node('p', '', 'ui-collection-route-feedback');
    feedback.setAttribute('role', 'status');
    feedback.setAttribute('aria-live', 'polite');
    const save = kind === 'run' ? node('button', '保存采集方式', 'primary') : null;
    const reset = kind === 'run' ? node('button', '撤销修改') : null;
    if (save) {
      save.type = 'button';
      reset.type = 'button';
      save.addEventListener('click', saveRoutes);
      reset.addEventListener('click', () => {
        model.selected = { ...model.saved };
        model.message = '';
        model.error = false;
        refreshViews();
      });
      footer.append(save, reset);
    }
    footer.append(feedback);
    root.append(heading, tools, container, note, footer);
    const view = { kind, root, groups: container, rows: [], local, api, save, reset, feedback };
    local.addEventListener('click', () => chooseAll(view, 'local'));
    api.addEventListener('click', () => chooseAll(view, 'api'));
    views.push(view);
    buildRows(view);
    return view;
  }

  function refreshViews() {
    const ready = Object.keys(routing()).length > 0;
    for (const view of views) {
      const live = view.kind === 'run' ? researchState()?.run?.mode === 'live' : document.getElementById('mode')?.value === 'live';
      const reason = view.kind === 'run' ? lockReason() : live ? '' : '历史数据和模拟回测不调用在线采集。';
      const locked = !ready || !live || Boolean(reason);
      view.root.dataset.locked = String(locked);
      view.local.disabled = locked;
      view.api.disabled = locked;
      const selected = view.kind === 'draft' ? model.draft : model.selected;
      for (const row of view.rows) {
        for (const { input, option, value } of row.inputs) {
          input.checked = selected[row.platform] === value;
          input.disabled = locked || !option || option.available === false;
        }
        const option = optionFor(row.platform, selected[row.platform]);
        row.detail.textContent = option?.description || (ready ? '当前平台暂未提供此采集方式。' : '正在读取平台采集方式…');
      }
      let message = !ready ? '采集方式尚未读取，请刷新平台状态或重启已更新的本地服务。' : reason;
      if (!message) message = view.kind === 'draft' ? '选择随新研究保存。API 调用按服务商规则计费。' :
        model.message || (changed() ? '有未保存的修改。保存后用于后续采集，已有数据保留原来源。' : '已保存。后续采集、追加与重试沿用这些选择。');
      view.feedback.textContent = message;
      view.feedback.classList.toggle('is-error', view.kind === 'run' && model.error);
      if (view.save) {
        view.save.disabled = locked || !changed();
        view.reset.disabled = locked || !changed();
        view.save.textContent = model.busy ? '正在保存…' : '保存采集方式';
      }
    }
  }

  function sync(rebuild = false) {
    if (!mounted) return;
    const run = researchState()?.run;
    if (run?.id !== model.runId || rebuild) {
      const sameRun = run?.id === model.runId;
      const dirty = sameRun && changed();
      model.runId = run?.id || null;
      model.saved = { ...defaults(), ...(run?.settings?.collection_routes || {}) };
      model.selected = dirty ? { ...model.saved, ...model.selected } : { ...model.saved };
      if (!sameRun) { model.message = ''; model.error = false; }
      for (const view of views) if (view.kind === 'run') buildRows(view);
    } else {
      const incoming = { ...defaults(), ...(run?.settings?.collection_routes || {}) };
      const dirty = changed();
      const updated = !routesEqual(incoming, model.saved);
      model.saved = incoming;
      if (!dirty) model.selected = { ...model.saved };
      if (updated && dirty && !changed() && model.error) {
        model.message = '已核对，采集方式已保存。';
        model.error = false;
      }
    }
    const runView = views.find(view => view.kind === 'run'), draftView = views.find(view => view.kind === 'draft');
    const key = document.body.dataset.uiJourneyKey || window.__workbenchJourneySnapshot?.().key;
    const quickRoutes = key === 'collection' ? document.getElementById('ui-workbench-collection-routes') : null;
    const archivedRoutes = document.getElementById('ui-archived-collection-routes');
    if (draftView?.home) {
      const host = quickRoutes?.dataset.scope === 'draft' ? quickRoutes : draftView.home;
      if (draftView.root.parentElement !== host) host.append(draftView.root);
    }
    if (runView) {
      const archived = Boolean(quickRoutes && run && (run.mode !== 'live' || run.synthetic ||
        ['completed', 'completed_with_gaps', 'cancelled'].includes(run.status)));
      const host = quickRoutes?.dataset.scope === 'run' ? quickRoutes
        : key === 'deep' ? document.querySelector('[data-ui-journey-pane="deep"]')
        : archived && archivedRoutes ? archivedRoutes : document.getElementById('ui-collection-home');
      if (archivedRoutes) archivedRoutes.hidden = host !== archivedRoutes;
      if (host && runView.root.parentElement !== host) {
        if (host === quickRoutes || host === archivedRoutes) host.append(runView.root);
        else host.prepend(runView.root);
      }
      runView.root.hidden = !run;
    }
    refreshViews();
  }

  async function saveRoutes() {
    if (lockReason() || !changed()) return;
    const current = researchState();
    const runId = current.run.id;
    const projectId = current.run.project_id;
    const selected = Object.fromEntries(Object.entries(model.selected).filter(([platform]) => supportedRunPlatforms().includes(platform)));
    const stillCurrent = () => researchState()?.run?.id === runId && researchState()?.run?.project_id === projectId;
    model.busy = true;
    model.message = '';
    model.error = false;
    refreshViews();
    try {
      await action(async () => {
        try {
          await post(API + '/runs/' + encodeURIComponent(runId) + '/collection-routes', { collection_routes: selected });
          if (stillCurrent()) {
            const readback = await loadRun(runId);
            if (stillCurrent()) {
              const verified = readback?.id === runId && readback.project_id === projectId &&
                Object.entries(selected).every(([platform, value]) => readback.settings?.collection_routes?.[platform] === value);
              if (verified) {
                model.saved = { ...defaults(), ...readback.settings.collection_routes };
                model.selected = { ...model.saved };
                model.message = '采集方式已保存，将在后续采集时使用。';
              } else {
                model.message = '采集方式已提交，当前读回尚未核对。请刷新任务确认。';
                model.error = true;
              }
            }
          }
        } catch (error) {
          if (stillCurrent()) {
            model.message = error.message || '保存未完成，请刷新任务后核对。';
            model.error = true;
            // A lost response may still have saved. Read back before another submission.
            try { await loadRun(runId); } catch (_) { /* Keep the explicit uncertainty message. */ }
          }
          throw error;
        }
      });
    } finally {
      model.busy = false;
      sync();
    }
  }

  window.__workbenchCollectionRoutes = {
    setCapabilities,
    sync,
    requireSaved() {
      if (researchState()?.run?.mode === 'live' && changed()) throw Error('请先保存或撤销采集方式修改，再继续研究。');
    },
    forCreate() {
      if (!Object.keys(routing()).length) throw Error('采集方式尚未读取，请刷新页面并确认本地服务已更新。');
      return { ...model.draft };
    },
  };

  function mount() {
    if (mounted || !document.getElementById('ui-collection-home')) return;
    mounted = true;
    const draft = makeView('draft');
    const advanced = document.querySelector('#createRun')?.previousElementSibling;
    if (advanced?.tagName === 'DETAILS') advanced.append(draft.root);
    else document.getElementById('createRun')?.before(draft.root);
    draft.home = draft.root.parentElement;
    const run = makeView('run');
    document.getElementById('ui-collection-home').prepend(run.root);
    document.getElementById('mode')?.addEventListener('change', refreshViews);
    window.addEventListener('workbench:journey', () => sync());
    window.addEventListener('workbench:research-context', () => sync());
    if (window.__workbenchCollectorCapabilities) setCapabilities(window.__workbenchCollectorCapabilities);
    sync();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount, { once: true });
  else mount();
})();
