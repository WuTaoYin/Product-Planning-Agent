/* Research-bound, persistent chat. Presentation never executes model HTML in the host page. */
(() => {
  'use strict';
  const VENDOR = '/chat-assets/';
  const CHAT_FONT = '-apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue","Segoe UI Variable","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';
  const STATUS = {queued:'等待执行',running:'正在执行',streaming:'正在回答',completed:'已完成',done:'已完成',cancelled:'已停止',stopped:'已停止',failed:'失败',error:'失败',interrupted:'接收中断',pending:'准备中',submitted:'已提交'};
  const activeStatus = value => ['queued','running','streaming','pending','submitted','accepted'].includes(value);
  const safeName = value => String(value || 'download').replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').slice(0,140);
  function safeUrl(value, {image = false, origin = typeof location === 'undefined' ? 'http://localhost' : location.origin} = {}) {
    if (typeof value !== 'string' || !value.trim() || /[\x00-\x20]/.test(value.trim())) return null;
    if (image && /^data:image\/(?:png|jpeg|gif|webp|avif);base64,[a-z0-9+/=]+$/i.test(value)) return value;
    try { const url = new URL(value, origin); return ['http:','https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null; } catch { return null; }
  }
  function cleanOption(value, depth = 0, budget = {count:0}) {
    if (++budget.count > 100000 || depth > 35) throw Error('图表数据过大，请缩小展示范围。');
    if (value === null || typeof value === 'string' || typeof value === 'boolean') return value;
    if (typeof value === 'number') return Number.isFinite(value) ? value : null;
    if (Array.isArray(value)) return value.map(item => cleanOption(item,depth+1,budget));
    if (value && typeof value === 'object') {
      const result = {};
      for (const [key,item] of Object.entries(value)) if (!['__proto__','prototype','constructor'].includes(key) && typeof item !== 'function' && typeof item !== 'undefined') result[key] = cleanOption(item,depth+1,budget);
      return result;
    }
    return null;
  }
  function chartOption(input) {
    if (!input || typeof input !== 'object' || Array.isArray(input)) throw Error('图表需要有效的 ECharts option 对象。');
    let option = cleanOption(input.option || input);
    if (!option.series && typeof option.type === 'string' && Array.isArray(option.values)) {
      const {type,labels = [],values} = option;
      option = type === 'pie' ? {series:[{type:'pie',data:values.map((value,i) => ({name:labels[i] || String(i+1),value}))}]} : {xAxis:{type:'category',data:labels},yAxis:{type:'value'},series:[{type,data:values}]};
    }
    option.backgroundColor = option.backgroundColor || 'transparent';
    const workbenchFont = typeof document === 'undefined' ? '' : getComputedStyle(document.documentElement).getPropertyValue('--ui-font-sans').trim();
    option.textStyle = {...option.textStyle,color:option.textStyle?.color || '#d8d8dc',fontFamily:option.textStyle?.fontFamily || workbenchFont || CHAT_FONT};
    option.color = option.color || ['#e1e1e6','#91c9c0','#9fb9e0','#dbbf92','#dba8af','#a4cbb0','#bcb8cf'];
    option.animationDuration = Math.min(Number(option.animationDuration) || 350,1500);
    const tooltip = item => item === false ? {show:false,renderMode:'richText'} : {backgroundColor:'rgba(18,18,20,.94)',borderColor:'rgba(255,255,255,.18)',...(item || {}),textStyle:{color:'#e7e7eb',...item?.textStyle},renderMode:'richText',confine:true};
    option.tooltip = Array.isArray(option.tooltip) ? option.tooltip.map(tooltip) : tooltip(option.tooltip);
    const axis = item => ({...item,axisLabel:{color:'#a7a7ae',...item?.axisLabel},axisLine:{lineStyle:{color:'#48484f'},...item?.axisLine},splitLine:{lineStyle:{color:'rgba(255,255,255,.10)'},...item?.splitLine}});
    for (const key of ['xAxis','yAxis','radiusAxis','angleAxis']) if (option[key]) option[key] = Array.isArray(option[key]) ? option[key].map(axis) : axis(option[key]);
    if (option.legend) option.legend = Array.isArray(option.legend) ? option.legend.map(item => ({...item,textStyle:{color:'#d8d8dc',...item.textStyle}})) : {...option.legend,textStyle:{color:'#d8d8dc',...option.legend.textStyle}};
    if (option.title) option.title = Array.isArray(option.title) ? option.title.map(item => ({...item,textStyle:{color:'#f2f2f4',...item.textStyle}})) : {...option.title,textStyle:{color:'#f2f2f4',...option.title.textStyle}};
    if (option.grid) option.grid = Array.isArray(option.grid) ? option.grid.map(item => ({containLabel:true,...item})) : {containLabel:true,...option.grid};
    option.aria = {enabled:true,...option.aria};
    return option;
  }
  function decodeLines(buffer, final = false) {
    const lines = buffer.split(/\r?\n/), rest = final ? '' : lines.pop();
    const events = lines.filter(line => line.trim()).map(line => JSON.parse(line));
    return {events,rest};
  }
  const sameContext = (current,context) => current.epoch === context.epoch && current.runId === context.runId && (!context.conversationId || current.conversationId === context.conversationId);
  const api = {safeUrl,chartOption,decodeLines,sameContext,activeStatus};
  if (typeof window !== 'undefined') window.WorkbenchChat = api;
  if (typeof document === 'undefined' || document.documentElement.dataset.uiSurface !== 'research') return;

  const el = (tag,text,cls) => { const node = document.createElement(tag); if (text !== undefined) node.textContent = String(text); if (cls) node.className = cls; return node; };
  const button = (text,handler,cls = '') => { const node = el('button',text,cls); node.type = 'button'; node.addEventListener('click',handler); return node; };
  function icon(name) {
    const paths={spark:'M12 2v20M2 12h20M5 5l14 14M5 19L19 5',plus:'M12 5v14M5 12h14',summary:'M5 4h14v16H5zM8 8h8M8 12h8M8 16h5',compare:'M5 19V9M12 19V5M19 19v-7M3 21h18',plan:'M4 12h16M14 6l6 6-6 6M4 5v14',refresh:'M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-1l2 3M4 15l2 3a7 7 0 0 0 12-1',download:'M12 3v12M7 10l5 5 5-5M5 17v4h14v-4',copy:'M8 8V4h12v12h-4M4 8h12v12H4z',history:'M4 4h16v16H4zM9 4v16M13 8h4M13 12h4',attach:'M8 13l7-7a3 3 0 0 1 4 4L9 20a5 5 0 0 1-7-7L13 2M6 15l9-9',send:'M12 19V5M6 11l6-6 6 6',trash:'M4 7h16M10 11v6M14 11v6M5 7l1 14h12l1-14M9 7V4h6v3',spinner:'M12 3a9 9 0 1 0 9 9'};
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('class','chat-icon');svg.setAttribute('aria-hidden','true');svg.setAttribute('focusable','false');const path=document.createElementNS(svg.namespaceURI,'path');path.setAttribute('d',paths[name] || paths.spark);svg.append(path);return svg;
  }
  function decorateButton(node,name,label) {node.replaceChildren(icon(name),el('span',label,'chat-toolbar-label'));node.setAttribute('aria-label',label);node.title=label;return node;}
  const PERMISSION_MODES = [{value:'read_only',label:'仅分析',description:'读取与分析证据，不改动研究任务。'},{value:'research_full',label:'研究执行',description:'可按要求补采、重分析并推进当前研究。'}];
  const state = {runId:null,run:null,epoch:0,conversationId:null,conversations:[],messages:[],attachments:[],uploading:0,activeTurn:null,lastSequence:0,controller:null,historyController:null,capabilities:null,permissionMode:'research_full',permissionSaving:false,deletingConversationId:null,deletingTurnId:null,loading:false,sending:false,loaded:false,loadedConversation:null,error:'',active:false};
  const nodes = {}, charts = new Map(), scripts = new Map(), messageViews = new WeakMap();
  let dependencyPromise,activationPromise,renderTimer,threadFrame,followBottom = true,lastThreadTop = 0,contextSignature = '',mermaidCounter = 0,modalCounter = 0,richVersion = 0,activitySignature = '';
  const context = () => ({runId:state.runId,conversationId:state.conversationId,epoch:state.epoch});
  const prefix = runId => '/api/v1/research/runs/'+encodeURIComponent(runId || state.runId)+'/chat';
  const uuid = () => globalThis.crypto?.randomUUID?.() || 'chat-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2);
  async function download(content,name,type = 'text/plain;charset=utf-8',runId=state.runId) { const capturedRunId=runId;try {if(!window.WorkbenchArchive?.download)throw Error('项目文件组件未加载，请刷新后重试。');return await window.WorkbenchArchive.download(content,safeName(name),type,capturedRunId);}catch(error){if(state.runId===capturedRunId)noteError(error);} }
  function noteError(error) { state.error = error instanceof Error ? error.message : String(error); renderStatus(); }
  function disposeCharts(parent) { for (const [node,record] of charts) if (!node.isConnected || parent?.contains(node)) { record.observer?.disconnect();record.chart.dispose();charts.delete(node); } }
  function script(name) { if (scripts.has(name)) return scripts.get(name); const promise = new Promise((resolve,reject) => { const node=el('script');node.src=VENDOR+name;node.async=true;node.onload=resolve;node.onerror=() => reject(Error('本地图文组件未加载：'+name));document.head.append(node); });scripts.set(name,promise);return promise; }
  function style(name) { const href=VENDOR+name;if (document.querySelector('link[data-chat-style="'+name+'"]')) return;const link=el('link');link.rel='stylesheet';link.href=href;link.dataset.chatStyle=name;document.head.append(link); }
  async function dependencies() {
    if (!dependencyPromise) {
      style('katex/katex.min.css');style('highlight/styles/github-dark.min.css');
      dependencyPromise=Promise.all([script('marked.umd.js'),script('purify.min.js'),script('echarts.min.js'),script('mermaid.min.js'),script('highlight/highlight.min.js'),script('katex/katex.min.js').then(() => script('katex/contrib/auto-render.min.js'))]).then(() => {
        window.mermaid?.initialize({startOnLoad:false,securityLevel:'strict',theme:'base',themeVariables:{darkMode:true,background:'#000000',primaryColor:'#151515',primaryTextColor:'#e7e7eb',primaryBorderColor:'#626268',lineColor:'#a3a3ab',secondaryColor:'#202020',tertiaryColor:'#282828',textColor:'#e7e7eb',edgeLabelBackground:'#101010',fontFamily:CHAT_FONT},htmlLabels:false,flowchart:{htmlLabels:false},suppressErrorRendering:true,maxTextSize:100000});
        richVersion++;return true;
      }).catch(error => { dependencyPromise=null;throw error; });
    }
    return dependencyPromise;
  }
  async function request(path,options = {}) {
    const response=await fetch(path,{...options,credentials:'same-origin',headers:{Accept:'application/json',...(options.body instanceof FormData ? {} : options.body ? {'Content-Type':'application/json'} : {}),...options.headers}});
    let payload;try { payload=await response.json(); } catch { payload={message:'服务返回了无法读取的响应。'}; }
    if (!response.ok) { const error=Error(payload.message || payload.detail || payload.error?.message || '请求失败（'+response.status+'）');error.status=response.status;throw error; }
    return payload;
  }
  function card(title,type) { const node=el('section',undefined,'chat-block chat-block-'+type);const header=el('div',undefined,'chat-block-header');header.append(el('strong',title || '分析结果'));node.append(header);return {node,header}; }
  function sourceNote(parent,block) { if (block.description) parent.append(el('p',block.description,'chat-block-note'));if (block.source) parent.append(el('p',typeof block.source === 'string' ? block.source : JSON.stringify(block.source),'chat-block-source')); }
  function animateVisibility(element,open,kind='panel') {
    if(typeof window.__workbenchUiAnimateVisibility==='function')return window.__workbenchUiAnimateVisibility(element,open,kind);
    if(element)element.hidden=!open;
  }
  function closeModal(dialog) {
    if(!dialog.open||dialog.dataset.closing==='true')return;
    if(matchMedia('(prefers-reduced-motion: reduce)').matches||typeof dialog.animate!=='function'){dialog.close();return;}
    dialog.dataset.closing='true';dialog.inert=true;dialog.classList.add('is-closing');
    const animation=dialog.animate([{opacity:1,transform:'scale(1)'},{opacity:0,transform:'scale(.99)'}],{duration:160,easing:'cubic-bezier(.4,0,1,1)',fill:'both'});
    animation.finished.then(()=>{if(dialog.open)dialog.close();},()=>{});
  }
  function showModal(title,build) { const dialog=el('dialog',undefined,'chat-modal'),head=el('div',undefined,'chat-modal-head');head.append(el('h2',title),button('关闭',() => closeModal(dialog)));const body=el('div',undefined,'chat-modal-body');dialog.append(head,body);document.body.append(dialog);dialog.addEventListener('close',() => {disposeCharts(dialog);dialog.remove();},{once:true});dialog.addEventListener('cancel',event => {event.preventDefault();closeModal(dialog);});dialog.addEventListener('click',event => {if(event.target===dialog)closeModal(dialog);});dialog.showModal();build(body);return dialog; }
  function renderChart(block,ctx=context()) {
    const {node,header}=card(block.title || '交互图表','chart'),canvas=el('div',undefined,'chat-chart');canvas.setAttribute('role','img');canvas.setAttribute('aria-label',block.title || '分析图表');node.append(canvas);sourceNote(node,block);
    let option;
    try { option=chartOption(block.option || block); } catch(error) {canvas.append(el('p',error.message,'chat-inline-error'));return node;}
    const initialize=() => {
      if(!node.isConnected || !window.echarts) return;
      try {const chart=window.echarts.init(canvas,null,{renderer:'canvas'});chart.setOption(option,{notMerge:true});const observer=typeof ResizeObserver==='function'?new ResizeObserver(() => {if(canvas.isConnected)chart.resize();}):null;observer?.observe(canvas);charts.set(canvas,{chart,observer});}catch(error){canvas.replaceChildren(el('p','图表暂时无法绘制：'+error.message,'chat-inline-error'));}
    };
    header.append(button('放大',() => showModal(block.title || '交互图表',body => {body.append(renderChart({...block,option,title:block.title || '交互图表'},ctx));requestAnimationFrame(() => {for(const [element,record]of charts)if(body.contains(element))record.chart.resize();});})),button('PNG',() => {const chart=charts.get(canvas)?.chart;if(!chart)return;download(chart.getDataURL({type:'png',pixelRatio:2,backgroundColor:'#000000'}),(block.title || 'chart')+'.png','image/png',ctx.runId);}),button('数据',() => download(JSON.stringify(option,null,2),(block.title || 'chart')+'.json','application/json;charset=utf-8',ctx.runId)));
    const raw=el('details',undefined,'chat-source-details');raw.append(el('summary','查看图表配置'),el('pre',JSON.stringify(option,null,2)));node.append(raw);
    if(window.echarts)requestAnimationFrame(initialize);else dependencies().then(() => requestAnimationFrame(initialize)).catch(error => {if(node.isConnected)canvas.replaceChildren(el('p',error.message,'chat-inline-error'));});
    return node;
  }
  function renderTable(block,ctx=context()) {
    const rows=Array.isArray(block.rows)?block.rows:[],columns=Array.isArray(block.columns)&&block.columns.length?block.columns:(rows[0]&&typeof rows[0]==='object'&&!Array.isArray(rows[0])?Object.keys(rows[0]):[]),keys=columns.map((column,index) => typeof column==='string'?column:column.key || column.field || String(index));
    const {node,header}=card(block.title || '数据表','table'),wrap=el('div',undefined,'chat-table-scroll'),table=el('table'),head=el('tr');
    columns.forEach(column => head.append(el('th',typeof column==='string'?column:column.label || column.title || column.key)));const thead=el('thead');thead.append(head);table.append(thead);const tbody=el('tbody');
    rows.slice(0,2000).forEach(row => {const tr=el('tr');keys.forEach((key,index) => {const value=Array.isArray(row)?row[index]:row?.[key];tr.append(el('td',value===null||value===undefined?'—':typeof value==='object'?JSON.stringify(value):value));});tbody.append(tr);});table.append(tbody);wrap.append(table);node.append(wrap);
    if(rows.length>2000)node.append(el('p','页面显示前 2000 行；下载 CSV 可查看全部数据。','chat-block-note'));
    header.append(button('CSV',() => {const cell=value => {let s=value==null?'':typeof value==='object'?JSON.stringify(value):String(value);if(/^[=+@\-\t\r]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';};const all=[columns.map(column => typeof column==='string'?column:column.label || column.title || column.key),...rows.map(row => keys.map((key,index) => Array.isArray(row)?row[index]:row?.[key]))];download('\ufeff'+all.map(row => row.map(cell).join(',')).join('\r\n'),(block.title || 'table')+'.csv','text/csv;charset=utf-8',ctx.runId);}));sourceNote(node,block);return node;
  }
  function renderMermaid(block,ctx=context()) {
    const {node,header}=card(block.title || '流程图','mermaid'),content=el('div',undefined,'chat-diagram'),code=String(block.code || block.content || '');node.append(content);const details=el('details',undefined,'chat-source-details');details.append(el('summary','查看 Mermaid 源码'),el('pre',code));node.append(details);header.append(button('源码',() => download(code,(block.title || 'diagram')+'.mmd','text/plain;charset=utf-8',ctx.runId)));sourceNote(node,block);
    const render=async() => {if(!window.mermaid||!window.DOMPurify)return;try {const {svg}=await window.mermaid.render('chat-diagram-'+(++mermaidCounter),code);if(!content.isConnected)return;const fragment=window.DOMPurify.sanitize(svg,{RETURN_DOM_FRAGMENT:true,USE_PROFILES:{svg:true,svgFilters:true},FORBID_TAGS:['foreignObject','script'],FORBID_ATTR:['onload','onclick']});content.replaceChildren(fragment);const graphic=content.querySelector('svg'),width=graphic?.viewBox?.baseVal?.width;if(graphic&&Number.isFinite(width)&&width>0){graphic.style.width=Math.min(Math.ceil(width),2400)+'px';graphic.style.maxWidth='none';}content.tabIndex=0;content.setAttribute('aria-label',(block.title || '流程图')+'，可横向滚动查看');content.querySelectorAll('a').forEach(a => a.removeAttribute('href'));header.append(button('SVG',() => download(svg,(block.title || 'diagram')+'.svg','image/svg+xml',ctx.runId)));}catch(error){if(content.isConnected)content.replaceChildren(el('p','流程图语法需要调整：'+error.message,'chat-inline-error'));}};
    dependencies().then(render).catch(error => {if(content.isConnected)content.textContent=error.message;});return node;
  }
  function safePreview(value,runId) {const href=safeUrl(value);if(!href)return null;const url=new URL(href);return url.origin===location.origin&&url.pathname.startsWith('/api/v1/research/runs/'+encodeURIComponent(runId)+'/')?url.href:null;}
  function htmlFrame(block,href,title) {
    const frame=el('iframe',undefined,'chat-html-preview');frame.title=title;frame.referrerPolicy='no-referrer';frame.loading='lazy';frame.setAttribute('sandbox','allow-scripts');
    if(href)frame.src=href;
    else {
      const raw=String(block.html || block.content || ''),policy="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src https: http: data:; media-src https: http: data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'";
      frame.srcdoc='<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+policy.replace(/"/g,'&quot;')+'"><style>body{font:14px/1.6 '+CHAT_FONT+';color:#e7e7eb;background:#000000;padding:18px}a{color:#dedee5;text-decoration:underline}img,video,svg{max-width:100%}table{border-collapse:collapse}td,th{padding:8px;border:1px solid #414147}</style></head><body>'+raw+'<\/body><\/html>';
    }
    return frame;
  }
  function openHtmlPreview(block,ctx,title) {
    const href=safePreview(block.preview_href || block.url,ctx.runId),raw=String(block.html || block.content || ''),label=title || block.title || 'HTML 隔离预览';
    if(!href&&!raw)return;
    showModal(label,body => {
      body.classList.add('chat-html-modal-body');
      const tools=el('div',undefined,'chat-html-tools');
      if(href)tools.append(button('新窗口',() => window.open(href,'_blank','noopener,noreferrer')));
      if(raw)tools.append(button('下载 HTML',() => download(raw,(block.title || 'preview')+'.html','text/html;charset=utf-8',ctx.runId)));
      if(tools.childNodes.length)body.append(tools);
      body.append(htmlFrame(block,href,label));sourceNote(body,block);
    });
  }
  function renderHtml(block,ctx) {
    const {node,header}=card(block.title || 'HTML 隔离预览','html'),href=safePreview(block.preview_href || block.url,ctx.runId);
    const raw=String(block.html || block.content || '');
    if(!href&&!raw){node.append(el('p','当前没有可用的预览地址或 HTML 内容。','chat-inline-error'));return node;}
    header.append(button('打开 HTML',() => openHtmlPreview(block,ctx)));
    return node;
  }
  function renderMedia(block) {
    const kind=block.type || 'file',href=safeUrl(block.preview_href || block.url || block.download_href,{image:kind==='image'}),downloadHref=safeUrl(block.download_href || block.url || block.preview_href,{image:kind==='image'}),{node,header}=card(block.title || block.name || ({image:'图片',audio:'音频',video:'视频',file:'文件'}[kind] || '附件'),kind);
    if(!href){node.append(el('p','附件地址不可用。','chat-inline-error'));return node;}
    if(kind==='image'){const img=el('img',undefined,'chat-image');img.src=href;img.alt=block.alt || block.description || block.name || '对话图片';img.loading='lazy';img.referrerPolicy='no-referrer';img.addEventListener('error',() => {img.replaceWith(el('p','图片未能加载，可使用附件链接打开。','chat-inline-error'));},{once:true});node.append(img);}
    if(kind==='audio'||kind==='video'){const media=el(kind,undefined,'chat-media');media.controls=true;media.preload='metadata';media.src=href;if(kind==='video')media.playsInline=true;node.append(media);}
    const link=el('a',kind==='file'?'打开 / 下载文件':'打开原文件','chat-file-link');link.href=downloadHref || href;link.target='_blank';link.rel='noopener noreferrer';if(new URL(downloadHref || href).origin===location.origin)link.download=safeName(block.name || 'attachment');header.append(link);if(block.mime_type||block.size)node.append(el('p',[block.mime_type,block.size?formatBytes(block.size):''].filter(Boolean).join(' · '),'chat-block-note'));sourceNote(node,block);return node;
  }
  function renderEvidence(block,ctx) {
    const {node,header}=card(block.title || '来源与证据','evidence');if(block.evidence_id)node.append(el('code',block.evidence_id,'chat-evidence-id'));if(block.text || block.quote)node.append(el('blockquote',block.text || block.quote));if(block.stage)node.append(el('p','阶段：'+block.stage+(block.snapshot_id?' · 快照 '+block.snapshot_id:''),'chat-block-source'));
    if(block.stage)header.append(button('打开研究阶段',async() => {if(state.runId!==ctx.runId)return;const stage=block.stage,key=stage==='planning'||stage==='concept'?'planning':stage==='wave1'||stage==='selection'||/^(taxonomy_wave1|expectations_wave1|industrial_wave1|scoring_wave1|evidence_wave1)$/.test(stage)?'decision':stage==='wave2'||stage==='cleaning'||/wave2$|_w2_/.test(stage)?'deep':'sources';window.__workbenchJourneyNavigate?.(key);try {if(typeof selectStage==='function')await selectStage(stage);if(state.runId!==ctx.runId)return;const detail=document.getElementById('nodeDetail'),panel=document.getElementById('detailPanel');if(detail&&panel){detail.textContent=JSON.stringify(block,null,2);panel.classList.remove('hidden');panel.scrollIntoView({behavior:'smooth',block:'nearest'});}}catch(error){noteError(error);}}));
    const href=safeUrl(block.source_url);if(href){const a=el('a','原始来源 ↗','chat-file-link');a.href=href;a.target='_blank';a.rel='noopener noreferrer';header.append(a);}return node;
  }
  function renderAction(block) {const names={research_context:'读取研究背景',stage_result:'查看阶段结果',query_evidence:'核对评论证据',aggregate_evidence:'整理证据统计',research_action:'执行研究操作',publish_block:'生成分析内容',web_search:'检索公开资料',subagent:'子代理任务',subagent_fork:'启动子代理',subagent_control:'查看子代理进度'},key=String(block.action || block.name || '').split('__').pop(),node=el('details',undefined,'chat-tool-call'),summary=el('summary',undefined,'chat-tool-summary'),content=el('div',undefined,'chat-tool-content');node.dataset.working=String(activeStatus(block.status));summary.append(icon('plan'),el('span',block.title || names[key] || '处理研究资料','chat-tool-label'),el('span',STATUS[block.status] || block.status || '执行记录','chat-tool-status'));if(block.description)content.append(el('p',block.description));const value=block.result ?? block.output ?? block.arguments ?? block.input;if(value!==undefined)content.append(el('pre',typeof value==='string'?value:JSON.stringify(value,null,2)));node.append(summary,content);return node;}
  function renderBlock(block,ctx) {if(!block||typeof block!=='object')return el('p',String(block ?? ''));switch(block.type){case'chart':return renderChart(block,ctx);case'table':return renderTable(block,ctx);case'mermaid':return renderMermaid(block,ctx);case'html':return renderHtml(block,ctx);case'file':case'image':case'audio':case'video':return renderMedia(block);case'evidence':return renderEvidence(block,ctx);case'action':case'tool':return renderAction(block);case'markdown':case'text':{const node=el('div',undefined,'chat-markdown');renderMarkdown(node,block.content || block.text || '',ctx);return node;}default:{const {node}=card(block.title || '结构化结果','data');node.append(el('pre',JSON.stringify(block,null,2)));return node;}}}
  function renderMarkdown(parent,text,ctx) {
    disposeCharts(parent);parent.replaceChildren();
    if(!window.marked||!window.DOMPurify){parent.append(el('div',text,'chat-plain-text'));return;}
    try {
      const html=window.marked.parse(String(text),{gfm:true,breaks:true}),fragment=window.DOMPurify.sanitize(html,{RETURN_DOM_FRAGMENT:true,FORBID_TAGS:['script','style','iframe','object','embed','form','input','button','textarea','select','link','meta','svg'],FORBID_ATTR:['style','id','name']});parent.append(fragment);
      parent.querySelectorAll('a').forEach(a => {const href=safeUrl(a.getAttribute('href'));if(!href){a.removeAttribute('href');return;}a.href=href;a.target='_blank';a.rel='noopener noreferrer';});
      parent.querySelectorAll('img').forEach(img => {const href=safeUrl(img.getAttribute('src'),{image:true});if(!href){img.remove();return;}img.src=href;img.loading='lazy';img.referrerPolicy='no-referrer';});
      parent.querySelectorAll('pre > code').forEach(code => {const lang=(code.className.match(/language-([\w+-]+)/)?.[1] || '').toLowerCase(),source=code.textContent;
        if(['echarts','chart'].includes(lang)){try {code.parentElement.replaceWith(renderChart({type:'chart',option:JSON.parse(source)},ctx));}catch(error){code.parentElement.before(el('p','图表 JSON 需要调整：'+error.message,'chat-inline-error'));}return;}
        if(lang==='mermaid'){code.parentElement.replaceWith(renderMermaid({type:'mermaid',code:source},ctx));return;}
        if(['html-preview','preview-html'].includes(lang)){code.parentElement.replaceWith(renderHtml({type:'html',html:source},ctx));return;}
        const pre=code.parentElement;pre.classList.add('chat-code');const bar=el('div',undefined,'chat-code-bar');bar.append(el('span',lang || '文本'),button('复制',async() => {try {await navigator.clipboard.writeText(source);bar.lastChild.textContent='已复制';}catch {download(source,'code.'+(lang || 'txt'),'text/plain;charset=utf-8',ctx.runId);}}));pre.before(bar);if(lang==='html')bar.append(button('预览',()=>openHtmlPreview({type:'html',html:source},ctx,'HTML 隔离预览')));if(window.hljs){try{window.hljs.highlightElement(code);}catch{}}
      });
      parent.querySelectorAll('table').forEach(table => {const wrap=el('div',undefined,'chat-table-scroll');table.before(wrap);wrap.append(table);});
      if(window.renderMathInElement)window.renderMathInElement(parent,{throwOnError:false,trust:false,strict:'ignore',delimiters:[{left:'$$',right:'$$',display:true},{left:'\\[',right:'\\]',display:true},{left:'\\(',right:'\\)',display:false},{left:'$',right:'$',display:false}],ignoredTags:['script','noscript','style','textarea','pre','code']});
    }catch(error){parent.replaceChildren(el('div',text,'chat-plain-text'),el('p','格式化显示失败，已保留原文。','chat-inline-error'));}
  }
  function formatBytes(value) {const bytes=Number(value)||0;return bytes>=1048576?(bytes/1048576).toFixed(1)+' MB':bytes>=1024?(bytes/1024).toFixed(1)+' KB':bytes+' B';}
  function attachmentKind(item) {return /^image\//.test(item.mime_type || '')?'image':/^audio\//.test(item.mime_type || '')?'audio':/^video\//.test(item.mime_type || '')?'video':'file';}
  function messageError(value) {if(!value||typeof value!=='object'||Array.isArray(value))return null;return {code:typeof value.code==='string'?value.code.slice(0,100):'CHAT_RUNTIME_ERROR',message:typeof value.message==='string'&&value.message.trim()?value.message.slice(0,1500):'回答未完成，请查看执行记录。'};}
  function syncChildren(parent,children) {const wanted=new Set(children);for(const child of Array.from(parent.children))if(!wanted.has(child)){disposeCharts(child);child.remove();}children.forEach((child,index)=>{if(parent.children[index]!==child)parent.insertBefore(child,parent.children[index] || null);});}
  function messageKey(message) {return message.role+':'+(message.turn_id || message.id);}
  function renderMessage(message,ctx,existing) {
    const article=existing || el('article',undefined,'chat-message chat-message-'+(message.role==='user'?'user':message.role==='assistant'?'assistant':'system'));article.dataset.messageId=message.id;article.dataset.messageKey=messageKey(message);article.dataset.working=String(message.role==='assistant'&&activeStatus(message.status)&&Boolean(state.activeTurn)&&!state.activeTurn.resumable&&(message.turn_id===state.activeTurn.id||message.id===state.activeTurn.message_id));
    let view=messageViews.get(article);if(!view){view={head:el('div',undefined,'chat-message-head'),body:el('div',undefined,'chat-markdown'),blocks:el('div',undefined,'chat-message-blocks'),error:el('p',undefined,'chat-inline-error'),parts:new Map()};article.append(view.head,view.body,view.blocks,view.error);messageViews.set(article,view);}view.message=message;
    const headerSignature=JSON.stringify([message.role,message.created_at,message.status,Boolean(message.content),message.turn_id,state.deletingTurnId]);if(view.headerSignature!==headerSignature){view.head.replaceChildren(el('span',message.role==='user'?'你':message.role==='assistant'?'商品企划智能体':'执行记录','chat-message-role'));if(message.created_at){const date=new Date(message.created_at);if(!Number.isNaN(date.valueOf()))view.head.append(el('time',date.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})));}if(message.status&&message.status!=='completed')view.head.append(el('span',STATUS[message.status] || message.status,'chat-message-status'));if(message.content){const copy=button('',()=>navigator.clipboard?.writeText(String(view.message.content)).catch(()=>download(view.message.content,'message.md','text/markdown;charset=utf-8',ctx.runId)),'chat-copy-message');copy.append(icon('copy'));copy.setAttribute('aria-label','复制回答');copy.title='复制回答';view.head.append(copy);}const hasAssistant=message.turn_id&&state.messages.some(item=>item.role==='assistant'&&item.turn_id===message.turn_id),canDeleteTurn=message.turn_id&&(message.role==='assistant'||message.role==='user'&&!hasAssistant);if(canDeleteTurn){const deleting=state.deletingTurnId===message.turn_id,remove=button('',()=>void deleteTurn(message.turn_id),'chat-delete-turn'+(deleting?' is-deleting':''));remove.append(icon(deleting?'spinner':'trash'));remove.setAttribute('aria-label',deleting?'正在删除这一轮问答':'删除这一轮问答');remove.title=deleting?'正在删除这一轮问答':'删除这一轮问答';remove.disabled=deleting||Boolean(state.activeTurn);view.head.append(remove);}view.headerSignature=headerSignature;}
    const error=message.role==='assistant'?messageError(message.error):null;view.error.hidden=!error;view.error.textContent=error?error.message:'';
    const typing=!message.content&&!(message.blocks || []).length&&!error&&activeStatus(message.status),bodySignature=JSON.stringify([message.content || '',typing,richVersion]);if(view.bodySignature!==bodySignature){renderMarkdown(view.body,message.content || '',ctx);if(typing)view.body.append(el('span','正在思考…','chat-typing'));view.bodySignature=bodySignature;}
    const parts=[...(message.blocks || []).map((value,index)=>({key:'block:'+(value.id || index),value,media:false})),...(message.attachments || []).map((value,index)=>({key:'file:'+(value.id || index),value,media:true}))],next=new Map(),children=[];
    for(const part of parts){const signature=JSON.stringify(part.value),prior=view.parts.get(part.key);let record=prior;if(!prior||prior.signature!==signature){const block=part.value,node=part.media?renderMedia({...block,type:attachmentKind(block),url:block.download_href || block.preview_href || block.url}):renderBlock(block,ctx);if(prior?.node.tagName==='DETAILS'&&prior.node.open&&node.tagName==='DETAILS')node.open=true;record={node,signature};}next.set(part.key,record);children.push(record.node);}syncChildren(view.blocks,children);view.parts=next;return article;
  }
  function nearBottom() {return !nodes.thread || nodes.thread.scrollHeight-nodes.thread.scrollTop-nodes.thread.clientHeight<140;}
  function observeThread() {if(!nodes.threadObserver)return;nodes.threadObserver.disconnect();nodes.threadObserver.observe(nodes.thread);for(const child of nodes.thread.children)nodes.threadObserver.observe(child);}
  function renderMessages(force = false) {
    clearTimeout(renderTimer);renderTimer=null;const bottom=force || followBottom || nearBottom(),scrollTop=nodes.thread.scrollTop;followBottom=bottom;if(threadFrame)cancelAnimationFrame(threadFrame);threadFrame=null;
    if(!state.messages.length){
      let empty=nodes.thread.querySelector('.chat-empty');if(!empty){empty=el('div',undefined,'chat-empty');empty.append(el('h3','从这里，继续你的研究'),el('p','梳理证据、比较选择，或者一起推敲下一个产品方向。','chat-muted'));}syncChildren(nodes.thread,[empty]);
    }
    else {const existing=new Map(Array.from(nodes.thread.children).filter(item=>item.dataset.messageKey).map(item=>[item.dataset.messageKey,item]));syncChildren(nodes.thread,state.messages.map(message=>renderMessage(message,context(),existing.get(messageKey(message)))));}
    observeThread();if(bottom)threadFrame=requestAnimationFrame(() => {threadFrame=null;nodes.thread.scrollTop=state.messages.length?nodes.thread.scrollHeight:0;});else nodes.thread.scrollTop=scrollTop;renderStatus();
  }
  function scheduleMessages() {if(!renderTimer)renderTimer=setTimeout(() => {renderTimer=null;renderMessages();},90);}
  function renderConversations() {
    nodes.conversations.replaceChildren();for(const item of state.conversations){const row=el('div',undefined,'chat-conversation-row');row.dataset.conversationRow=item.id;const entry=button('',() => selectConversation(item.id),'chat-conversation'+(state.conversationId===item.id?' is-current':''));entry.dataset.conversationId=item.id;entry.append(el('span',item.title || '新对话'),el('small',item.updated_at?new Date(item.updated_at).toLocaleDateString('zh-CN'):'本次研究'));const deleting=state.deletingConversationId===item.id,remove=button('',()=>void deleteConversation(item.id),'chat-delete-conversation'+(deleting?' is-deleting':''));remove.append(icon(deleting?'spinner':'trash'));remove.setAttribute('aria-label',deleting?'正在删除对话':'删除对话：'+(item.title || '新对话'));remove.title=deleting?'正在删除对话':'删除整个对话';remove.disabled=Boolean(item.active_turn_id)||deleting;row.append(entry,remove);nodes.conversations.append(row);}if(!state.conversations.length)nodes.conversations.append(el('p','对话会保存在本研究中。','chat-muted'));
  }
  function syncActivity() {
    const busy=Boolean(state.sending)||(Boolean(state.activeTurn)&&activeStatus(state.activeTurn.status)&&!state.activeTurn.resumable),current=state.conversations.find(item=>item.id===state.conversationId);if(current&&!state.loading)current.active_turn_id=busy?(state.activeTurn?.id || 'pending'):null;
    for(const entry of nodes.conversations.querySelectorAll('[data-conversation-id]')){const item=state.conversations.find(row=>row.id===entry.dataset.conversationId),working=entry.dataset.conversationId===state.conversationId?busy:Boolean(item?.active_turn_id);entry.dataset.working=String(working);entry.setAttribute('aria-busy',String(working));const remove=entry.parentElement.querySelector('.chat-delete-conversation');if(remove)remove.disabled=working||state.deletingConversationId===item?.id;}
    const workingConversationIds=[...new Set([...state.conversations.filter(item=>Boolean(item.active_turn_id)).map(item=>item.id),...(busy?[state.conversationId || '__draft__']:[])])];
    const latest=state.messages.at(-1),assistant=latest?.role==='assistant'?latest:null;
    const terminal=String(state.activeTurn?.status || assistant?.status || '').toLowerCase();
    const failed=Boolean(state.error || assistant?.error)||['failed','error','errored','interrupted'].includes(terminal);
    const navState=workingConversationIds.length?'working':failed?'error':!state.activeTurn&&['completed','succeeded'].includes(terminal)?'completed':'idle';
    const detail={runId:state.runId,conversationId:state.conversationId,busy:workingConversationIds.length>0,status:workingConversationIds.length?(busy?state.activeTurn?.status || 'running':'running'):'idle',navState,workingConversationIds,error:navState==='error'?(state.error || assistant?.error || ''):''},signature=JSON.stringify(detail);if(signature!==activitySignature){activitySignature=signature;window.dispatchEvent(new CustomEvent('workbench:chat-activity',{detail}));}
  }
  let activityChecking = false;
  async function refreshBackgroundActivity() {if(activityChecking||!state.runId||!state.conversations.some(item=>item.id!==state.conversationId&&item.active_turn_id))return;const ctx=context();activityChecking=true;try{const result=await request(prefix(ctx.runId)+'/conversations');if(!sameContext(state,ctx))return;for(const update of result.conversations || []){const item=state.conversations.find(row=>row.id===update.id);if(item&&item.id!==state.conversationId)Object.assign(item,update);}syncActivity();}catch{}finally{activityChecking=false;}}
  function renderAttachments() {
    nodes.attachments.replaceChildren();for(const item of state.attachments){const tag=el('div',undefined,'chat-attachment-chip');tag.append(el('span',item.name+' · '+formatBytes(item.size)),button('×',() => {state.attachments=state.attachments.filter(row => row.id!==item.id);renderAttachments();updateComposer();}));nodes.attachments.append(tag);}if(state.uploading)nodes.attachments.append(el('span','正在上传 '+state.uploading+' 个附件…','chat-muted'));
  }
  function renderStatus() {
    if(!nodes.root)return;
    const run=state.run;
    const project=document.getElementById('project')?.selectedOptions[0];
    const projectName=run&&project?.value===String(run.project_id)?project.textContent.trim():'';
    const subject=run?.selected||run?.category||'';
    nodes.context.textContent=projectName&&subject&&!projectName.includes(subject)?`${projectName} / ${subject}`:projectName||subject;
    nodes.context.title=nodes.context.textContent;
    nodes.emptyRun.hidden=Boolean(run);nodes.workspace.hidden=false;nodes.thread.hidden=!run;nodes.composer.hidden=!run;
    nodes.error.hidden=!state.error;nodes.error.textContent=state.error;
    nodes.activity.textContent=state.activeTurn?(STATUS[state.activeTurn.status] || '正在执行'):state.loading?'读取会话中':state.uploading?'附件上传中':'自动保存';nodes.activity.dataset.busy=String(Boolean(state.activeTurn)||state.loading);
    nodes.suggestions.hidden=!run||Boolean(state.messages.length);nodes.root.dataset.empty=String(!state.messages.length);
    nodes.newConversation.disabled=!run||state.loading||state.sending||state.permissionSaving||Boolean(state.uploading);nodes.refresh.disabled=!run||state.loading||state.permissionSaving;nodes.export.disabled=!state.messages.length;nodes.stop.hidden=!state.activeTurn;nodes.reconnect.hidden=!state.activeTurn?.resumable;syncActivity();renderPermission();updateComposer();
  }
  function updateComposer() {if(!nodes.input)return;const busy=Boolean(state.activeTurn)||state.sending||state.loading||state.permissionSaving||Boolean(state.deletingTurnId)||Boolean(state.uploading);nodes.send.disabled=!state.runId||busy||(!nodes.input.value.trim()&&!state.attachments.length);nodes.input.disabled=!state.runId;nodes.attach.disabled=!state.runId||state.sending||Boolean(state.activeTurn);nodes.input.style.height='auto';nodes.input.style.height=Math.min(nodes.input.scrollHeight || 46,180)+'px';}
  function setPermissionOpen(open) {if(!nodes.permissionMenu)return;if(open){const box=nodes.permissionToggle.getBoundingClientRect(),width=Math.min(310,innerWidth-24);nodes.permissionMenu.style.width=width+'px';nodes.permissionMenu.style.left=Math.max(12,Math.min(box.left,innerWidth-width-12))+'px';nodes.permissionMenu.style.bottom=Math.max(12,innerHeight-box.top+10)+'px';}nodes.permissionToggle.setAttribute('aria-expanded',String(open));animateVisibility(nodes.permissionMenu,open);}
  function renderPermission() {
    if(nodes.permissionToggle&&state.capabilities?.runtime?.mode==='model'){
      nodes.permissionLabel.textContent='仅分析';
      nodes.permissionToggle.disabled=true;
      nodes.permissionToggle.title='当前问答根据已完成的研究证据回答';
      setPermissionOpen(false);
      return;
    }
    if(!nodes.permissionToggle)return;const mode=PERMISSION_MODES.find(item=>item.value===state.permissionMode)||PERMISSION_MODES[1];nodes.permissionLabel.textContent=state.permissionSaving?'保存权限…':mode.label;const supported=Array.isArray(state.capabilities?.permission_modes)&&state.capabilities.permission_modes.length>0;nodes.permissionToggle.disabled=!state.runId||!supported||state.permissionSaving||state.loading||state.sending||Boolean(state.activeTurn);nodes.permissionToggle.title=supported?mode.description:'权限配置暂未就绪';for(const entry of nodes.permissionMenu.querySelectorAll('[data-permission-mode]'))entry.setAttribute('aria-checked',String(entry.dataset.permissionMode===state.permissionMode));if(nodes.permissionToggle.disabled)setPermissionOpen(false);
  }
  async function changePermission(mode) {
    if(!PERMISSION_MODES.some(item=>item.value===mode)||nodes.permissionToggle.disabled)return;setPermissionOpen(false);if(mode===state.permissionMode)return;if(!state.conversationId){state.permissionMode=mode;renderStatus();return;}const ctx=context();state.permissionSaving=true;state.error='';renderStatus();
    try{const result=await request(prefix(ctx.runId)+'/conversations/'+encodeURIComponent(ctx.conversationId)+'/permissions',{method:'PATCH',body:JSON.stringify({permission_mode:mode})});if(!sameContext(state,ctx))return;const updated=result.conversation || result;state.permissionMode=updated.permission_mode || mode;const item=state.conversations.find(row=>row.id===ctx.conversationId);if(item)Object.assign(item,updated);}catch(error){if(sameContext(state,ctx))noteError(error);}finally{if(sameContext(state,ctx)){state.permissionSaving=false;renderStatus();}}
  }
  async function loadCapabilities(ctx) {try{const result=await request(prefix(ctx.runId)+'/capabilities');if(!sameContext(state,ctx))return;state.capabilities=result.capabilities || result;renderStatus();}catch(error){if(sameContext(state,ctx)){nodes.permissionToggle.title='权限配置暂未读取：'+error.message;renderStatus();}}}
  function buildSuggestions() {const suggestions=el('div',undefined,'chat-suggestions');for(const [name,title,text] of [['summary','总结研究','总结当前结果，并列出还缺少的证据'],['compare','比较证据','比较主要痛点和样本来源，并注明实际证据'],['plan','优化','根据当前研究的证据提出优化建议，并列出需要验证的内容']]){const entry=button('',()=>{nodes.input.value=text;nodes.input.focus();updateComposer();});entry.append(icon(name),el('span',title));suggestions.append(entry);}return suggestions;}
  function buildPermissionPicker() {
    const picker=el('div',undefined,'chat-permission-picker');nodes.permissionPicker=picker;nodes.permissionToggle=button('',()=>setPermissionOpen(nodes.permissionToggle.getAttribute('aria-expanded')!=='true'),'chat-permission-toggle');nodes.permissionLabel=el('span','研究执行');nodes.permissionToggle.append(icon('plan'),nodes.permissionLabel,el('span','⌄','chat-permission-caret'));nodes.permissionToggle.setAttribute('aria-label','执行权限');nodes.permissionToggle.setAttribute('aria-haspopup','menu');nodes.permissionToggle.setAttribute('aria-expanded','false');nodes.permissionToggle.setAttribute('aria-controls','chat-permission-menu');
    nodes.permissionMenu=el('div',undefined,'chat-permission-menu');nodes.permissionMenu.id='chat-permission-menu';nodes.permissionMenu.hidden=true;nodes.permissionMenu.setAttribute('role','menu');nodes.permissionMenu.setAttribute('aria-label','执行权限');nodes.permissionMenu.append(el('p','执行权限','chat-permission-heading'));
    for(const mode of PERMISSION_MODES){const entry=button('',()=>void changePermission(mode.value),'chat-permission-option');entry.dataset.permissionMode=mode.value;entry.setAttribute('role','menuitemradio');entry.setAttribute('aria-checked',String(mode.value===state.permissionMode));const copy=el('span');copy.append(el('strong',mode.label),el('small',mode.description));entry.append(copy,el('span','✓','chat-permission-check'));nodes.permissionMenu.append(entry);}
    picker.append(nodes.permissionToggle);nodes.root.append(nodes.permissionMenu);for(const target of [picker,nodes.permissionMenu])target.addEventListener('keydown',event=>{const options=Array.from(nodes.permissionMenu.querySelectorAll('[role=menuitemradio]'));if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){event.preventDefault();setPermissionOpen(true);const current=options.indexOf(document.activeElement),next=event.key==='Home'?0:event.key==='End'?options.length-1:event.key==='ArrowDown'?(current+1)%options.length:(current-1+options.length)%options.length;options[next].focus();}else if(event.key==='Tab')setPermissionOpen(false);});return picker;
  }
  async function loadConversations({select = true} = {}) {
    if(!state.runId)return;const ctx=context();state.loading=true;renderStatus();
    try{const result=await request(prefix(ctx.runId)+'/conversations');if(!sameContext(state,ctx))return;state.conversations=result.conversations || [];state.loaded=true;renderConversations();if(select&&!state.conversationId&&state.conversations.length)await selectConversation(state.conversations[0].id);}
    catch(error){if(sameContext(state,ctx))noteError(error);}finally{if(sameContext(state,ctx)){state.loading=false;renderStatus();}}
  }
  async function createConversation() {
    if(!state.runId)return null;state.controller?.abort();state.controller=null;const ctx=context();state.loading=true;state.error='';renderStatus();try{const result=await request(prefix(ctx.runId)+'/conversations',{method:'POST',body:JSON.stringify({permission_mode:state.permissionMode})});if(!sameContext(state,ctx))return null;const item=result.conversation || result;state.permissionMode=item.permission_mode || state.permissionMode;state.conversations.unshift(item);state.conversationId=item.id;state.loadedConversation=item.id;state.messages=[];state.activeTurn=null;state.attachments=[];nodes.input.value='';setHistoryOpen(false);renderConversations();renderMessages(true);return item.id;}catch(error){if(sameContext(state,ctx))noteError(error);return null;}finally{if(state.runId===ctx.runId&&state.epoch===ctx.epoch){state.loading=false;renderStatus();}}}
  async function deleteConversation(id) {
    const item=state.conversations.find(row=>row.id===id);if(!item||state.deletingConversationId||item.active_turn_id)return;
    if(id===state.conversationId&&state.activeTurn&&activeStatus(state.activeTurn.status)&&!state.activeTurn.resumable)return;
    if(!window.confirm('删除“'+(item.title || '新对话')+'”及其聊天记录？此操作无法撤销。'))return;
    const ctx=context();state.deletingConversationId=id;state.error='';renderConversations();renderStatus();
    try {
      await request(prefix(ctx.runId)+'/conversations/'+encodeURIComponent(id),{method:'DELETE'});
      if(state.runId!==ctx.runId||state.epoch!==ctx.epoch)return;
      state.conversations=state.conversations.filter(row=>row.id!==id);
      if(state.conversationId===id){state.controller?.abort();state.historyController?.abort();state.controller=null;state.historyController=null;state.conversationId=null;state.loadedConversation=null;state.messages=[];state.activeTurn=null;state.lastSequence=0;state.attachments=[];state.uploading=0;nodes.input.value='';renderAttachments();}
      state.loaded=true;state.error='';renderConversations();renderMessages(true);
      if(state.conversationId===null&&state.conversations.length)await selectConversation(state.conversations[0].id);
      if(state.active&&state.conversations.length===0)nodes.input.focus();
    } catch(error) {
      if(state.runId===ctx.runId&&state.epoch===ctx.epoch)noteError(error);
    } finally {
      if(state.runId===ctx.runId&&state.epoch===ctx.epoch&&state.deletingConversationId===id){state.deletingConversationId=null;renderConversations();renderStatus();}
    }
  }
  async function deleteTurn(turnId) {
    if(!state.conversationId||state.deletingTurnId||state.activeTurn)return;
    if(!window.confirm('删除这一轮问答记录？之后的对话将基于剩余记录继续。'))return;
    const ctx=context();state.deletingTurnId=turnId;state.error='';renderMessages();renderStatus();
    try {
      await request(prefix(ctx.runId)+'/conversations/'+encodeURIComponent(ctx.conversationId)+'/turns/'+encodeURIComponent(turnId),{method:'DELETE'});
      if(!sameContext(state,ctx))return;
      state.messages=state.messages.filter(message=>message.turn_id!==turnId);state.lastSequence=0;state.error='';renderConversations();renderMessages(true);
    } catch(error) {
      if(sameContext(state,ctx))noteError(error);
    } finally {
      if(sameContext(state,ctx)){state.deletingTurnId=null;renderMessages();renderStatus();}
    }
  }
  async function selectConversation(id) {
    setHistoryOpen(false);if(state.conversationId===id&&state.loadedConversation===id)return;state.deletingTurnId=null;state.controller?.abort();state.controller=null;state.historyController?.abort();state.conversationId=id;state.permissionMode=state.conversations.find(item=>item.id===id)?.permission_mode || 'research_full';state.permissionSaving=false;setPermissionOpen(false);state.loadedConversation=null;state.messages=[];state.activeTurn=null;state.attachments=[];state.uploading=0;nodes.input.value='';state.error='';renderAttachments();renderConversations();renderMessages();await loadHistory();
  }
  async function loadHistory() {
    if(!state.runId||!state.conversationId)return;const ctx=context(),controller=new AbortController();state.controller?.abort();state.controller=null;state.historyController?.abort();state.historyController=controller;state.loading=true;renderStatus();
    try{const result=await request(prefix(ctx.runId)+'/conversations/'+encodeURIComponent(ctx.conversationId),{signal:controller.signal});if(!sameContext(state,ctx))return;state.permissionMode=result.conversation?.permission_mode || 'research_full';state.messages=result.messages || [];state.loadedConversation=ctx.conversationId;state.activeTurn=result.active_turn&&activeStatus(result.active_turn.status)?result.active_turn:null;state.lastSequence=Number(result.active_turn?.last_sequence ?? result.active_turn?.last_event_sequence ?? result.last_sequence) || 0;if(state.activeTurn&&!state.lastSequence){const replayed=state.messages.find(row=>row.role==='assistant'&&(row.turn_id===state.activeTurn.id||activeStatus(row.status)));if(replayed){replayed.turn_id=state.activeTurn.id;replayed.content='';replayed.blocks=[];}}renderMessages(true);if(state.activeTurn&&!state.controller)void streamTurn(state.activeTurn.id,state.activeTurn.events_href || null,ctx);}
    catch(error){if(error.name!=='AbortError'&&sameContext(state,ctx))noteError(error);}finally{if(sameContext(state,ctx)){state.loading=false;state.historyController=null;renderStatus();}}
  }
  function assistantForTurn(turnId) {let message=state.messages.find(row => row.role==='assistant'&&(row.turn_id===turnId||row.id===state.activeTurn?.message_id));if(!message){message={id:'assistant-'+turnId,turn_id:turnId,role:'assistant',content:'',blocks:[],status:'streaming',created_at:new Date().toISOString()};state.messages.push(message);}return message;}
  function consumeEvent(event,ctx,turnId) {
    if(!sameContext(state,ctx)||event.turn_id&&event.turn_id!==turnId)return false;
    const sequence=Number(event.sequence);if(Number.isFinite(sequence)&&sequence<=state.lastSequence)return false;if(Number.isFinite(sequence))state.lastSequence=sequence;
    const data=event.data || {},message=assistantForTurn(turnId);
    switch(event.type){
      case'status':state.activeTurn={...state.activeTurn,id:turnId,status:data.status || data.state || 'running'};if(data.message)nodes.activity.textContent=data.message;break;
      case'text_delta':message.content+=(data.text || data.delta || '');message.status='streaming';break;
      case'block':{const block=data.block || data;if(block.id){const i=message.blocks.findIndex(item => item.id===block.id);if(i>=0)message.blocks[i]=block;else message.blocks.push(block);}else message.blocks.push(block);break;}
      case'tool_start':message.blocks.push({type:'action',id:data.call_id || data.id || 'tool-'+sequence,action:data.action || data.tool || data.name,status:'running',arguments:data.arguments || data.input,description:data.description});break;
      case'tool_result':{const id=data.call_id || data.id,block=message.blocks.find(item => item.type==='action'&&item.id===id);const result={type:'action',id,action:data.action || data.tool || data.name || block?.action,status:data.status || (data.error?'failed':'completed'),result:data.result ?? data.output ?? data.error};if(block)Object.assign(block,result);else message.blocks.push(result);break;}
      case'done':message.status=data.status || 'completed';if(data.message_id)message.id=data.message_id;state.activeTurn=null;renderMessages();return true;
      case'error':message.error=messageError(data);break;
      default:return false;
    }
    scheduleMessages();renderStatus();return false;
  }
  async function streamTurn(turnId,eventsHref,ctx = context()) {
    if(!sameContext(state,ctx)||!turnId)return;state.controller?.abort();const controller=new AbortController();state.controller=controller;state.activeTurn={...state.activeTurn,id:turnId,status:state.activeTurn?.status || 'running',resumable:false};renderStatus();let finished=false;
    try {
      for(let attempt=0;attempt<3&&!finished;attempt++){
        const requested=eventsHref?safePreview(eventsHref,ctx.runId):null,url=new URL(requested || prefix(ctx.runId)+'/turns/'+encodeURIComponent(turnId)+'/events',location.origin);url.searchParams.set('after',String(state.lastSequence));
        const response=await fetch(url.href,{credentials:'same-origin',headers:{Accept:'application/x-ndjson'},signal:controller.signal});if(!response.ok)throw Error('接收回答失败（'+response.status+'）');if(!response.body)throw Error('当前浏览器无法读取流式回答。');const reader=response.body.getReader(),decoder=new TextDecoder();let buffer='';
        while(true){const {done,value}=await reader.read();if(!sameContext(state,ctx)||state.controller!==controller){await reader.cancel();return;}buffer+=decoder.decode(value || new Uint8Array(),{stream:!done});if(buffer.length>8000000)throw Error('单条流式消息过大。');const decoded=decodeLines(buffer,done);buffer=decoded.rest;for(const event of decoded.events){if(consumeEvent(event,ctx,turnId)){finished=true;break;}}if(finished){await reader.cancel();break;}if(done)break;}
        if(!finished&&attempt<2)await new Promise(resolve => setTimeout(resolve,350*(attempt+1)));
      }
      if(!finished&&sameContext(state,ctx)){state.activeTurn={...state.activeTurn,id:turnId,status:'interrupted',resumable:true};state.error='回答连接已中断。可恢复接收已有执行，不会重复发送问题。';}
    }catch(error){if(error.name!=='AbortError'&&sameContext(state,ctx)&&state.controller===controller){state.activeTurn={...state.activeTurn,id:turnId,status:'interrupted',resumable:true};noteError(error);}}
    finally{if(state.controller===controller){state.controller=null;if(sameContext(state,ctx)){renderMessages();if(finished){void loadHistory();void loadConversations({select:false});if(typeof loadRun==='function'&&window.__workbenchResearchContext?.()?.id===ctx.runId)Promise.resolve(loadRun(ctx.runId)).catch(error=>{if(sameContext(state,ctx))noteError(Error('回答已完成，研究状态暂未刷新：'+error.message));});window.__workbenchJourneySchedule?.();}}}}
  }
  async function send() {
    if(state.sending||state.activeTurn||state.loading||state.uploading||state.permissionSaving||state.deletingTurnId||!state.runId)return;const text=nodes.input.value.trim(),attachments=[...state.attachments];if(!text&&!attachments.length)return;
    if(!state.conversationId){const saved=text,savedAttachments=attachments;if(!await createConversation())return;nodes.input.value=saved;state.attachments=savedAttachments;}
    const ctx=context(),clientId=uuid();state.sending=true;state.error='';state.messages.push({id:clientId,client_message_id:clientId,role:'user',content:text,status:'submitted',created_at:new Date().toISOString(),attachments});renderMessages(true);
    try{const result=await request(prefix(ctx.runId)+'/conversations/'+encodeURIComponent(ctx.conversationId)+'/messages',{method:'POST',body:JSON.stringify({content:text,client_message_id:clientId,attachment_ids:attachments.map(item => item.id)})});if(!sameContext(state,ctx))return;const user=state.messages.find(item => item.id===clientId);if(user)user.status='completed';nodes.input.value='';state.attachments=[];renderAttachments();state.lastSequence=0;state.activeTurn={id:result.turn_id,status:result.status || 'queued',message_id:result.message_id};assistantForTurn(result.turn_id);renderMessages(true);void streamTurn(result.turn_id,result.events_href,ctx);}
    catch(error){if(sameContext(state,ctx)){const user=state.messages.find(item => item.id===clientId);if(user)user.status=error.status?'failed':'interrupted';state.error=error.status?error.message:'发送结果需要核对。请刷新本会话；系统不会自动重发。';renderMessages();if(!error.status)void loadHistory();}}
    finally{if(sameContext(state,ctx)){state.sending=false;renderStatus();}}
  }
  async function stop() {if(!state.activeTurn||!state.runId)return;const ctx=context(),turnId=state.activeTurn.id;nodes.stop.disabled=true;try{await request(prefix(ctx.runId)+'/turns/'+encodeURIComponent(turnId)+'/stop',{method:'POST',body:'{}'});if(!sameContext(state,ctx))return;state.controller?.abort();state.controller=null;state.activeTurn=null;await loadHistory();}catch(error){if(sameContext(state,ctx))noteError(error);}finally{nodes.stop.disabled=false;renderStatus();}}
  async function uploadFiles(files) {
    if(!state.runId||!files.length)return;const ctx=context();state.uploading+=files.length;state.error='';renderAttachments();renderStatus();
    for(const file of files){try{const maximum=Number(state.capabilities?.max_attachment_bytes || state.capabilities?.attachments?.max_bytes || 52428800);if(file.size>maximum)throw Error(file.name+' 超过附件大小限制（'+formatBytes(maximum)+'）。');const data=new FormData();data.append('file',file,file.name);const result=await request(prefix(ctx.runId)+'/attachments',{method:'POST',body:data});if(!sameContext(state,ctx))continue;const attachment=result.attachment || result;if(attachment.id)state.attachments.push(attachment);else throw Error('附件未返回保存编号。');}catch(error){if(sameContext(state,ctx))noteError(error);}finally{if(sameContext(state,ctx)){state.uploading=Math.max(0,state.uploading-1);renderAttachments();renderStatus();}}}
  }
  function syncRun(run) {
    const id=run?.id || null;if(state.runId!==id){state.controller?.abort();state.historyController?.abort();state.controller=null;state.historyController=null;state.epoch++;Object.assign(state,{runId:id,run,conversationId:null,conversations:[],messages:[],attachments:[],uploading:0,activeTurn:null,lastSequence:0,capabilities:null,permissionMode:'research_full',permissionSaving:false,deletingConversationId:null,deletingTurnId:null,loading:false,sending:false,loaded:false,loadedConversation:null,error:''});nodes.input.value='';setHistoryOpen(false);renderConversations();renderAttachments();renderMessages();if(state.active&&id){void activate();revealWorkspace();}}else {state.run=run;renderStatus();}
  }
  function setHistoryOpen(open) {nodes.root?.classList.toggle('chat-history-open',open);nodes.historyToggle?.setAttribute('aria-expanded',String(open));const sidebar=nodes.workspace?.querySelector('.chat-sidebar');if(sidebar)sidebar.inert=matchMedia('(max-width:760px)').matches&&!open;if(nodes.historyBackdrop)animateVisibility(nodes.historyBackdrop,open,'backdrop');}
  function fitWorkspace() {if(!state.active)return;const mobile=matchMedia('(max-width:760px)').matches,historyOpen=nodes.root?.classList.contains('chat-history-open');const sidebar=nodes.workspace?.querySelector('.chat-sidebar');if(sidebar)sidebar.inert=mobile&&!historyOpen;const nav=document.querySelector('.ui-top-navigation');if(nav)document.body.style.setProperty('--chat-top',Math.ceil(nav.getBoundingClientRect().bottom+18)+'px');}
  function revealWorkspace() {requestAnimationFrame(() => {if(state.active){fitWorkspace();window.scrollTo({top:0,behavior:'instant'});}});}
  async function activate() {if(!state.runId)return;if(activationPromise)return activationPromise;activationPromise=(async()=>{dependencies().then(()=>{if(state.active)renderMessages();}).catch(noteError);if(!state.loaded){const ctx=context();void loadCapabilities(ctx);await loadConversations();}else if(state.activeTurn?.resumable&&!state.controller)void streamTurn(state.activeTurn.id,null,context());for(const record of charts.values())record.chart.resize();})();try{await activationPromise;}finally{activationPromise=null;}}
  function exportConversation() {const runId=state.runId,text=state.messages.map(message => '## '+(message.role==='user'?'你':'商品企划智能体')+'\n\n'+(message.content || '')+(message.blocks?.length?'\n\n```json\n'+JSON.stringify(message.blocks,null,2)+'\n```':'')).join('\n\n---\n\n');download('# 研究对话\n\n任务：'+state.runId+'\n\n'+text,'研究对话-'+String(runId).slice(0,8)+'.md','text/markdown;charset=utf-8',runId);}
  function setup() {
    const pane=document.querySelector('[data-ui-journey-pane="discussion"]');if(!pane||document.getElementById('ui-research-chat'))return;
    const root=el('section',undefined,'research-chat');root.id='ui-research-chat';nodes.root=root;
    const heading=el('div',undefined,'chat-heading');heading.append(el('h2','结果问答'));nodes.context=el('p',undefined,'chat-context');heading.append(nodes.context);nodes.activity=el('span','多轮对话 · 自动保存','chat-activity');nodes.activity.setAttribute('role','status');
    nodes.emptyRun=el('div',undefined,'chat-no-run');nodes.emptyRun.append(el('h3','当前没有可用的研究上下文'),el('p','请先从研究记录打开一项研究，再开始对话。'));
    nodes.workspace=el('div',undefined,'chat-workspace');nodes.historyBackdrop=button('',() => {setHistoryOpen(false);nodes.historyToggle.focus();},'chat-history-backdrop');nodes.historyBackdrop.hidden=true;nodes.historyBackdrop.setAttribute('aria-label','关闭会话列表');const sidebar=el('aside',undefined,'chat-sidebar');sidebar.id='chat-conversation-sidebar';
    const sideHead=el('div',undefined,'chat-sidebar-head'),sideTitle=el('div',undefined,'chat-sidebar-title'),sideCopy=el('div');sideCopy.append(el('strong','对话'));sideTitle.append(sideCopy,button('收起',()=>{setHistoryOpen(false);nodes.historyToggle.focus();},'chat-history-close'));sideHead.append(sideTitle);nodes.newConversation=button('',createConversation,'chat-new-conversation');nodes.newConversation.append(icon('plus'),el('span','新对话'));sideHead.append(nodes.newConversation);nodes.conversations=el('div',undefined,'chat-conversations');sidebar.append(sideHead,nodes.conversations);
    const main=el('div',undefined,'chat-main'),toolbar=el('div',undefined,'chat-thread-toolbar');nodes.refresh=decorateButton(button('',async() => {state.error='';if(state.conversationId)await loadHistory();await loadConversations({select:!state.conversationId});}),'refresh','刷新会话');nodes.export=decorateButton(button('',exportConversation),'download','导出对话');toolbar.append(heading,nodes.activity,nodes.refresh,nodes.export);nodes.historyToggle=decorateButton(button('',() => setHistoryOpen(!root.classList.contains('chat-history-open')),'chat-history-toggle'),'history','会话列表');nodes.historyToggle.setAttribute('aria-expanded','false');nodes.historyToggle.setAttribute('aria-controls',sidebar.id);toolbar.prepend(nodes.historyToggle);main.append(toolbar);nodes.error=el('div',undefined,'chat-error');nodes.error.setAttribute('role','alert');main.append(nodes.error);nodes.thread=el('div',undefined,'chat-thread');nodes.thread.setAttribute('role','log');nodes.thread.setAttribute('aria-label','研究对话记录');nodes.thread.setAttribute('aria-live','polite');nodes.thread.addEventListener('scroll',() => {const top=nodes.thread.scrollTop;if(!threadFrame&&(!followBottom||top<lastThreadTop-1))followBottom=nearBottom();lastThreadTop=top;},{passive:true});if(typeof ResizeObserver==='function')nodes.threadObserver=new ResizeObserver(() => {if(followBottom)nodes.thread.scrollTop=state.messages.length?nodes.thread.scrollHeight:0;});main.append(nodes.thread);
    const composer=el('form',undefined,'chat-composer');composer.addEventListener('submit',event => {event.preventDefault();void send();});nodes.attachments=el('div',undefined,'chat-draft-attachments');nodes.input=el('textarea');nodes.input.rows=2;nodes.input.maxLength=100000;nodes.input.placeholder='向商品企划智能体提问…';nodes.input.setAttribute('aria-label','发送给商品企划智能体的消息');nodes.input.addEventListener('input',updateComposer);nodes.input.addEventListener('keydown',event => {if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();void send();}});
    const tools=el('div',undefined,'chat-composer-tools');nodes.file=el('input');nodes.file.type='file';nodes.file.multiple=true;nodes.file.hidden=true;nodes.file.addEventListener('change',() => {const files=Array.from(nodes.file.files || []);nodes.file.value='';void uploadFiles(files);});nodes.attach=button('',() => nodes.file.click(),'chat-attach');nodes.attach.append(icon('attach'),el('span','添加资料'));nodes.attach.setAttribute('aria-label','添加附件资料');const help=el('span','Enter 发送 · Shift + Enter 换行','chat-composer-help');const actions=el('div',undefined,'chat-composer-actions');nodes.stop=button('停止生成',stop,'chat-stop');nodes.reconnect=button('恢复接收',() => {state.error='';void streamTurn(state.activeTurn?.id,null,context());});nodes.send=el('button',undefined,'chat-send');nodes.send.append(icon('send'));nodes.send.type='submit';nodes.send.setAttribute('aria-label','发送消息');nodes.send.title='发送消息';actions.append(nodes.reconnect,nodes.stop,nodes.send);tools.append(nodes.attach,buildPermissionPicker(),help,actions,nodes.file);composer.append(nodes.attachments,nodes.input,tools);nodes.composer=composer;nodes.suggestions=buildSuggestions();const content=el('div',undefined,'chat-main-content');content.append(nodes.emptyRun,nodes.thread,composer,nodes.suggestions,el('p','基于当前研究与资料回答 · 重要结论请核对来源','chat-footer-note'));main.append(content);nodes.workspace.append(nodes.historyBackdrop,sidebar,main);root.append(nodes.workspace);pane.append(root);root.addEventListener('keydown',event => {if(event.key==='Escape'&&!nodes.permissionMenu.hidden){setPermissionOpen(false);nodes.permissionToggle.focus();}if(event.key==='Escape'&&root.classList.contains('chat-history-open')){setHistoryOpen(false);nodes.historyToggle.focus();}});
    main.addEventListener('dragover',event => {if(event.dataTransfer?.types.includes('Files')){event.preventDefault();root.classList.add('chat-dragging');}});main.addEventListener('dragleave',event => {if(!main.contains(event.relatedTarget))root.classList.remove('chat-dragging');});main.addEventListener('drop',event => {event.preventDefault();root.classList.remove('chat-dragging');if(event.dataTransfer?.files.length)void uploadFiles(Array.from(event.dataTransfer.files));});
    state.active=pane.dataset.active==='true';const current=() => typeof window.__workbenchResearchContext==='function'?window.__workbenchResearchContext():null;syncRun(current());
    window.addEventListener('workbench:research-context',event=>syncRun(event.detail?.run||null));window.addEventListener('workbench:journey',event=>{state.active=event.detail?.key==='discussion';if(state.active){syncRun(current());void activate();revealWorkspace();}else setHistoryOpen(false);});const projectSource=document.getElementById('project');if(projectSource)projectSource.addEventListener('change',()=>{if(state.run&&String(state.run.project_id)!==String(projectSource.value))syncRun(null);});document.addEventListener('click',event=>{if(!nodes.permissionMenu.hidden&&!nodes.permissionPicker.contains(event.target)&&!nodes.permissionMenu.contains(event.target))setPermissionOpen(false);});window.addEventListener('resize',()=>{setPermissionOpen(false);fitWorkspace();for(const record of charts.values())record.chart.resize();});const nav=document.querySelector('.ui-top-navigation');if(nav&&typeof ResizeObserver==='function'){nodes.layoutObserver=new ResizeObserver(fitWorkspace);nodes.layoutObserver.observe(nav);}nodes.activityTimer=setInterval(refreshBackgroundActivity,4000);window.addEventListener('pagehide',()=>{clearInterval(nodes.activityTimer);state.controller?.abort();state.historyController?.abort();nodes.threadObserver?.disconnect();nodes.layoutObserver?.disconnect();disposeCharts(root);});
    Object.assign(api,{renderBlock,renderMarkdown,dependencies,renderInto:(target,text,blocks = [],ctx = context()) => {disposeCharts(target);target.replaceChildren();const body=el('div',undefined,'chat-markdown');renderMarkdown(body,text,ctx);target.append(body);for(const block of blocks)target.append(renderBlock(block,ctx));},snapshot:() => ({runId:state.runId,conversationId:state.conversationId,messageCount:state.messages.length,attachmentCount:state.attachments.length,uploading:state.uploading,loading:state.loading,sending:state.sending,activeTurn:state.activeTurn,permissionMode:state.permissionMode,permissionSaving:state.permissionSaving,epoch:state.epoch}),syncRun,uploadFiles,send});
    renderStatus();if(state.active){void activate();revealWorkspace();}
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',setup,{once:true});else setup();
})();
