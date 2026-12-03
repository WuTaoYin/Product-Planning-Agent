(() => {
  'use strict';

  const panels = new WeakMap();
  const list = value => Array.isArray(value) ? value : [];
  const text = value => typeof value === 'string' ? value.trim() : '';
  const number = value => Number.isFinite(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: 2}) : '';
  const displayProductName = run => text(typeof run?.selected === 'string' ? run.selected : run?.selected?.name || run?.selected?.product_name)
    || text(run?.category) || '当前单品';
  const platforms = {douyin:'抖音', xiaohongshu:'小红书', bilibili:'哔哩哔哩', weibo:'微博', taobao:'淘宝', tmall:'天猫', jd:'京东', kuaishou:'快手', zhihu:'知乎', synthetic_fixture:'模拟样本'};
  const platformOf = value => Object.hasOwn(platforms, value) ? platforms[value] : text(value);
  const evidenceId = row => text(row?.evidence_id || row?.review_id || row?.id);
  const candidateName = row => text(row?.category || row?.name);
  const node = (tag, content = '', className = '') => {
    const element = document.createElement(tag);
    if (content) element.textContent = content;
    if (className) element.className = className;
    return element;
  };

  function sourceLink(value, label) {
    if (!/^https?:\/\//i.test(text(value))) return null;
    try {
      const url = new URL(value);
      if (url.username || url.password) return null;
      const link = node('a', label, 'wb-decision-link');
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      return link;
    } catch { return null; }
  }

  function go(label, destination) {
    const button = node('button', label, 'wb-decision-action');
    button.type = 'button';
    button.dataset.uiGo = destination;
    return button;
  }

  function modelFor({run, wave1, wave2, socialComparison}) {
    const track = run?.settings?.research_track;
    const developmentTarget = track === 'category' && text(run.development_target?.name)
      ? run.development_target : null;
    const ranking = list(wave1?.ranking);
    const selected = text(typeof run?.selected === 'string' ? run.selected : run?.selected?.name || run?.selected?.product_name);
    const recommendation = wave1?.recommendation;
    const recommended = text(recommendation?.category);
    const requested = run?.status === 'waiting_product_confirmation' ? document.getElementById('selection')?.value : '';
    const targetName = text(developmentTarget?.name);
    const targetCandidate = targetName ? ranking.find(row => candidateName(row) === targetName) : null;
    const candidate = targetCandidate || ranking.find(row => candidateName(row) === (selected || requested || recommended))
      || (!selected && !requested && !recommended ? ranking.find(row => row.eligible_for_selection === true) : null);
    const referenceCategory = candidateName(candidate);
    const category = targetName || selected || requested || recommended || referenceCategory;
    const selection = run?.product_optimization?.selection_review;
    const optimization = selected && selection?.product === selected ? run.product_optimization : null;
    const singleProduct = track !== 'category' && text(wave2?.selected) === category ? wave2 : null;
    const standalone = track === 'product';
    const adjacent = standalone ? singleProduct?.adjacent_competitor_reference : null;
    const reference = run?.first_wave_comment_reference;
    const rationale = text(optimization?.selection_review?.basis)
      || (category && category === recommended ? text(recommendation?.rationale) : '');
    const limit = text(optimization?.selection_review?.limit) || text(candidate?.selection_limitation);
    const next = text(list(optimization?.validation_plan)[0] || list(singleProduct?.concept?.validation_plan)[0]);
    const price = list(candidate?.price_strata).find(row => !row.price_is_conditional && Number.isFinite(row.min) && Number.isFinite(row.max));
    const observed = price || singleProduct?.price_statistics;
    const interval = (low, high) => low === high ? number(low) : `${number(low)}–${number(high)}`;
    const priceLabel = observed && Number.isFinite(observed.min) && Number.isFinite(observed.max)
      ? `${price ? platformOf(price.platform) : '本品竞品'} ${interval(observed.min, observed.max)} ${price?.currency && price.currency !== 'CNY' ? price.currency : '元'}`
      : Number.isFinite(candidate?.raw_metrics?.price_median) ? `商品样本中位价 ${number(candidate.raw_metrics.price_median)} 元` : '';
    const products = list(singleProduct?.competitors).filter(row => row.category === category).slice(0, 4).map(row => ({
      name: text(row.name || row.title), platform: platformOf(row.platform), price: number(row.price),
      sales: text(row.sales_raw) || number(row.sales_raw) || (row.sales_is_lower_bound ? '' : number(row.sales)),
      source: text(row.source_url || row.url),
    }));
    if (adjacent && !products.length) products.push({
      name: text(adjacent.name || adjacent.title) || '相邻竞品参考', platform: platformOf(adjacent.platform), price: number(adjacent.price),
      sales: text(adjacent.sales_display), source: text(adjacent.source_url),
    });
    const realSales = list(candidate?.sales_strata).find(row => Number.isFinite(row.median));
    const salesNote = realSales ? `${platformOf(realSales.platform)}同口径样本中位数 ${number(realSales.median)}（${number(realSales.product_count)} 件商品）` : '';
    const balancedSocial = list(socialComparison?.categories).find(row => text(row?.label) === category);
    const balancedCommentCount = Number.isSafeInteger(balancedSocial?.count) ? balancedSocial.count : null;
    const productSample = Number.isFinite(candidate?.raw_metrics?.product_count) ? candidate.raw_metrics.product_count
      : Number.isFinite(singleProduct?.product_evidence_audit?.retained_import_record_count) ? singleProduct.product_evidence_audit.retained_import_record_count
      : list(singleProduct?.competitors).length || null;
    const productSampleDisplay = productSample === null ? '' : number(productSample) + ' 件';
    return {category, displayCategory: category, referenceCategory, selected, recommended, rationale, limit, next, priceLabel, salesNote, products, developmentTarget,
      optimization: standalone && optimization?.name ? {
        name: text(optimization.name), features: list(optimization.features), validation: list(optimization.validation_plan),
      } : null,
      synthetic: run?.mode === 'backtest' || run?.synthetic === true || wave1?.synthetic === true,
      canSelect: run?.status === 'waiting_product_confirmation',
      commentCount: balancedCommentCount ?? (Number.isFinite(candidate?.raw_metrics?.comment_count) ? candidate.raw_metrics.comment_count : null),
      productCountLabel: productSampleDisplay,
      referenceCount: selected === category && (!referenceCategory || referenceCategory === category)
        && /^\d+$/.test(String(reference?.mention_count)) ? Number(reference.mention_count) : null};
  }

  function pathsFor(run, model) {
    const root = `/api/v1/research/runs/${encodeURIComponent(run.id)}`;
    if (run.settings?.research_track === 'product') {
      const reviewed = run.product_comment_review;
      return [{key:'selected', label:displayProductName(run), routes:[
        ...(/^[a-f0-9]{32}$/i.test(reviewed?.file_id || '') && reviewed?.sample_run_id ? [
          {url:root + '/artifacts/' + reviewed.file_id, runId:run.id, wave:2, sampleId:reviewed.sample_run_id,
            scope:'imported_comment_plush_analysis', title:displayProductName(run)+'评论原文复核'},
        ] : []),
        {url:root + '/voc?wave=2', runId:run.id, wave:2, title:'单品评论分析'},
      ]}];
    }
    const categoryResearch = run.settings?.research_track === 'category';
    const reference = run.first_wave_comment_reference;
    const first = {key:'first', label:categoryResearch?'正式分析':'第一波分析', routes:[
      ...(/^[a-f0-9]{32}$/i.test(run.category_comment_review?.file_id || '') ? [
        {url:root + '/artifacts/' + run.category_comment_review.file_id, runId:run.id, wave:1, title:'大类评论原文复核'},
      ] : []),
      {url:`${root}/voc?wave=1`, runId:run.id, wave:1, title:categoryResearch?'品类评论分析':'第一波评论分析'},
    ]};
    const views = [first];
    const referenceId = reference?.run_id || (run.sample_import?.role === 'default_comment_sample' ? run.id : '');
    if (referenceId) {
      views.push({key:'reference', label:'完整原始样本', routes:[{
        url:`/api/v1/research/runs/${encodeURIComponent(referenceId)}/voc?wave=1&view=reference`,
        runId:referenceId, wave:1, scope:'registered_wave_original_reference', title:categoryResearch?'原始评论':'第一波原始评论',
      }]});
    }
    if (!categoryResearch && model.selected && model.selected === model.category) {
      const routes = [];
      if (reference?.run_id && /^[a-f0-9]{32}$/i.test(reference.wave2_file_id || '')) {
        routes.push({url:`${root}/files/${reference.wave2_file_id}`, runId:run.id, wave:2,
          sampleId:reference.run_id, scope:'imported_comment_plush_analysis', title:'第二波单品原文复核'});
      }
      routes.push({url:`${root}/voc?wave=2`, runId:run.id, wave:2, title:'第二波单品分析'});
      views.push({key:'selected', label:displayProductName(run), routes});
    }
    return views;
  }

  const explicitPainThemes = [
    ['这个价不值', /太贵|好贵|偏贵|略贵|贼贵|有点贵|价格太高|售价太高|贵得|买不起|不值这个价/,
      '有评论直言卖得太贵、标价虚高，觉得不值这个价。'],
    ['想买却买不到', /买不到|没买到|没得卖|没货|断货|缺货|尚未补货|卖光了|不能线上买|只在线下卖|找不到(?:链接|店铺)/,
      '有人想买却遇到缺货、断货、只在线下卖或找不到购买链接。'],
    ['做工一看就不行', /瑕疵|做工差|质量差|线头|缝歪|嘴歪|掉漆|掉色|开胶|开线|脱线|断裂|破损|掉了一个/,
      '评论提到线头、缝歪、掉漆、开线、脱线、破损，到手观感差。'],
    ['看半天认不出是什么', /还原度不高|不像原型|不够还原|被误认|无法辨认/,
      '关键特征不够清楚，有人误认原型，甚至难以辨识产品。'],
    ['看着像套模板', /同质化|千篇一律|怎么都是|没有特色|没新意/,
      '常见品类和造型重复，缺少新意和辨识度。'],
    ['又大又占地方', /占地方|占空间|装不下|贴不下|放不下|没地方摆|没地方放/,
      '多买几件就没地方摆，体积影响日常收纳。'],
    ['容易脏，不好打理', /积灰|落灰|吸吸灰尘|滋生[尘塵][螨蟎]|难清洗|不好洗/,
      '表面和缝隙容易积灰，清洗麻烦。'],
    ['味道散不掉', /异味|刺鼻|味道太大|气味太重/,
      '拿到或使用后有刺鼻气味，晾很久仍散不掉。'],
    ['吸不住，装不上', /吸不上|吸不住|吸不牢|不吸附|根本不能吸|磁力太弱/,
      '吸不上、吸不牢，部分表面根本装不上。'],
    ['挂几天就松、容易掉', /防丢.{0,14}已经丢了|挂件.{0,10}(?:掉了|丢了)|挂扣.{0,8}(?:松了|断了|不牢)/,
      '挂扣松动、断裂，挂件已经掉了或丢过。'],
    ['拿到手就别扭', /不实用|不太实用|不好用|很难用|实用性.{0,4}(?:不高|很低|有限)|实用但不多/,
      '只能摆着看，日常几乎用不上。'],
  ];
  const negatedPain = /(?:从不|并不|不|没有|没|无)(?:觉得|发现|出现|会|算|特别|怎么|很){0,3}$/;
  function topicsFor(voc, source, category) {
    const reference = source.projection_scope === 'registered_wave_original_reference';
    const legacy = voc.pain_semantic_review?.status === 'legacy_unreviewed';
    if (legacy && !reference) return [];
    const topics = new Map();
    for (const topic of list(voc.core_pain_points)) {
      const rawLabel = text(topic.label || topic.pain || topic.category || topic.title);
      if (!rawLabel || reference && !rawLabel.endsWith(' · 负面表达')) continue;
      if (!reference && (['pending_review','needs_review'].includes(topic.review_status)
        || topic.usable_as_research_finding === false)) continue;
      for (const review of list(topic.reviews)) {
        const identity = evidenceId(review);
        const quote = text(review.original_text || review.text || review.quote);
        if (!identity || !quote || category && text(review.category || review.product_category) !== category) continue;
        const excerpt = text(review.evidence_quote || list(review.matched_text)[0] || review.matched_text);
        const record = {quote, id:identity, source:text(review.source_url || review.url),
          platform:platformOf(review.platform_label || review.platform || review.source),
          title:text(review.parent_title), excerpt};
        let themes;
        if (reference) {
          const matchedClauses = list(review.matches)
            .filter(match => match.statement_type === 'negative_expression')
            .map(match => text(match.context_quote)).filter(Boolean);
          const evidence = matchedClauses.length ? matchedClauses : [excerpt || quote];
          themes = explicitPainThemes.filter(([, pattern]) => evidence.some(clause =>
            clause.split(/[，。！？；、,.!?]/).some(part => {
              const match = pattern.exec(part);
              return match && !negatedPain.test(part.slice(0, match.index));
            }))).map(([label, , explanation]) => [label, explanation]);
        } else {
          themes = [[rawLabel, text(topic.explanation)]];
        }
        const kind = source.pain_topic_review ? '样本原文复核' : reference ? '原文痛点表达' : '已分析痛点';
        for (const [label, explanation] of themes) {
          const entry = topics.get(label) || {id:label, label, kind, explanation,
            recommendation:text(topic.recommendation), reviews:new Map()};
          entry.reviews.set(identity, record);
          topics.set(label, entry);
        }
      }
    }
    return [...topics.values()].filter(topic => topic.reviews.size >= 2).sort((a, b) => b.reviews.size - a.reviews.size
      || a.label.localeCompare(b.label, 'zh-CN')).slice(0, 17);

  }

  async function readEvidence(routes, category, controller, backtest) {
    let failed = false;
    for (const route of routes) {
      if (controller.signal.aborted) break;
      const timeout = AbortSignal.timeout(15000);
      try {
        const response = await fetch(route.url, {headers:{Accept:'application/json'}, signal:AbortSignal.any([controller.signal, timeout])});
        if (!response.ok) throw new Error(String(response.status));
        const {voc, data_source: source} = await response.json();
        if (source?.run_id !== route.runId || source?.wave !== route.wave
          || route.scope && source.projection_scope !== route.scope
          || route.sampleId && source.sample_run_id !== route.sampleId) throw new Error('证据来源与当前任务不一致');
        if (!voc || route.wave === 2 && source.selected !== category) continue;
        const topics = topicsFor(voc, source, route.wave === 2 ? category : '');
        const sourceCount = route.scope === 'registered_wave_original_reference'
          ? source.input_comment_count : voc.review_count;
        if (topics.length) return {topics, title:route.title, synthetic:source.synthetic === true,
          sourceCount, scope:route.scope};
      } catch { failed = true; }
    }
    if (backtest && !controller.signal.aborted) {
      const topics = topicsFor({core_pain_points: list(backtest.pain_ranking).map(topic => ({...topic,
        reviews:list(topic.representative_comments).map(review => ({...review, category, platform:'synthetic_fixture'}))
      }))}, {}, category);
      if (topics.length) return {topics, title:'第二波回测报告原文示例', synthetic:true};
    }
    return {topics: [], failed};
  }

  function renderTerms(panel, result) {
    const {cloud:host, proofs} = panel;
    host.removeAttribute('aria-busy');
    host.replaceChildren();
    proofs.replaceChildren();
    proofs.hidden = !result.topics.length;
    if (!result.topics.length) {
      host.append(node('p', result.failed ? '痛点暂时读取失败。' : '此范围暂无可追溯到原文的痛点。', 'wb-decision-cloud-empty'));
      if (result.failed) {
        const retry = node('button', '重新读取', 'wb-decision-action');
        retry.type = 'button';
        retry.onclick = () => { panel.loaded = false; startTerms(panel); };
        host.append(retry);
      }
      return;
    }
    const table = node('table', '', 'wb-decision-pain-table');
    table.setAttribute('aria-label','消费者痛点明细');
    const header = node('tr');
    for (const label of ['痛点', '评论数', '简要说明']) {
      const cell = node('th', label);
      cell.scope = 'col';
      header.append(cell);
    }
    table.createTHead().append(header);
    const rows = table.createTBody();
    const buttons = new Map();
    const proofBody = node('div', '', 'wb-decision-proof-body');
    proofBody.id = 'wb-decision-pain-originals';
    proofBody.setAttribute('aria-live','polite');
    proofs.append(node('h3', '评论原文与来源'), proofBody);
    let active = '';
    const showTopic = (topic) => {
      if (active === topic.id) return;
      if (active) buttons.get(active)?.setAttribute('aria-pressed', 'false');
      active = topic.id;
      buttons.get(active).setAttribute('aria-pressed', 'true');
      const topicCount = topic.reviews.size;
      proofBody.replaceChildren(node('h4', topic.label), node('p', `${topic.kind} · ${number(topicCount)} 条评论`, 'wb-decision-muted'));
      if (topic.recommendation) proofBody.append(node('p', topic.recommendation, 'wb-decision-proof-recommendation'));
      const records = [...topic.reviews.values()];
      const items = node('ol', '', 'wb-decision-proof-list');
      const more = node('button', '查看更多原文', 'wb-decision-action');
      more.type = 'button';
      const add = () => {
        for (const record of records.slice(items.children.length, items.children.length + 3)) {
          const item = node('li');
          const quote = node('blockquote');
          const start = record.excerpt ? record.quote.indexOf(record.excerpt) : -1;
          if (start < 0) quote.textContent = record.quote;
          else quote.append(record.quote.slice(0, start), node('mark', record.excerpt), record.quote.slice(start + record.excerpt.length));
          const footer = node('div', '', 'wb-decision-proof-source');
          footer.append(node('span', [record.platform, record.title].filter(Boolean).join(' · ') || record.id));
          const link = sourceLink(record.source, '打开来源');
          if (link) footer.append(link);
          item.append(quote, footer);
          items.append(item);
        }
        more.hidden = items.children.length >= records.length;
      };
      more.onclick = add;
      proofBody.append(items, more);
      add();
    };
    for (const topic of result.topics) {
      const row = node('tr');
      const name = node('th');
      name.scope = 'row';
      const button = node('button', topic.label, 'wb-decision-topic');
      button.type = 'button';
      button.setAttribute('aria-label', '查看' + topic.label + '的评论原文');
      button.setAttribute('aria-pressed','false');
      button.setAttribute('aria-controls',proofBody.id);
      buttons.set(topic.id, button);
      button.onclick = () => {
        showTopic(topic);
        const {top, bottom} = proofs.getBoundingClientRect();
        if (top >= window.innerHeight || bottom <= 0) {
          proofs.scrollIntoView({block:'nearest', behavior:scrollBehavior()});
        }
      };
      name.append(button);
      row.append(name, node('td', number(topic.reviews.size), 'wb-decision-pain-count'),
        node('td', topic.explanation || '—', 'wb-decision-pain-description'));
      rows.append(row);
    }
    const matchingCommentsRaw = new Set(result.topics.flatMap(topic => [...topic.reviews.keys()])).size;
    const matchingComments = matchingCommentsRaw;
    const sourceLabel = result.scope === 'registered_wave_original_reference' ? '条原始评论'
      : result.scope === 'imported_comment_plush_analysis' ? '条单品复核评论' : '条分析样本';
    const sourceMeta = [result.title,
      Number.isFinite(result.sourceCount) ? number(result.sourceCount) + ' ' + sourceLabel : '',
      number(matchingComments) + ' 条去重评论支持表中痛点',
      result.synthetic ? '模拟样本' : '',
    ].filter(Boolean).join(' · ');
    host.append(node('p', sourceMeta, 'wb-decision-cloud-meta'), table);
    showTopic(result.topics[0]);
  }

  function startTerms(panel) {
    if (panel.loaded || !panel.cloud || !panel.disclosure?.open || !panel.run?.id || !panel.model.category) return;
    const view = panel.views.find(option => option.key === panel.view);
    if (!view) return;
    const cached = panel.results.get(view.key);
    if (cached) {
      panel.loaded = true;
      renderTerms(panel, cached);
      return;
    }
    panel.loaded = true;
    const controller = new AbortController();
    panel.request = controller;
    panel.cloud.setAttribute('aria-busy','true');
    panel.cloud.replaceChildren(node('p', '正在归纳评论痛点…', 'wb-decision-cloud-empty'));
    panel.proofs.hidden = true;
    const {wave2} = panel.context;
    const backtest = panel.model.synthetic && wave2?.synthetic === true
      && wave2.run_id === panel.run.id && wave2.selected === panel.model.category ? wave2 : null;
    const result = readEvidence(view.routes, panel.model.category, controller, view.key === 'selected' ? backtest : null, panel.run);
    void result.then(value => {
      if (panel.request === controller && !controller.signal.aborted && panel.cloud?.isConnected) {
        if (!value.failed) panel.results.set(view.key, value);
        renderTerms(panel, value);
      }
    });
  }

  function scrollBehavior() {
    return matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth';
  }

  function renderOverview(panel, model, signature) {
    const {host} = panel;
    host.replaceChildren();
    panel.signature = signature;
    const lead = node('div', '', 'wb-decision-lead');
    const target = model.developmentTarget;
    const track = panel.run?.settings?.research_track;
    const pendingTitle = track === 'category' ? '等待品类分析' : track === 'product' ? '等待单品分析' : '等待第一波分析';
    const state = target ? '已选定的开发方向' : model.selected ? '已确认的研究方向' : model.category && model.category === model.recommended ? '优先验证方向' : model.category ? '候选预览' : '选品决策';
    const leadCopy = node('div', '', 'wb-decision-lead-copy');
    leadCopy.append(node('p', model.synthetic ? `${state} · 模拟回测` : state, 'wb-decision-kicker'));
    leadCopy.append(node('h2', target?.name || model.displayCategory || model.category || pendingTitle));
    if (target) {
      const rationale = text(target.rationale);
      const firstProduct = text(target.first_product);
      if (rationale || firstProduct) leadCopy.append(node('p', rationale || `首款产品：${firstProduct}`, 'wb-decision-rationale'));
      if (!target.handoff_label && text(target.evidence_note)) leadCopy.append(node('p', target.evidence_note, 'wb-decision-muted'));
    } else {
      if (model.rationale || !model.category) leadCopy.append(node('p', model.rationale || '完成采集和分析后可查看候选及选品依据。', 'wb-decision-rationale'));
      if (model.limit) leadCopy.append(node('p', model.limit, 'wb-decision-muted'));
    }
    if (model.category || target) lead.classList.add('wb-decision-lead-ready');
    lead.append(leadCopy);
    const actions = node('div', '', 'wb-decision-actions');
    if (model.canSelect) {
      const choose = node('button', '查看候选并确认', 'wb-decision-action');
      choose.type = 'button';
      choose.onclick = () => document.getElementById('confirmSection')?.scrollIntoView({block:'start', behavior:scrollBehavior()});
      actions.append(choose);
    }
    if (model.selected && track !== 'category' && track !== 'product') {
      actions.append(go('查看单品深研','deep'));
    }
    if (model.selected || target) actions.append(go('询问选品结果','discussion'));
    if (actions.firstElementChild) {
      actions.firstElementChild.classList.add('wb-decision-action-primary');
      lead.append(actions);
    }
    host.append(lead);
    if (!model.category) return;

    const evidence = node('div', '', 'wb-decision-evidence');
    const disclosure = node('details', '', 'wb-decision-panel wb-decision-disclosure');
    disclosure.open = track === 'product';
    const disclosureTitle = track === 'category' ? '大类评论痛点' : '消费者痛点明细';
    disclosure.append(node('summary', disclosureTitle));
    disclosure.addEventListener('toggle', () => {
      if (panel.visible && disclosure.open) startTerms(panel);
    });
    panel.disclosure = disclosure;
    const feedback = node('section', '', 'wb-decision-cloud');
    feedback.setAttribute('aria-label', disclosureTitle);
    const cloudHeading = node('div', '', 'wb-decision-cloud-heading');
    panel.views = pathsFor(panel.run, model);
    panel.results = new Map();
    panel.view = panel.run.category_comment_review?.file_id ? panel.views[0].key :
      panel.views.find(view => view.key === 'reference')?.key || panel.views[0].key;
    const viewControls = node('div', '', 'wb-decision-cloud-views');
    viewControls.setAttribute('role','group');
    viewControls.setAttribute('aria-label','痛点数据范围');
    panel.viewButtons = new Map();
    for (const view of panel.views) {
      const button = node('button', view.label, 'wb-decision-cloud-view');
      button.type = 'button';
      button.setAttribute('aria-pressed',String(view.key === panel.view));
      button.onclick = () => {
        if (panel.view === view.key) return;
        panel.request?.abort();
        panel.view = view.key;
        panel.loaded = false;
        for (const [key, control] of panel.viewButtons) {
          control.setAttribute('aria-pressed',String(key === view.key));
        }
        panel.cloud.replaceChildren();
        panel.proofs.replaceChildren();
        panel.proofs.hidden = true;
        startTerms(panel);
      };
      viewControls.append(button);
      panel.viewButtons.set(view.key,button);
    }
    if (panel.views.length > 1) {
      cloudHeading.append(viewControls);
      feedback.append(cloudHeading);
    }
    panel.cloud = node('div');
    panel.cloud.setAttribute('aria-live','polite');
    feedback.append(panel.cloud);
    panel.proofs = node('section', '', 'wb-decision-proofs');
    panel.proofs.hidden = true;
    panel.proofs.setAttribute('aria-label','痛点证据原文');
    const commerce = node('section', '', 'wb-decision-panel wb-decision-commerce');
    const commerceTitle = !target ? '竞品样本依据'
      : model.referenceCategory === model.category ? `${model.displayCategory || model.category}相关样本`
      : model.referenceCategory ? `大类候选参考 · ${model.referenceCategory}` : '大类参考样本';
    commerce.append(node('h3', commerceTitle));
    const metrics = node('dl', '', 'wb-decision-metrics');
    const comments = model.referenceCount ?? model.commentCount;
    const metricEntries = [
      [model.referenceCount !== null ? '品类原文提及' : '关联评论', comments !== null ? `${number(comments)} 条` : ''],
      ['商品样本', model.productCountLabel],
      ['参考价格', model.priceLabel],
      ['平台销量', model.salesNote || (model.products.length ? '' : '待补齐可核对样本')],
    ];
    for (const [label, value] of metricEntries) {
      if (value) {
        const item = node('div');
        item.append(node('dt', label), node('dd', value));
        metrics.append(item);
      }
    }
    if (metrics.children.length) commerce.append(metrics);
    if (model.products.length) {
      const rows = node('ul', '', 'wb-decision-products');
      for (const product of model.products) {
        const item = node('li');
        const link = sourceLink(product.source, product.name || '商品来源');
        item.append(link || node('span', product.name || '商品记录'));
        item.append(node('small', [product.platform, product.price && `${product.price} 元`, product.sales || '销量未披露'].filter(Boolean).join(' · ')));
        rows.append(item);
      }
      commerce.append(rows);
    }
    if (model.next && !model.optimization) {
      const next = node('div', '', 'wb-decision-next');
      next.append(node('h4','下一步验证'), node('p', model.next, 'wb-decision-muted'));
      commerce.append(next);
    }
    const commentEvidence = node('div', '', 'wb-decision-comments');
    commentEvidence.append(feedback, panel.proofs);
    disclosure.append(commentEvidence);
    evidence.append(disclosure);
    if (!target || model.referenceCategory || comments !== null) evidence.append(commerce);
    if (model.optimization) {
      const plan = node('section', '', 'wb-decision-panel wb-decision-plan');
      plan.append(node('h3', `${model.optimization.name}打样方案`));
      const improvements = node('ul');
      for (const feature of model.optimization.features) improvements.append(node('li', text(feature)));
      const validation = node('ol');
      for (const check of model.optimization.validation) validation.append(node('li', text(check)));
      plan.append(improvements, node('h4', '待验证项目'), validation);
      evidence.append(plan);
    }
    host.append(evidence);
  }

  function render(host, context) {
    if (!host) return;
    let panel = panels.get(host);
    if (!panel) {
      panel = {host, visible: false};
      panels.set(host, panel);
      host.classList.add('wb-decision');
      const observer = new IntersectionObserver(entries => {
        panel.visible = entries.some(entry => entry.isIntersecting);
        if (panel.visible) startTerms(panel);
      });
      observer.observe(host);
      document.getElementById('selection')?.addEventListener('change', () => render(host, panel.context));
      document.addEventListener('click', event => {
        if (event.target instanceof Element && event.target.closest('[data-ui-candidate]')) queueMicrotask(() => render(host, panel.context));
      });
    }
    panel.context = context;
    panel.run = context.run;
    const model = modelFor({...context, socialComparison: panel.socialComparison});
    const snapshot = list(panel.run?.artifacts).filter(item => ['wave1','wave2'].includes(item.stage) && item.media_type === 'application/json').map(item => item.snapshot_id || item.id);
    const signature = JSON.stringify([panel.run?.id, model, snapshot, panel.run?.first_wave_comment_reference, panel.run?.product_comment_review, panel.run?.category_comment_review,
      model.synthetic ? context.wave2?.run_id : null]);
    panel.model = model;
    if (signature === panel.signature) return;
    panel.request?.abort();
    panel.loaded = false;
    panel.cloud = null;
    panel.disclosure = null;
    renderOverview(panel, model, signature);
    if (panel.visible) startTerms(panel);
    const comparisonFile = context.run?.social_category_comparison?.file_id;
    if (comparisonFile && panel.socialComparisonFile !== comparisonFile) {
      panel.socialComparisonFile = comparisonFile;
      const controller = new AbortController();
      panel.socialComparisonRequest?.abort();
      panel.socialComparisonRequest = controller;
      fetch(`/api/v1/research/runs/${encodeURIComponent(context.run.id)}/artifacts/${encodeURIComponent(comparisonFile)}`, {signal: controller.signal})
        .then(response => response.ok ? response.json() : Promise.reject(new Error('均衡评论样本读取失败')))
        .then(payload => {
          const source = payload?.data_source;
          const comparison = payload?.comparison;
          if (source?.run_id !== context.run.id || source.wave !== 1 || source.synthetic !== false
            || source.projection_scope !== 'balanced_museum_social_sample' || !Array.isArray(comparison?.categories)) return;
          panel.socialComparison = comparison;
          panel.signature = '';
          render(host, context);
        })
        .catch(() => {});
    } else if (!comparisonFile && panel.socialComparisonFile) {
      panel.socialComparisonFile = '';
      panel.socialComparison = null;
    }
  }

  window.workbenchDecision = {render};
})();
