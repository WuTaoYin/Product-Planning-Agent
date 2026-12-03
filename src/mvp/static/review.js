'use strict';

const api = '/api/v1/research/runs';
const element = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
const requestedRun = params.get('run') || params.get('run_id') || '';
const pageSize = 24;
const counts = new Intl.NumberFormat('zh-CN');
const state = {request: null, topic: null, quotes: [], limit: pageSize};
const units = {parent_content: '条父内容', comment: '条评论'};

function create(tag, text, className) {
  const item = document.createElement(tag);
  if (text) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function status(message, tone = '') {
  element('status').textContent = message;
  element('status').dataset.tone = tone;
}

async function read(path, signal) {
  const response = await fetch(path, {credentials: 'same-origin', signal});
  if (!response.ok) throw Error(`读取失败（HTTP ${response.status}）`);
  return response.json();
}

function sourceLink(value) {
  if (typeof value !== 'string' || !/^https?:\/\//i.test(value)) return null;
  try {
    const url = new URL(value);
    if (url.username || url.password) return null;
    const link = create('a', '查看来源 ↗');
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
  } catch { return null; }
}

function renderQuotes() {
  const query = element('query').value.trim().toLocaleLowerCase();
  const source = state.topic ? state.topic.reviews : state.quotes;
  const matching = query ? source.filter(row => [row.text, row.quote, row.platform_label,
    row.source, row.evidence_id].some(value => String(value || '').toLocaleLowerCase().includes(query))) : source;
  const list = element('quotes');
  const results = matching.slice(0, state.limit).map(row => {
    const item = create('li');
    const label = [row.platform_label || row.source_label || row.platform, row.parent_title].filter(Boolean).join(' · ');
    item.append(create('strong', label || '评论'), create('blockquote', row.quote || row.text || '原文不可用'));
    const source = create('small', row.evidence_id ? `证据编号 ${row.evidence_id}` : '');
    const link = sourceLink(row.source_url);
    if (link) source.append(' · ', link);
    item.append(source);
    return item;
  });
  list.replaceChildren(...results);
  element('count').textContent = matching.length
    ? `${counts.format(results.length)} / ${counts.format(matching.length)} 条${state.topic ? ` · ${state.topic.pain}` : ''}`
    : '当前筛选没有评论。';
  element('more').hidden = matching.length <= state.limit;
}

function renderTopics(voc) {
  const topics = (voc.core_pain_points || [])
    .filter(topic => topic.pain && Number.isFinite(topic.count) && topic.count > 0)
    .sort((left, right) => right.count - left.count).slice(0, 24);
  const target = element('topics');
  if (!topics.length) {
    target.replaceChildren(create('p', '当前评论尚无已归类的主题。', 'help'));
    return;
  }
  target.replaceChildren(...topics.map(topic => {
    const button = create('button', '', 'topic');
    button.type = 'button';
    button.setAttribute('aria-pressed', 'false');
    const weight = Math.sqrt(topic.count / topics[0].count);
    button.style.setProperty('--diameter', `${Math.round(74 + weight * 70)}px`);
    button.style.setProperty('--label-size', `${(0.8 + weight * 0.28).toFixed(2)}rem`);
    button.append(create('span', topic.pain), create('small', counts.format(topic.count) +
      (units[topic.statistical_unit || voc.statistical_unit] || '条')));
    button.onclick = () => {
      const selected = button.getAttribute('aria-pressed') !== 'true';
      for (const control of target.querySelectorAll('button')) control.setAttribute('aria-pressed', 'false');
      button.setAttribute('aria-pressed', String(selected));
      state.topic = selected ? {...topic, reviews: topic.reviews || []} : null;
      state.limit = pageSize;
      renderQuotes();
    };
    return button;
  }));
}

async function loadReview() {
  const run = element('run').value;
  if (!run) return;
  const wave = element('wave').value;
  const view = element('view').value;
  state.request?.abort();
  const controller = new AbortController();
  state.request = controller;
  element('result').hidden = true;
  const next = new URLSearchParams({run, wave, view});
  history.replaceState(null, '', location.pathname + '?' + next);
  status('正在读取评论…');
  try {
    const {voc, data_source: source} = await read(`${api}/${encodeURIComponent(run)}/voc?wave=${wave}&view=${view}`, controller.signal);
    if (state.request !== controller) return;
    if (source?.run_id !== run || String(source.wave) !== wave) throw Error('返回证据与选择的研究任务不一致。');
    element('research-link').href = `/research?run=${encodeURIComponent(run)}`;
    if (!voc) {
      status(source.availability === 'requires_reconciliation' ? '当前波次需要核对后才能展示评论。'
        : '当前视图还没有可读评论。完成研究分析或先导入参考评论后重试。');
      return;
    }
    state.topic = null;
    state.quotes = Array.isArray(voc.typical_quotes) ? voc.typical_quotes : [];
    state.limit = pageSize;
    element('query').value = '';
    const selected = typeof source.selected === 'string' ? source.selected : source.selected?.name;
    element('subject').textContent = selected || source.category || '当前研究';
    const reviewCount = Number.isFinite(voc.review_count) ? voc.review_count : state.quotes.length;
    element('provenance').textContent = [view === 'reference' ? '导入的参考评论' : '已分析评论',
      `${counts.format(reviewCount)} 条可读评论`, source.synthetic || voc.synthetic ? '模拟数据' : ''].filter(Boolean).join(' · ');
    element('method').textContent = voc.denominator_note || '';
    renderTopics(voc);
    renderQuotes();
    element('result').hidden = false;
    status('');
  } catch (error) {
    if (error.name !== 'AbortError' && state.request === controller) status(error.message, 'error');
  }
}

async function initialize() {
  const runSelector = element('run');
  const project = params.get('project_id');
  const query = project && /^\d+$/.test(project) ? `?project_id=${project}` : '';
  status('正在读取研究任务…');
  try {
    const result = await read(api + query);
    const runs = Array.isArray(result.runs) ? result.runs : [];
    const empty = new Option('请选择研究任务', '');
    runSelector.replaceChildren(empty, ...runs.map(run => new Option(
      [run.category || '研究', (run.created_at || '').slice(0, 10), run.id.slice(0, 8)].filter(Boolean).join(' · '), run.id)));
    const selected = runs.find(run => run.id === requestedRun) || (!requestedRun && runs[0]);
    element('view').value = params.get('view') === 'reference' ? 'reference' : 'analysis';
    if (selected) {
      runSelector.value = selected.id;
      element('wave').value = params.has('wave') ? (params.get('wave') === '2' ? '2' : '1') : selected.selected ? '2' : '1';
      await loadReview();
    } else {
      status(requestedRun ? '目标研究任务不可用，请选择现有任务。' : '项目还没有研究任务。');
    }
  } catch (error) { status(error.message, 'error'); }
}

element('controls').onsubmit = event => { event.preventDefault(); void loadReview(); };
element('query').oninput = () => { state.limit = pageSize; renderQuotes(); };
element('more').onclick = () => { state.limit += pageSize; renderQuotes(); };
void initialize();
