(() => {
  'use strict';

  const api = '/api/v1/research/runs';
  async function collectionView(id, query, signal) {
    const response = await fetch(api + '/' + encodeURIComponent(id) + '/collection?' + query, {signal});
    const view = await response.json();
    if (!response.ok) throw Error(typeof view?.detail === 'string' ? view.detail : '采集数据读取失败');
    if (view.run_id !== id) throw Error('采集批次已切换，请重新读取。');
    return view;
  }
  async function readCommerceComparison(run, signal) {
    const id = run.commerce_category_comparison?.file_id;
    if (!id) return null;
    const response = await fetch(api + '/' + encodeURIComponent(run.id) + '/artifacts/' + encodeURIComponent(id), {signal});
    if (!response.ok) throw Error('均衡样本读取失败');
    const {data_source:source, comparison} = await response.json();
    if (source?.run_id !== run.id || source.wave !== 1 || source.synthetic !== false ||
        source.projection_scope !== 'balanced_museum_commerce_sample' || !Array.isArray(comparison?.categories)) {
      throw Error('均衡样本与当前研究不一致');
    }
    return comparison;
  }
  const channels = {
    social: {title:'社媒评论', placeholder:'例如 桌面收纳使用体验', platforms:{douyin:'抖音', xiaohongshu:'小红书', bilibili:'B站', weibo:'微博'}, sheet:'评论明细', kind:'comments', dataset:'social', unit:'条评论'},
    commerce: {title:'电商商品', placeholder:'例如 桌面收纳盒', platforms:{taobao:'淘宝', tmall:'天猫', jd:'京东'}, sheet:'商品明细', kind:'products', dataset:'ecommerce', unit:'条商品'}
  };
  const node = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  const button = (text, className) => {
    const element = node('button', text, className);
    element.type = 'button';
    return element;
  };
  const exportLink = () => {
    const link = node('a', '下载 Excel', 'wb-export');
    link.hidden = true;
    return link;
  };
  const setExport = (link, href) => {
    link.hidden = !href;
    if (href) link.href = href;
    else link.removeAttribute('href');
  };
  const format = new Intl.NumberFormat('zh-CN');
  const validCount = value => Number.isSafeInteger(value) && value >= 0;
  const collectionWave = run => run?.settings?.research_track === 'product' ? 2 : 1;
  const availableValue = value => value !== null && value !== undefined && value !== '' && value !== 'unknown';
  const busyRun = run => run?.status === 'running' || ['pending','queued','running','unknown'].includes(run?.agent_dispatch?.status) || run?.agent_dispatch?.requires_reconciliation;
  const channelOfRun = run => {
    const declared=run?.settings?.collection_channel||run?.collection_channel;
    if(['social','commerce'].includes(declared))return declared;
    const platforms=run?.settings?.platforms||run?.collection_platforms||[];
    const matches=Object.entries(channels).filter(([,config])=>platforms.length&&platforms.every(platform=>Object.hasOwn(config.platforms,platform)));
    return matches.length===1?matches[0][0]:null;
  };
  const channelRun = (run,channel) => channelOfRun(run)&&channelOfRun(run)!==channel?null:run;
  const editableRun = run => run?.mode === 'live' && !run.synthetic && !run.selected && !['completed','completed_with_gaps','cancelled'].includes(run.status);
  const canAppend = run => Boolean(editableRun(run) && !run.settings?.research_track && run.settings?.sampling_policy && run.results?.collection_wave1);
  const draftRun = run => Boolean(editableRun(run) && run.settings?.initial_workbench_collection && ['created','waiting_category_confirmation'].includes(run.status));
  const sourceLink = value => {
    if (!value) return null;
    try {
      const url = new URL(value);
      if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return null;
      const anchor = node('a', '查看来源');
      anchor.href = url.href;
      anchor.target = '_blank';
      anchor.rel = 'noopener noreferrer';
      return anchor;
    } catch { return null; }
  };

  function channelCard(key, configuration) {
    const card = node('article', undefined, 'wb-collection-card');
    card.dataset.channel = key;
    const heading = node('div', undefined, 'wb-collection-heading');
    const metric = node('div', '尚无已保存数据', 'wb-collection-metric');
    heading.append(node('h3', configuration.title));
    const entry = node('div', undefined, 'wb-collection-entry');
    const form = node('form');
    const searchRow = node('div', undefined, 'wb-collection-search');
    const keyword = node('input');
    keyword.type = 'search';
    keyword.maxLength = 150;
    keyword.required = true;
    keyword.placeholder = configuration.placeholder;
    keyword.setAttribute('aria-label', configuration.title + '搜索关键词');
    const start = button('开始采集', 'primary wb-grab');
    start.type = 'submit';
    searchRow.append(keyword, start);
    const field = node('fieldset', undefined, 'wb-platforms');
    field.append(node('legend', '平台'));
    const platforms = Object.entries(configuration.platforms).map(([key, label]) => {
      const option = node('label');
      const input = node('input');
      input.type = 'checkbox';
      input.value = key;
      input.checked = true;
      option.append(input, node('span', label));
      field.append(option);
      return input;
    });
    const status = node('p', '', 'wb-collection-status');
    status.setAttribute('role','status');
    const archive = node('div', undefined, 'wb-collection-archive');
    const result = node('div', undefined, 'wb-collection-result');
    const actions = node('div', undefined, 'wb-collection-actions');
    const preview = button('查看' + configuration.sheet, 'wb-preview');
    const download = exportLink();
    download.setAttribute('aria-label', '下载' + configuration.sheet + ' Excel');
    actions.append(preview, download);
    result.append(actions);
    result.hidden = true;
    archive.append(metric, result);
    form.append(searchRow, field);
    entry.append(form,status);
    card.append(heading,entry,archive);
    return {card, form, keyword, platforms, start, status, metric, result, preview, download};
  }

  function bars(title, rows, maximum=Math.max(1,...rows.map(row=>row.count)), className='') {
    const section = node(title?'section':'div',undefined,className);
    if (title) section.append(node('h4', title));
    const chart = node('div', undefined, 'wb-collection-bars');
    for (const row of rows) {
      const label = node('div');
      const meter = node('meter');
      meter.setAttribute('aria-hidden', 'true');
      meter.max = maximum;
      meter.value = row.count;
      const name=node('span',row.label);
      name.title=row.label;
      label.append(name, meter, node('strong', format.format(row.count)));
      chart.append(label);
    }
    section.append(chart);
    return section;
  }

  const painShades = ['#18553e','#2b684b','#3b7657','#4a8363','#5a906f','#6a9d7a'];
  const painShade = index => painShades[Math.min(index, painShades.length - 1)];
  const minPainComments = 2;
  const maxPainTerms = 20;

  const columns = {
    social: [['平台', row => row.platform_label], ['视频/帖子', row => row.parent_title], ['评论时间', row => row.published_at],
      ['评论原文', row => row.text], ['评论层级', row => row.comment_level === 1 ? '一级评论' : row.comment_level > 1 ? '回复' : ''],
      ['清洗状态', row => row.cleaning_status], ['链接', row => sourceLink(row.source_url)]],
    commerce: [['商品名称', row => row.name], ['价格', row => availableValue(row.price_display) ? [row.price_display, row.currency].filter(Boolean).join(' ') : '未披露'],
      ['销量', row => availableValue(row.sales_display) ? row.sales_display : '未披露'], ['类别', row => row.category],
      ['平台', row => row.platform_label], ['采集时间', row => row.collected_at], ['链接', row => sourceLink(row.url)]]
  };

  function detailTable(channel, rows) {
    const table = node('table');
    table.dataset.channel = channel;
    table.setAttribute('aria-label', channels[channel].sheet);
    const header = table.createTHead().insertRow();
    for (const [name] of columns[channel]) {
      const heading = node('th', name);
      heading.scope = 'col';
      header.append(heading);
    }
    const body = table.createTBody();
    for (const row of rows) {
      const line = body.insertRow();
      for (const [, read] of columns[channel]) {
        const value = read(row);
        const cell = line.insertCell();
        if (value instanceof HTMLElement) cell.append(value);
        else cell.textContent = availableValue(value) ? String(value) : '—';
      }
      if (row.sales_basis) line.cells[2].title = [row.sales_basis, row.sales_window].filter(Boolean).join(' · ');
    }
    return table;
  }

  function mount(host, context) {
    const cards = Object.fromEntries(Object.entries(channels).map(([key, data]) => [key, channelCard(key, data)]));
    const pagePanes = {};
    for (const key of Object.keys(channels)) {
      const pane = node('section',undefined,'wb-collection-page');
      pane.id = 'wb-collection-page-' + key;
      pane.dataset.page = key;
      pane.append(cards[key].card);
      pagePanes[key] = pane;
    }
    const socialAnalysis = node('section',undefined,'wb-collection-analysis wb-social-analysis');
    const socialHeading = node('div',undefined,'wb-collection-analysis-heading');
    socialHeading.append(node('h3','评论痛点解析'),node('p','按当前研究范围的清洗评论归纳。'));
    const socialContent=node('div',undefined,'wb-collection-analysis-content');
    const painRetry=button('重新读取痛点分析');
    painRetry.hidden=true;
    socialAnalysis.append(socialHeading,socialContent,painRetry);
    pagePanes.social.append(socialAnalysis);
    const commerceAnalysis = node('section',undefined,'wb-collection-analysis wb-commerce-analysis');
    const commerceHeading = node('div',undefined,'wb-collection-analysis-heading');
    commerceHeading.append(node('h3','商品样本分析'),node('p'));
    const commerceMode = button('', 'wb-commerce-sample-toggle');
    commerceMode.hidden = true;
    commerceHeading.append(commerceMode);
    const commerceContent=node('div',undefined,'wb-collection-analysis-content wb-commerce-content');
    const commerceCharts=node('div');
    commerceAnalysis.append(commerceHeading,commerceContent);
    pagePanes.commerce.append(commerceAnalysis);
    const reviewSummary = node('section', undefined, 'wb-product-review');
    reviewSummary.hidden = true;
    const reviewHeading = node('h3', '单品评论筛选');
    reviewHeading.id = 'wb-product-review-title';
    reviewSummary.setAttribute('aria-labelledby', reviewHeading.id);
    const reviewCounts = node('dl', undefined, 'wb-product-review-counts');
    const metricLabels = {
      input_count: '原始评论',
      screened_comment_count: '已清洗评论',
      review_count: '单品相关原文',
      confirmed_topic_count: '主要痛点',
    };
    const reviewMetrics = Object.entries(metricLabels).map(([key, label]) => {
      const group = node('div');
      const term = node('dt', label);
      const value = node('dd');
      group.append(term, value);
      reviewCounts.append(group);
      return {key, group, term, value};
    });
    reviewMetrics[0].group.className = 'wb-product-review-total';
    const reviewDownload = exportLink();
    reviewDownload.textContent = '下载逐条筛选明细';
    reviewSummary.append(reviewHeading, reviewCounts, reviewDownload);
    pagePanes.social.append(reviewSummary);
    const toolbar = node('div', undefined, 'wb-collection-nav');
    const note = node('span', undefined, 'subtle wb-collection-note');
    const routeHost = node('details', undefined, 'ui-source-disclosure wb-route-host');
    routeHost.id = 'ui-workbench-collection-routes';
    const routeSummary = node('summary', '新任务采集方式');
    routeHost.append(routeSummary);
    const advanced = button('新建研究与范围设置');
    advanced.onclick = () => context.openSetup();
    toolbar.append(note, advanced, routeHost);
    const table = node('dialog',undefined,'wb-collection-dialog');
    table.setAttribute('aria-labelledby','wb-collection-dialog-title');
    const tableHeading = node('header',undefined,'wb-collection-dialog-heading');
    const tableTitle = node('div');
    tableTitle.append(node('h3','采集明细','wb-collection-dialog-title'),node('p','','wb-collection-dialog-meta'));
    tableTitle.firstChild.id='wb-collection-dialog-title';
    tableHeading.append(tableTitle);
    const dialogActions=node('div',undefined,'wb-collection-dialog-actions');
    const dialogExport=exportLink();
    const close=button('关闭','wb-dialog-close');
    close.setAttribute('aria-label','关闭数据明细');
    close.autofocus=true;
    const dialogFilter=node('details',undefined,'wb-category-filter wb-dialog-category-filter');
    const dialogFilterLabel=node('summary','全部品类');
    const dialogFilterOptions=node('div',undefined,'wb-category-options');
    dialogFilter.append(dialogFilterLabel,dialogFilterOptions);
    dialogFilterLabel.setAttribute('aria-label','筛选商品类别');
    const clearPriceBand=button('', 'wb-dialog-price-band');
    clearPriceBand.hidden=true;
    const shortlistToggle=button('加入备选');
    shortlistToggle.hidden=true;
    dialogActions.append(dialogFilter,clearPriceBand,shortlistToggle,dialogExport,close);
    tableHeading.append(dialogActions);
    const tableContainer=node('div',undefined,'wb-collection-table');
    const tableStatus=node('p','', 'wb-collection-status');
    tableStatus.setAttribute('role','status');
    const retryDetail=button('重新读取明细');
    retryDetail.hidden=true;
    const page = node('nav',undefined,'wb-collection-pagination');
    page.setAttribute('aria-label','数据明细翻页');
    const previous = button('上一页'), next = button('下一页'), pageLabel = node('span',undefined,'subtle');
    page.append(previous,pageLabel,next);
    table.append(tableHeading,tableStatus,retryDetail,tableContainer,page);
    const fetchStatus = node('p', undefined, 'wb-collection-status');
    fetchStatus.setAttribute('role','status');
    const retry = button('重新读取');
    retry.hidden = true;
    host.classList.add('wb-collection');
    host.append(fetchStatus,retry,pagePanes.social,pagePanes.commerce,toolbar,table);

    let identity, activeProject, queryKey, reader, data;
    const posting=new Set(), keywordDrafts=new Map();
    let activeChannel='social';
    let painVoc = null, painIdentity = '', painStatus = 'idle';
    let shortlist = new Set();
    let activeDialog='', dialogCategory='', dialogOffset=0, dialogReader, dialogSignature;
    let commerceFull=false, dialogBalanced=false;
    let dialogPriceBand=null;
    const limit=12;
    const setChannel=channel=>{
      activeChannel=channel;
      for(const [key,pane] of Object.entries(pagePanes)){
        pane.hidden=channel!==key;
      }
    };
    setChannel('social');
    const showStatus = (card,text,error=false) => {
      if(card.status.textContent!==text)card.status.textContent=text;
      card.status.classList.toggle('is-error',error);
    };
    const shortlistKey=()=> 'workbench:collection-shortlist:'+identity;
    const readShortlist=()=>{
      if(!identity)return new Set();
      try {
        const saved=JSON.parse(localStorage.getItem(shortlistKey())||'[]');
        return new Set(Array.isArray(saved)?saved.filter(value=>typeof value==='string'):[]);
      } catch { return new Set(); }
    };
    const shortlistStatus=node('p','','wb-collection-status');
    shortlistStatus.setAttribute('role','status');
    commerceAnalysis.append(shortlistStatus);
    const dialogCategories = () => dialogBalanced ? data?.comparison?.categories || [] : data?.ecommerce.categories || [];
    commerceMode.onclick=()=>{
      commerceFull=!commerceFull;
      renderCommerceAnalysis(data);
    };
    const paintShortlistToggle=()=>{
      const visible=activeDialog==='commerce'&&Boolean(dialogCategory)&&
        (shortlist.has(dialogCategory)||dialogCategories().some(item=>item.label===dialogCategory));
      const selected=visible&&shortlist.has(dialogCategory);
      shortlistToggle.hidden=!visible;
      shortlistToggle.textContent=selected?'移出备选':'加入备选';
    };
    shortlistToggle.onclick=()=>{
      if(!identity||activeDialog!=='commerce'||!dialogCategory)return;
      const category=dialogCategory;
      const remove=shortlist.has(category);
      if(remove)shortlist.delete(category);
      else shortlist.add(category);
      try {
        localStorage.setItem(shortlistKey(),JSON.stringify([...shortlist]));
        shortlistStatus.textContent='';
      } catch {
        shortlistStatus.textContent='浏览器存储不可用，本次备选将在关闭页面后清空。';
      }
      paintShortlistToggle();
      renderCommerceAnalysis(data);
    };
    const handleResult = view => {
      data=view;
      const comments=view.social, products=view.ecommerce;
      const showMetric=(card,count,unit)=>{
        const total=node('div',undefined,'wb-collection-total');
        total.append(node('strong',format.format(count)),node('span',' '+unit));
        card.metric.replaceChildren(total);
      };
      showMetric(cards.social,comments.total,'条评论');
      showMetric(cards.commerce,products.all_total,'条商品');
      for (const [key, configuration] of Object.entries(channels)) {
        const href=view.downloads?.[configuration.kind];
        setExport(cards[key].download,href);
        cards[key].result.hidden=!view.available||!view[configuration.dataset].total;
      }
      updateDialogCategories();
      renderSocialAnalysis(view);
      renderCommerceAnalysis(view);
      if(activeDialog)void readDialog();
    };
    function renderSocialAnalysis(view){
      const run=context.getState()?.run;
      const socialTotal=Number(view?.social?.total||0);
      if(!view?.social||socialTotal<=0||busyRun(run)){
        painRetry.hidden=true;
        socialContent.replaceChildren(node('p',busyRun(run)?'采集完成后才会生成评论痛点解析。':socialTotal<=0?'当前还没有评论样本。':'评论痛点正在整理…','wb-collection-analysis-empty'));
        return;
      }
      const painReview=painVoc?.pain_semantic_review;
      const candidates=painReview?.status==='legacy_unreviewed'?[]:painVoc?.core_pain_points;
    
      const cloudRows=(Array.isArray(candidates)?candidates:[])
        .filter(item=>item.usable_as_research_finding!==false &&
          !['pending_review','needs_review'].includes(item.review_status))
        .map(item=>({
          label:String(item.pain || item.label || '').trim(),
          count:item.comment_count ?? (item.statistical_unit === 'parent_content' ? 0 : item.count)
        }))
        .filter(({label,count})=>label && !/^(?:我|感觉|觉得|希望|想要|建议|担心|听说)/.test(label) &&
          validCount(count) && count>=minPainComments)
        .sort((a,b)=>b.count-a.count||a.label.localeCompare(b.label,'zh-CN'))
        .slice(0,maxPainTerms);
      const analysisSummary=painVoc?.analysis_summary||{};
      const analyzedCount=validCount(painVoc?.review_count)?painVoc.review_count:
        validCount(analysisSummary.scope_count)?analysisSummary.scope_count:null;
      const analysisMeta=socialHeading.querySelector('p');
      const metrics=[[analyzedCount,'条纳入分析']];
      analysisMeta.replaceChildren(...metrics.filter(([count])=>count!==null).map(([count,label])=>{
        const item=node('span');
        item.append(node('strong',format.format(count)),document.createTextNode(' '+label));
        return item;
      }));
      socialContent.replaceChildren();
      painRetry.hidden=!['error','requires_reconciliation'].includes(painStatus);
      const themes=node('div',undefined,'wb-pain-themes');
      if(cloudRows.length){
        const maxComments=cloudRows[0].count;
        const cloud=node('figure',undefined,'wb-pain-cloud');
        cloud.setAttribute('aria-label','评论痛点词云');
        const words=node('ul',undefined,'wb-pain-cloud-words');
        for(const [rank,row] of cloudRows.entries()){
          const term=node('li',row.label,'wb-pain-cloud-term');
          term.dataset.count=String(row.count);
          term.style.setProperty('--pain-tone',painShade(rank));
          const weight=Math.log(row.count)/Math.log(maxComments);
          term.style.setProperty('--pain-word-size',`${(16+weight*24).toFixed(1)}px`);
          term.title=format.format(row.count)+' 条评论';
          term.append(node('span',`，${term.title}`,'ui-sr-only'));
          words.append(term);
        }
        cloud.append(words);
        socialContent.append(cloud);
        const group=node('section',undefined,'wb-pain-group');
        group.append(node('h4','主要痛点','wb-pain-group-title'));
        const previewCount=5;
        const preview=bars(null,cloudRows.slice(0,previewCount),maxComments);
        preview.querySelectorAll('.wb-collection-bars > div').forEach((row,index)=>row.style.setProperty('--pain-tone',painShade(index)));
        group.append(preview);
        if(cloudRows.length>previewCount){
          const more=node('details',undefined,'wb-collection-breakdown');
          const moreRows=bars(null,cloudRows.slice(previewCount),maxComments);
          moreRows.querySelectorAll('.wb-collection-bars > div').forEach((row,index)=>row.style.setProperty('--pain-tone',painShade(index+previewCount)));
          moreRows.tabIndex=0;
          moreRows.setAttribute('role','region');
          moreRows.setAttribute('aria-label','其余主要痛点');
          more.append(node('summary','查看其余 '+format.format(cloudRows.length-previewCount)+' 个主题'),moreRows);
          group.append(more);
        }
        themes.append(group);
      } else {
        const empty = {
          loading:'正在读取评论痛点…',
          error:'评论痛点读取失败。',
          ready:'暂无同一问题获得至少 2 条去重评论支持。',
          requires_reconciliation:'分析任务状态待确认。',
          no_eligible_comments:'当前分析范围内没有符合条件的评论。',
          no_eligible_social_comments:'当前分析范围内没有符合条件的社媒评论。'
        };
        themes.append(node('p',empty[painStatus]||'清洗与分析完成后，评论痛点会显示在这里。','wb-collection-analysis-empty'));
      }
      socialContent.append(themes);
      if(view?.social.platforms.length){
        const sources=node('details',undefined,'wb-collection-breakdown wb-platform-breakdown');
        sources.append(node('summary','评论来源'),bars(null,view.social.platforms));
        socialContent.append(sources);
      }
    }
    function renderCommerceAnalysis(view){
      commerceContent.replaceChildren();
      commerceMode.hidden=!view?.comparison;
      if(!view){
        window.workbenchCommerce.render(commerceCharts, null);
        commerceHeading.querySelector('p').textContent='';
        commerceContent.append(node('p','采集后可查看品类分布并添加备选。','wb-collection-analysis-empty'));
        return;
      }
      const comparison=view.comparison;
      const balanced=Boolean(comparison&&!commerceFull);
      const displayEcommerce=balanced ? {categories:comparison.categories, all_total:comparison.total,
        rows:comparison.categories.flatMap(item=>item.rows||[]), charts:comparison.charts} : view.ecommerce;
      const categories=displayEcommerce.categories || [];
      const totalLabel=node('div',undefined,'wb-collection-total');
      totalLabel.append(node('strong',format.format(displayEcommerce.all_total)),node('span',' 条商品'));
      const metricNote=balanced?'去重均衡样本。Excel 包含本批原始商品。':'本批原始商品。可下载 Excel 逐条核对。';
      cards.commerce.metric.replaceChildren(totalLabel,node('small',metricNote));
      cards.commerce.preview.textContent=balanced?'查看样本明细':'查看商品明细';
      cards.commerce.preview.onclick=()=>openDialog('commerce','',null,balanced);
      const note=commerceHeading.querySelector('p');
      note.textContent = balanced
        ? `${format.format(displayEcommerce.all_total)} 件 · ${format.format(categories.length)} 类 · 每类最多 ${format.format(comparison.per_category_limit)} 件 · 去重归档样本`
        : `${format.format(displayEcommerce.all_total)} 件 · ${format.format(categories.length)} 类`;
      if(comparison) commerceMode.textContent=balanced?'查看本批原始分布':'返回均衡对比';
      if(!categories.length&&!shortlist.size){
        commerceContent.append(node('p','当前研究尚无可展示的电商商品。','wb-collection-analysis-empty'));
        return;
      }
      const candidateList=node('div',undefined,'wb-product-candidate-list');
      const rankedCategories=[...categories].sort((a,b)=>Number(b.count||0)-Number(a.count||0)||String(a.label||'').localeCompare(String(b.label||''),'zh-CN'));
      const rankingRows=rankedCategories.slice(0,20);
      const maximum=Math.max(1,...rankingRows.map(item=>item.count));
      for(const [rank,item] of rankingRows.entries()){
        const choose=button('', 'wb-product-candidate');
        const sourceLabel=item.source_label||item.label;
        const selected=shortlist.has(sourceLabel);
        choose.setAttribute('aria-label','查看'+item.label+'类商品，'+format.format(item.count)+'件'+(selected?'，已加入备选':''));
        choose.setAttribute('aria-haspopup','dialog');
        const meter=node('meter');
        meter.setAttribute('aria-hidden','true');
        meter.max=maximum;
        meter.value=item.count;
        choose.append(node('span',`TOP ${String(rank+1).padStart(2,'0')} · ${item.label}`),node('strong',format.format(item.count)),meter);
        if(selected)choose.classList.add('is-shortlisted');
        choose.onclick=()=>openDialog('commerce',sourceLabel,null,balanced);
        candidateList.append(choose);
      }
      const candidates=node('section',undefined,'wb-product-candidates');
      candidates.append(node('h4','商品样本排行榜'));
      candidates.append(node('p','按商品样本数量排序。点击条目可查看明细。','wb-commerce-scope-note'));
      if(balanced){
        candidates.append(node('p',`原始均衡样本 ${format.format(comparison.total)} 件，按商品链接去重。`,'wb-commerce-scope-note'));
      } else if(view.comparisonUnavailable){
        candidates.append(node('p','均衡样本暂未读取，当前显示本批采集分布。','wb-commerce-scope-note'));
      }
      candidates.append(candidateList);
      if(categories.length>20){
        const all=button('查看全部品类','wb-product-candidate-all');
        all.onclick=()=>openDialog('commerce','',null,balanced);
        candidates.append(all);
      }
      window.workbenchCommerce.render(commerceCharts, displayEcommerce, {
        openProducts:(category,priceBand)=>openDialog('commerce',category,priceBand??null,balanced),
        rankingScope:balanced?'均衡归档样本':'当前已加载样本'
      });
      if(shortlist.size){
        const saved=node('section',undefined,'wb-commerce-shortlist');
        const list=node('div',undefined,'wb-collection-actions');
        for(const category of shortlist){
          const review=button(category);
          review.setAttribute('aria-label','查看备选 '+category);
          review.onclick=()=>openDialog('commerce',category,null,
            Boolean(comparison?.categories.some(item=>item.label===category)));
          list.append(review);
        }
        saved.append(node('h4','已选备选 · '+format.format(shortlist.size)),list);
        candidates.append(saved);
      }
      commerceContent.append(candidates,commerceCharts);
    }
    const painAnalysisId = (run,wave) => wave===2
      ?run?.product_comment_review?.file_id:run?.category_comment_review?.file_id;
    async function readPain(run, wave, analysisId, controller) {
      const endpoint=analysisId
        ?api+'/'+encodeURIComponent(run.id)+'/artifacts/'+encodeURIComponent(analysisId)
        :api+'/'+encodeURIComponent(run.id)+'/voc?wave='+wave;
      try {
        const response=await fetch(endpoint,{signal:controller.signal});
        if(!response.ok)throw Error('评论痛点读取失败');
        const result=await response.json();
        if(reader!==controller)return;
        if(analysisId&&(result.data_source?.run_id!==run.id||result.data_source?.wave!==wave)){
          throw Error('评论痛点来源与研究不一致');
        }
        painVoc=result.voc||null;
        const availability=result.data_source?.availability;
        painStatus=!painVoc||availability?.startsWith('no_eligible')?availability||'unavailable':'ready';
      } catch {
        if(reader!==controller||controller.signal.aborted)return;
        painStatus='error';
      }
      renderSocialAnalysis(data);
    }
    async function read(run, snapshot, force=false) {
      const wave=collectionWave(run);
      const reference=wave===1?run.first_wave_comment_reference?.run_id:null;
      const signature=JSON.stringify([run.id,wave,reference,snapshot]);
      if(signature===queryKey&&!force)return;
      queryKey=signature;
      reader?.abort();
      const controller=new AbortController();
      reader=controller;
      const params=new URLSearchParams({wave:String(wave),limit:'1'});
      const analysisId=painAnalysisId(run,wave);
      const nextPainIdentity=JSON.stringify([run.id,wave,snapshot.cleaning,snapshot.analysis]);
      if(painIdentity!==nextPainIdentity){
        painIdentity=nextPainIdentity;
        painVoc=null;
        painStatus='idle';
      }
      const loadPain=force||['idle','error','loading'].includes(painStatus);
      if(loadPain){
        painStatus='loading';
        renderSocialAnalysis(data);
      }
      fetchStatus.textContent=data?'':'正在读取当前研究数据…';
      retry.hidden=true;
      if(loadPain)void readPain(run,wave,analysisId,controller);
      try {
        const [view,sample,comparison]=await Promise.all([
          collectionView(run.id,params,controller.signal),
          reference&&reference!==run.id?collectionView(reference,params,controller.signal).catch(()=>null):null,
          readCommerceComparison(run,controller.signal).catch(()=>null)
        ]);
        if(reader!==controller||view.run_id!==identity)return;
        view.comparison = comparison;
        view.comparisonUnavailable = Boolean(run.commerce_category_comparison && !comparison);
        if(sample?.available&&sample.social?.total&&sample.synthetic===view.synthetic){
          view.social=sample.social;
          view.downloads.comments=sample.downloads?.comments;
          view.commentReference=true;
          view.commentReferenceRun=reference;
        }
        handleResult(view);
        fetchStatus.textContent=view.synthetic?'当前显示模拟回测批次。':reference&&!view.commentReference?'历史原始样本暂未读取，当前展示任务自有评论。':'';
      } catch(error) {
        if(reader!==controller||controller.signal.aborted)return;
        fetchStatus.textContent=error instanceof Error?error.message:'采集结果读取失败';
        retry.hidden=false;
      }
    }
    const currentSnapshot = () => {
      const state=context.getState();
      const run=state?.run;
      const wave=collectionWave(run);
      const collectionStage='collection_wave'+wave;
      const cleaningStage=wave===2?'cleaning':'cleaning_wave1';
      const analysisStage='wave'+wave;
      const stageSnapshot=key=>state?.stageIndex?.find(item=>item.stage===key)?.snapshot_id;
      const stageStatus=key=>run?.stages?.find(item=>item.key===key)?.status;
      const collection=run?.results?.[collectionStage];
      return {
        collection:[stageSnapshot(collectionStage),collection?.comment_count,collection?.product_count,
          run?.commerce_category_comparison?.file_id],
        cleaning:[stageSnapshot(cleaningStage),stageStatus(cleaningStage)],
        analysis:[painAnalysisId(run,wave),stageSnapshot(analysisStage),stageStatus(analysisStage),
          run?.agent_dispatch?.requires_reconciliation||run?.agent_dispatch?.status==='unknown']
      };
    };
    const reload = (force=false) => {
      const run=context.getState()?.run;
      if(run)void read(run,currentSnapshot(),force);
    };
    retry.onclick=()=>reload(true);
    painRetry.onclick=()=>reload(true);
    async function readDialog(force=false){
      if(!activeDialog||!data?.available)return;
      const channel=activeDialog, configuration=channels[channel];
      const runId=channel==='social'&&data.commentReferenceRun?data.commentReferenceRun:identity;
      const wave=collectionWave(context.getState()?.run);
      const params=new URLSearchParams({wave:String(wave),offset:String(dialogOffset),limit:String(limit)});
      if(channel==='commerce'&&dialogCategory)params.set('category',dialogCategory);
      if(channel==='commerce'&&dialogPriceBand!==null)params.set('price_band',String(dialogPriceBand));
      const signature=JSON.stringify([runId,channel,dialogBalanced,dialogCategory,dialogPriceBand,dialogOffset,queryKey]);
      if(signature===dialogSignature&&!force)return;
      dialogSignature=signature;
      dialogReader?.abort();
      const controller=new AbortController();dialogReader=controller;
      tableStatus.textContent='正在读取明细…';
      tableStatus.classList.remove('is-error');
      retryDetail.hidden=true;
      previous.disabled=next.disabled=true;
      setExport(dialogExport,null);
      tableContainer.setAttribute('aria-busy','true');
      try{
        let view;
        if(dialogBalanced){
          const comparison=data.comparison;
          const sampled=(comparison?.categories||[]).filter(item=>!dialogCategory||item.label===dialogCategory);
          const rows=sampled.flatMap(item=>item.rows).filter(row=>dialogPriceBand===null||row.price_band===dialogPriceBand);
          const download=!dialogCategory && dialogPriceBand===null && comparison?.download_href;
          const prefix=api+'/'+encodeURIComponent(runId)+'/files/';
          view={ecommerce:{total:rows.length,rows:rows.slice(dialogOffset,dialogOffset+limit)},
            downloads:{products:typeof download==='string'&&download.startsWith(prefix)?download:null}};
        } else {
          view=await collectionView(runId,params,controller.signal);
        }
        if(dialogReader!==controller||!table.open)return;
        const channelView=view[configuration.dataset];
        const total=channelView.total;
        if(dialogOffset>0&&dialogOffset>=total){
          dialogOffset=Math.max(0,Math.floor((total-1)/limit)*limit);
          void readDialog();
          return;
        }
        tableTitle.lastChild.textContent=(dialogBalanced?'均衡样本 · ':data.commentReference&&channel==='social'?'历史原始评论 · ':'')+
          format.format(total)+' '+configuration.unit;
        setExport(dialogExport,view.downloads?.[configuration.kind]);
        tableContainer.replaceChildren(total?detailTable(channel,channelView.rows):node('p','当前筛选下暂无明细。','subtle'));
        tableContainer.scrollTop=0;
        const last=Math.min(dialogOffset+limit,total);
        pageLabel.textContent=total?`第 ${dialogOffset+1}–${last} 条，共 ${format.format(total)} 条`:'暂无明细';
        previous.disabled=dialogOffset===0;
        next.disabled=dialogOffset+limit>=total;
        page.hidden=total<=limit;
        tableStatus.textContent='';
      }catch(error){
        if(dialogReader!==controller||controller.signal.aborted)return;
        tableStatus.textContent=error instanceof Error?error.message:'明细读取失败';
        tableStatus.classList.add('is-error');
        tableContainer.replaceChildren();
        page.hidden=true;
        retryDetail.hidden=false;
      }finally{
        if(dialogReader===controller)tableContainer.removeAttribute('aria-busy');
      }
    }
    const openDialog=(key,initialCategory='',initialPriceBand=null,balanced=false)=>{
      if(!data?.available||table.open)return;
      activeDialog=key;dialogCategory=initialCategory;dialogPriceBand=initialPriceBand;dialogOffset=0;dialogSignature='';
      dialogBalanced=balanced;
      dialogFilter.open=false;
      updateDialogCategories();
      tableTitle.firstChild.textContent=channels[key].sheet;
      tableTitle.lastChild.textContent='';
      tableContainer.replaceChildren();
      page.hidden=true;
      table.showModal();void readDialog(true);
    };
    cards.social.preview.onclick=()=>openDialog('social');
    cards.commerce.preview.onclick=()=>openDialog('commerce');
    close.onclick=()=>table.close();
    table.addEventListener('close',()=>{
      if(table.open)return;
      activeDialog='';dialogReader?.abort();dialogReader=null;tableContainer.removeAttribute('aria-busy');
    });
    table.addEventListener('click',event=>{if(event.target===table)table.close();});
    previous.onclick=()=>{dialogOffset=Math.max(0,dialogOffset-limit);void readDialog();};
    next.onclick=()=>{dialogOffset+=limit;void readDialog();};
    retryDetail.onclick=()=>void readDialog(true);
    clearPriceBand.onclick=()=>{
      dialogPriceBand=null;dialogOffset=0;
      updateDialogCategories();
      (dialogFilter.hidden?close:dialogFilterLabel).focus();
      void readDialog();
    };
    function updateDialogCategories(){
      const categories=dialogCategories();
      const run=context.getState()?.run;
      dialogFilter.hidden=activeDialog!=='commerce'||!categories.length;
      dialogFilterLabel.textContent=dialogCategory||'全部品类';
      const bands=(dialogBalanced?data?.comparison:data?.ecommerce)?.charts?.price_bands;
      const priceLabel=dialogPriceBand===null?'':bands?.[dialogPriceBand]?.label;
      clearPriceBand.hidden=activeDialog!=='commerce'||!priceLabel;
      if(priceLabel){
        clearPriceBand.textContent=priceLabel+' ×';
        clearPriceBand.setAttribute('aria-label','清除价格带筛选：'+priceLabel);
      }
      paintShortlistToggle();
      dialogFilterOptions.replaceChildren(...[{label:'全部品类',value:''},...categories.map(row=>({label:row.label+'（'+row.count+'）',value:row.label}))].map(option=>{
        const item=button(option.label);item.setAttribute('aria-pressed',String(dialogCategory===option.value));
        item.onclick=()=>{
          dialogCategory=option.value;dialogOffset=0;dialogFilter.open=false;
          updateDialogCategories();dialogFilterLabel.focus();void readDialog();
        };
        return item;
      }));
    }
    dialogFilter.onkeydown=event=>{if(event.key==='Escape'&&dialogFilter.open){event.preventDefault();dialogFilter.open=false;dialogFilterLabel.focus();}};
    table.addEventListener('pointerdown',event=>{if(!dialogFilter.contains(event.target))dialogFilter.open=false;});

    for(const [key,card] of Object.entries(cards))card.form.onsubmit=async event=>{
      event.preventDefault();
      const keyword=card.keyword.value.trim(), platforms=card.platforms.filter(item=>item.checked&&!item.disabled).map(item=>item.value);
      if(!keyword||!platforms.length){showStatus(card,'请输入关键词并至少选择一个平台。',true);return;}
      const currentRun=channelRun(context.getState()?.run,key);
      if(posting.has(key)||busyRun(currentRun)||(context.getState()?.mutating&&currentRun))return;
      card.error='';
      posting.add(key);
      sync(context.getState()?.run);
      try {
        await context.start({keyword,platforms,channel:key});
        const error=document.getElementById('error');
        if(error&&!error.classList.contains('hidden'))card.error=error.textContent.trim();
      } catch(error) {
        card.error=error instanceof Error ? error.message : '采集未提交，请重试。';
      }
      finally { posting.delete(key);sync(context.getState()?.run); }
    };

    function sync(run) {
      const productTrack = run?.settings?.research_track === 'product';
      const review = productTrack ? {...(run.product_comment_review || {})} : null;
      if (productTrack) {
        const collection = run?.results?.collection_wave2 || {};
        const cleaning = run?.results?.cleaning || {};
        const summary = cleaning.summary || cleaning;
        const inputCount = summary.input_count ?? collection.comment_count ?? collection.comments_count;
        const retainedCount = summary.retained_count ?? summary.kept ?? summary.retained;
        const pendingCount = summary.semantic_pending_count ?? summary.pending_count;
        if (validCount(inputCount)) review.input_count = inputCount;
        if (validCount(retainedCount)) review.screened_comment_count = retainedCount;
        if (validCount(pendingCount)) review.pending_comment_count = pendingCount;
      }
      reviewSummary.hidden = !validCount(review?.input_count);
      if (!reviewSummary.hidden) {
        const complete = review.screened_comment_count === review.input_count;
        for (const {key, group, term, value} of reviewMetrics) {
          const count = review[key];
          group.hidden = !validCount(count) || (key === 'screened_comment_count' && complete);
          if (!group.hidden) {
            const label = format.format(count);
            if (value.textContent !== label) value.textContent = label;
          }
          if (key === 'input_count') {
            const label = complete ? '已清洗原始评论' : metricLabels.input_count;
            if (term.textContent !== label) term.textContent = label;
          }
        }
      }
      const currentCleaningArtifact = productTrack
        ? (run?.artifacts || []).find(item => item.stage === 'cleaning'
          && item.media_type === 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')?.id
        : null;
      const auditId = review?.audit_file_id;
      const downloadHref = currentCleaningArtifact
        ? api + '/' + encodeURIComponent(run.id) + '/artifacts/' + encodeURIComponent(currentCleaningArtifact)
        : /^[a-f0-9]{32}$/.test(auditId || '') ? api + '/' + encodeURIComponent(run.id) + '/files/' + auditId : null;
      setExport(reviewDownload, !reviewSummary.hidden ? downloadHref : null);
      const project=document.getElementById('project')?.value||'';
      if(project!==activeProject){
        if(activeProject!==undefined)keywordDrafts.set(activeProject,Object.fromEntries(Object.entries(cards).map(([key,card])=>[key,card.keyword.value])));
        const drafts=keywordDrafts.get(project)||{};
        for(const [key,card] of Object.entries(cards))card.keyword.value=drafts[key]||'';
        activeProject=project;
      }
      const useRun=canAppend(run)||draftRun(run)||Boolean(editableRun(run)&&busyRun(run));
      const scope=useRun?'run':'draft';
      if (routeHost.dataset.scope!==scope || (run?.id||null)!==identity) {
        routeHost.dataset.scope=scope;
        routeSummary.textContent=useRun?'当前任务采集方式':'新任务采集方式';
        routeHost.open=useRun;
      }
      if((run?.id||null)!==identity){
        reader?.abort();reader=null;data=null;queryKey=null;
        painVoc=null;painIdentity='';painStatus='idle';
        commerceFull=false;dialogBalanced=false;
        identity=run?.id||null;
        shortlist=readShortlist();
        shortlistStatus.textContent='';
        dialogReader?.abort();dialogSignature='';dialogCategory='';dialogPriceBand=null;dialogOffset=0;table.close();
        retry.hidden=true;fetchStatus.textContent='';
        for(const [key,card] of Object.entries(cards)){card.metric.textContent='尚无已保存数据';card.result.hidden=true;setExport(card.download,null);if(!posting.has(key))card.error='';}
        renderSocialAnalysis(null);
        renderCommerceAnalysis(null);
      }
      if(canAppend(run)) note.textContent='追加采集写入当前研究，已保存的记录会合并去重。';
      else note.textContent=project?'确认研究范围与采集设置后启动。':'先选择研究项目。';
      for(const [key,card] of Object.entries(cards)){
        const ownRun=channelRun(run,key);
        const locked=Boolean(posting.has(key)||busyRun(ownRun)||(context.getState()?.mutating&&ownRun));
        const platforms=channels[key].platforms;
        const wave=ownRun?.collection_progress?.['wave'+collectionWave(ownRun)]||{};
        const saved=Object.values(wave).filter(item=>Object.hasOwn(platforms,item.platform));
        const last=saved.findLast(item=>!['comments_complete','product_data_complete','comments_skipped'].includes(item.phase))||saved.at(-1);
        if(posting.has(key))showStatus(card,'正在提交本次采集…');
        else if(card.error)showStatus(card,card.error,true);
        else if(last?.message&&busyRun(ownRun))showStatus(card,platforms[last.platform]+' · '+last.message);
        else showStatus(card,'');
        for(const input of card.platforms)input.disabled=Boolean(canAppend(ownRun)&&ownRun.settings?.platforms&&!ownRun.settings.platforms.includes(input.value));
        card.start.textContent=canAppend(ownRun)?'追加采集':'开始采集';
        card.start.disabled=!project||locked||card.platforms.every(input=>input.disabled);
      }
      if(context.isActive()&&channelRun(run,activeChannel))reload();
    }
    return {sync,setChannel,pages:pagePanes};
  }

  window.workbenchCollection={mount,canAppend,channelOfRun,channelRun};
})();
