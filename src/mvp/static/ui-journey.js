/* Flow-first presentation. Existing controls, API handlers and run state remain authoritative. */
(() => {
  'use strict';
  if (document.documentElement.dataset.uiSurface !== 'research') return;
  const setup = () => {
    if (window.__workbenchJourneyNavigate) return;
    const byId = id => document.getElementById(id);
    const animateVisibility = (element, open) => {
      if (typeof window.__workbenchUiAnimateVisibility === 'function') return window.__workbenchUiAnimateVisibility(element,open);
      if (element) element.hidden = !open;
    };
    const main = document.querySelector('.layout > .main');
    if (!main || !byId('scopePanel') || !byId('result')) return;
    const node = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
    const getState = () => typeof state === 'undefined' ? null : state;
    let balancedSocialFile = '';
    let balancedSocialRequest = null;
    const ensureBalancedSocialComparison = run => {
      const file = run?.social_category_comparison?.file_id || '';
      if (!file) {
        if (balancedSocialFile) {
          balancedSocialFile = '';
          window.__workbenchBalancedSocialComparison = null;
          schedule();
        }
        return;
      }
      if (file === balancedSocialFile || balancedSocialRequest) return;
      balancedSocialFile = file;
      balancedSocialRequest = fetch('/api/v1/research/runs/' + encodeURIComponent(run.id) + '/artifacts/' + encodeURIComponent(file), {headers:{Accept:'application/json'}})
        .then(response => response.ok ? response.json() : Promise.reject(new Error('均衡评论样本读取失败')))
        .then(payload => {
          const source = payload?.data_source, comparison = payload?.comparison;
          if (source?.run_id !== run.id || source.wave !== 1 || source.synthetic !== false
            || source.projection_scope !== 'balanced_museum_social_sample' || !Array.isArray(comparison?.categories)) {
            throw new Error('均衡评论样本来源不一致');
          }
          window.__workbenchBalancedSocialComparison = comparison;
          schedule();
        })
        .catch(() => {})
        .finally(() => { balancedSocialRequest = null; });
    };
    const expandedCandidateRuns = new Set();
    window.__workbenchResearchContext = () => getState()?.run || null;
    const researchTrack = run => run?.settings?.research_track;
    const isProductResearch = run => researchTrack(run) === 'product';
    const displayProductName = run => String(
      (typeof run?.selected === 'string' ? run.selected : run?.selected?.name || run?.selected?.product_name) || run?.category || '当前单品'
    ).trim();
    const researchCopy = (run, copy) => (isProductResearch(run)||isCategoryResearch(run))
      ? copy.replace(/(?:第一|第二)波 · |(?:第一|第二)波/g, '').replaceAll('本波','本次')
      : copy;
    const isCategoryResearch = run => researchTrack(run) === 'category';
    const keys = ['brief','collection','decision','deep','planning','discussion','history','system','sources'];
    const primarySteps = ['brief','collection','deep','planning','discussion'];
    const navigationStages = {'collection-social':'collection','collection-commerce':'collection',decision:'decision',discussion:'discussion'};
    const labels = {brief:'新建研究',collection:'社交媒体数据抓取',commerce:'电商平台数据抓取',decision:'选品决策',deep:'单品深研',planning:'产品优化',discussion:'结果问答',history:'研究记录',system:'设置与执行',sources:'原始资料与补充输入'};
    const descriptions = {brief:'填写研究大类，再在这里确认细分范围，确认后启动采集。',collection:'',commerce:'',decision:'',deep:'围绕已选产品查看竞品、评论痛点、人群场景与价格区间。',planning:'根据研究结果查看产品概念、改进需求与验证计划。',history:'在当前项目中打开已有研究，查看研究范围、分析与交付资料。',system:'查看执行引擎、模型接口与平台能力。',sources:'按阶段下载原始资料、补充当前任务的输入，或查看执行记录。'};
    descriptions.discussion='围绕本次研究多轮讨论、分析附件、生成可视化，并调用研究工具继续推进。';
    const originalHeader = document.querySelector('body > header'); if (originalHeader) originalHeader.remove();
    const welcome = byId('welcome'); welcome.hidden = true; welcome.style.display = 'none';
    const projectContext = document.querySelector('.ui-project-nav-slot');
    if (!projectContext) return;
    projectContext.hidden = false;
    projectContext.classList.add('ui-project-context');
    const createCard = byId('createRun').closest('.card');
    const projectField = byId('project').closest('.field');
    projectField.querySelector('label')?.remove();
    byId('project').setAttribute('aria-label','切换研究项目');
    const projectSelect = byId('project');
    projectSelect.hidden = true;
    projectSelect.tabIndex = -1;
    projectSelect.setAttribute('aria-hidden','true');
    const createProjectDetails = byId('projectName').closest('details');
    createProjectDetails.id='ui-project-create-toggle';
    const createProjectSummary = createProjectDetails.querySelector('summary');
    createProjectSummary.textContent = '+';
    createProjectSummary.setAttribute('aria-label','新建项目');
    createProjectSummary.title = '新建项目';
    const createProjectMenu = createProjectDetails.querySelector('.row');
    const topNavigation = projectContext.closest('.ui-sidebar');
    const projectPicker = node('div',undefined,'ui-project-picker');
    const projectTrigger = node('button',undefined,'ui-project-trigger');
    const projectLabel = node('span');
    projectTrigger.type = 'button';
    projectTrigger.setAttribute('aria-label','切换研究项目');
    projectTrigger.setAttribute('aria-haspopup','listbox');
    projectTrigger.setAttribute('aria-expanded','false');
    projectTrigger.setAttribute('aria-controls','ui-project-list');
    projectTrigger.append(projectLabel);
    projectPicker.append(projectTrigger);
    projectField.append(projectPicker);
    const projectList = node('div',undefined,'ui-project-list');
    projectList.id = 'ui-project-list';
    projectList.setAttribute('role','listbox');
    projectList.setAttribute('aria-label','选择研究项目');
    projectList.hidden = true;
    const closeProjectPicker = restoreFocus => {
      animateVisibility(projectList,false);
      projectTrigger.setAttribute('aria-expanded','false');
      if (restoreFocus) projectTrigger.focus();
    };
    const focusSelectedProject = () => {
      const options = [...projectList.querySelectorAll('.ui-project-option:not(:disabled)')];
      focusProjectOption(options.find(option => option.getAttribute('aria-selected') === 'true') || options[0]);
    };
    const focusProjectOption = option => {
      if (!option) return;
      for (const item of projectList.querySelectorAll('.ui-project-option:not(:disabled)')) item.tabIndex = item === option ? 0 : -1;
      option.focus();
    };
    const syncProjectPicker = () => {
      const selected = [...projectSelect.options].find(option => String(option.value) === String(projectSelect.value));
      projectLabel.textContent = selected?.textContent || '加载项目中';
      projectTrigger.title = selected?.textContent || '切换研究项目';
      projectTrigger.setAttribute('aria-label',selected?.value ? '当前项目：'+selected.textContent+'，切换研究项目' : '切换研究项目');
      projectTrigger.disabled = projectSelect.disabled || ![...projectSelect.options].some(option => option.value && !option.disabled);
      projectList.replaceChildren();
      for (const option of projectSelect.options) {
        const item = node('button',option.textContent,'ui-project-option');
        item.type = 'button';
        item.setAttribute('role','option');
        item.setAttribute('aria-selected',String(option.selected));
        item.tabIndex = option.selected ? 0 : -1;
        item.disabled = option.disabled || !option.value;
        item.onclick = () => {
          if (item.disabled) return;
          projectSelect.value = option.value;
          projectSelect.dispatchEvent(new Event('change',{bubbles:true}));
          closeProjectPicker(true);
          syncProjectPicker();
        };
        projectList.append(item);
      }
    };
    projectTrigger.onclick = () => {
      const open = projectTrigger.getAttribute('aria-expanded') !== 'true';
      createProjectDetails.open = false;
      const taskMenu=document.getElementById('ui-run-nav-menu'),taskPanel=document.getElementById('ui-run-nav-panel');if(open&&taskMenu){taskMenu.open=false;animateVisibility(taskPanel,false);}
      animateVisibility(projectList,open);
      projectTrigger.setAttribute('aria-expanded',String(open));
      if (open) {
        projectList.scrollTop = 0;
        focusProjectOption(projectList.querySelector('.ui-project-option:not(:disabled)'));
      }
    };
    projectTrigger.addEventListener('keydown',event => {
      if (!['ArrowDown','ArrowUp'].includes(event.key)) return;
      event.preventDefault();
      animateVisibility(projectList,true);
      createProjectDetails.open=false;
      const taskMenu=document.getElementById('ui-run-nav-menu'),taskPanel=document.getElementById('ui-run-nav-panel');if(taskMenu){taskMenu.open=false;animateVisibility(taskPanel,false);}
      projectTrigger.setAttribute('aria-expanded','true');
      focusSelectedProject();
    });
    projectList.addEventListener('keydown',event => {
      if (event.key === 'Escape') { event.preventDefault(); closeProjectPicker(true); return; }
      if (!['ArrowDown','ArrowUp','Home','End'].includes(event.key)) return;
      event.preventDefault();
      const options = [...projectList.querySelectorAll('.ui-project-option:not(:disabled)')];
      if (!options.length) return;
      if (event.key === 'Home' || event.key === 'End') { focusProjectOption(options[event.key === 'Home' ? 0 : options.length - 1]); return; }
      const current = options.indexOf(document.activeElement);
      const direction = event.key === 'ArrowDown' ? 1 : -1;
      const next = current < 0 ? (direction === 1 ? 0 : options.length - 1) : (current + direction + options.length) % options.length;
      focusProjectOption(options[next]);
    });
    if (topNavigation) {
      if (createProjectMenu) {
        createProjectMenu.classList.add('ui-project-create-menu');
        createProjectMenu.hidden = true;
        document.body.append(createProjectMenu);
        createProjectDetails.addEventListener('toggle',() => {
          animateVisibility(createProjectMenu,createProjectDetails.open);
          if (createProjectDetails.open) { closeProjectPicker();const taskMenu=document.getElementById('ui-run-nav-menu'),taskPanel=document.getElementById('ui-run-nav-panel');if(taskMenu){taskMenu.open=false;animateVisibility(taskPanel,false);} }
        });
      }
      document.body.append(projectList);
    }
    syncProjectPicker();
    new MutationObserver(syncProjectPicker).observe(projectSelect,{childList:true,subtree:true,characterData:true});
    window.__workbenchProjectPickerSync = syncProjectPicker;
    document.addEventListener('pointerdown',event => {
      if (!projectPicker.contains(event.target) && !projectList.contains(event.target)) closeProjectPicker();
    });
    document.addEventListener('keydown',event => {
      if (event.key === 'Escape' && !projectList.hidden) closeProjectPicker(true);
    });
    const currentProduct = node('span',undefined,'ui-current-product');
    currentProduct.hidden = true;
    projectContext.append(projectField,createProjectDetails,currentProduct);
    const panesRoot=node('div');panesRoot.id='ui-journey-panes';
    const panes={};
    for(const key of keys){const pane=node('section',undefined,'ui-journey-pane');pane.dataset.uiJourneyPane=key;pane.dataset.active='false';pane.setAttribute('aria-label',labels[key]);const head=node('div',undefined,'ui-journey-head'),text=node('div'),title=node('h2',labels[key]);title.style.setProperty('font-size','16px','important');title.style.setProperty('font-weight','500','important');text.append(title,node('p',descriptions[key]));head.append(text);pane.append(head);panes[key]=pane;panesRoot.append(pane);}
    const reduceMotion=matchMedia('(prefers-reduced-motion: reduce)');
    const stepGuides={};
    for(const [index,key]of primarySteps.entries()){
      const guide=node('section',undefined,'ui-step-guide');guide.dataset.uiStepGuide=key;guide.setAttribute('aria-label',labels[key]+' 步骤引导');
      const copy=node('div',undefined,'ui-step-copy');const position=node('span','第 '+(index+1)+' 步，共 '+primarySteps.length+' 步','ui-step-position');const message=node('p',undefined,'ui-step-message');copy.append(position,message);
      const actions=node('div',undefined,'ui-step-actions');
      const previous=node('button',undefined,'ui-step-previous');previous.type='button';previous.dataset.uiGo=primarySteps[index-1]||'';previous.dataset.uiStepPrev='';previous.hidden=index===0;
      const next=node('button',undefined,'ui-step-next');next.type='button';next.dataset.uiStepNext=key;next.hidden=index===primarySteps.length-1;
      actions.append(previous,next);guide.append(copy,actions);panes[key].insertBefore(guide,panes[key].children[1]||null);stepGuides[key]={guide,position,message,previous,next};
    }
const runView=byId('runView'),summary=byId('runTitle').closest('.card');summary.classList.add('ui-run-summary');
    const stageDisclosure=node('details',undefined,'ui-stage-disclosure');stageDisclosure.append(node('summary','任务详情'),byId('runNotice'),byId('runMeta'),byId('stages'));summary.append(stageDisclosure);
    const operationDetails=node('details',undefined,'ui-run-actions');operationDetails.append(node('summary','任务操作'));
    const secondaryActions=node('div',undefined,'row');for(const id of ['resume','cancel','reload','retryComments'])secondaryActions.append(byId(id));operationDetails.append(secondaryActions);summary.querySelector('.row > .row').append(operationDetails);
    const startGrid=node('div',undefined,'ui-start-grid');createCard.classList.add('ui-brief-form');createCard.querySelector('h2').textContent='这次想研究什么？';
    byId('category').placeholder='例如 家居、文具、文创';
    const advanced=node('details',undefined,'ui-source-disclosure');advanced.append(node('summary','采集与分析设置'));
    for(const id of ['useLLM','commentTarget']){const control=byId(id);advanced.append(control.closest(id==='useLLM'?'.check':'.field'));}
    byId('createRun').before(advanced);byId('mode').value='live';
    byId('mode').dispatchEvent(new Event('change'));
    byId('createRun').textContent='继续 · 细化研究范围';
    const scopePanel=byId('scopePanel');scopePanel.querySelector('h2').textContent='确认本次研究范围';
    startGrid.append(createCard);
    const scopeSummary=node('div',undefined,'card');scopeSummary.id='ui-scope-summary';panes.brief.append(scopePanel,scopeSummary,startGrid);
    let setupRunId, collectionOrigin;
    const channelPlatforms={social:['douyin','xiaohongshu','bilibili','weibo'],commerce:['taobao','tmall','jd']};
    const rememberedChannelRuns=new Map();
    const channelRunSnapshots=new Map();
    const channelTrackByProject=new Map();
    let channelSwitchRevision=0,channelSwitchPending=false;
    const channelIdentity=(project,track,channel)=>`${project}:${track||''}:${channel}`;
    const rememberChannelRun=run=>{
      const channel=window.workbenchCollection.channelOfRun(run);
      if(run?.id&&channel){
        rememberedChannelRuns.set(channelIdentity(run.project_id,run.settings?.research_track,channel),run.id);
        channelRunSnapshots.set(run.id,run);
        channelTrackByProject.set(String(run.project_id),run.settings?.research_track||null);
      }
    };
    // A channel switch selects its own persisted research task. Background workers keep running.
    const activateCollectionChannel=async(channel,route,options)=>{
      const project=byId('project').value,currentRun=getState()?.run;
      const owner=window.workbenchCollection.channelOfRun(currentRun);
      if(!project||owner===channel||(currentRun&&!owner))return false;
      const revision=++channelSwitchRevision,track=currentRun?.settings?.research_track||channelTrackByProject.get(project);
      rememberChannelRun(currentRun);
      channelSwitchPending=true;
      try{
        const response=await fetch('/api/v1/research/runs?project_id='+encodeURIComponent(project),{headers:{Accept:'application/json'}});
        if(!response.ok)throw Error('读取独立采集任务失败，请重试。');
        const payload=await response.json(),rows=Array.isArray(payload)?payload:payload.runs||[];
        if(revision!==channelSwitchRevision||byId('project').value!==project)return true;
        const matching=rows.filter(row=>String(row.project_id)===project
          && window.workbenchCollection.channelOfRun(row)===channel
          && (row.research_track||row.settings?.research_track||null)===(track||null));
        for(const row of rows)channelRunSnapshots.set(row.id,{...channelRunSnapshots.get(row.id),...row});
        const remembered=rememberedChannelRuns.get(channelIdentity(project,track,channel));
        const selected=matching.find(row=>row.id===remembered)||matching[0];
        explicit=route;
        if(selected)await loadRun(selected.id);
        else {
          resetRunViewForProject();
          // Preserve the workspace anchor so reloading an empty module retains its project.
          const anchor=currentRun?.id||rememberedChannelRuns.get(channelIdentity(project,track,channel==='social'?'commerce':'social'));
          history.replaceState(null,'',location.pathname+(anchor?'?run='+encodeURIComponent(anchor):'')+'#journey-'+route);
        }
        if(revision!==channelSwitchRevision||byId('project').value!==project)return true;
        navigate(route,{...options,channelReady:true});
      }catch(error){if(revision===channelSwitchRevision&&byId('project').value===project)showError(error);}
      finally{if(revision===channelSwitchRevision)channelSwitchPending=false;}
      return true;
    };
    const runForNavigation=route=>{
      const currentRun=getState()?.run,channel=collectionChannel(route);
      if(!channel||currentRun&&!window.workbenchCollection.channelOfRun(currentRun))return currentRun;
      if(window.workbenchCollection.channelOfRun(currentRun)===channel)return currentRun;
      const project=byId('project').value,track=currentRun?.settings?.research_track||channelTrackByProject.get(project);
      return channelRunSnapshots.get(rememberedChannelRuns.get(channelIdentity(project,track,channel)))||null;
    };
    window.__workbenchCollectionCreateSettings=settings=>{
      const channel=collectionOrigin?.project===byId('project').value?collectionOrigin.channel:null;
      if(!channel)return settings;
      const platforms=(settings.platforms||[]).filter(platform=>channelPlatforms[channel].includes(platform));
      if(!platforms.length)throw Error('请至少选择一个'+(channel==='social'?'社交媒体':'电商')+'平台。');
      return {...settings,collection_channel:channel,platforms,include_existing:false,collect_ecommerce_reviews:false,
        survey_enabled:false,survey_enabled_wave2:false,
        ...(settings.collection_routes?{collection_routes:Object.fromEntries(Object.entries(settings.collection_routes).filter(([platform])=>platforms.includes(platform)))}:{})};
    };
    const openResearchSetup=({keyword,platforms,channel}={})=>{
      const run=getState()?.run;
      clearError();
      collectionOrigin=channel?{route:'collection-'+channel,project:byId('project').value,channel}:null;
      createCard.querySelector('h2').textContent=channel?(channel==='social'?'社交媒体采集 · 研究范围':'电商平台采集 · 研究范围'):'这次想研究什么？';
      scopePanel.querySelector('h2').textContent=channel?(channel==='social'?'确认社交媒体研究范围':'确认电商平台研究范围'):'确认本次研究范围';
      if(run?.category_scope?.status==='pending'&&(!channel||window.workbenchCollection.channelRun(run,channel))){
        navigate('brief');
        scopePanel.scrollIntoView({block:'start'});
        return;
      }
      setupRunId=run?.id;
      if(keyword){
        byId('category').value=keyword.slice(0,100);
        byId('mode').value='live';
        byId('mode').dispatchEvent(new Event('change'));
      }
      if(platforms){
        for(const input of byId('researchPlatforms').querySelectorAll('input')){
          input.checked=platforms.includes(input.value);
        }
      }
      for(const input of byId('researchPlatforms').querySelectorAll('input')){
        const allowed=!channel||channelPlatforms[channel].includes(input.value);
        input.disabled=!allowed;
        input.closest('label')?.toggleAttribute('hidden',!allowed);
      }
      startGrid.hidden=false;
      navigate('brief');
      byId('researchTrack').querySelector('input:checked')?.focus({preventScroll:true});
      startGrid.scrollIntoView({block:'start'});
    };
    const surveyHome=node('section',undefined,'ui-survey-card');surveyHome.dataset.uiSurveyHome='collection';surveyHome.dataset.uiSurveyWave='1';surveyHome.hidden=true;panes.collection.append(surveyHome);
    // React Bits SpotlightCard: position a radial gradient in the card's local coordinates.
    // https://github.com/DavidHDev/react-bits/blob/fefc5b05ca34a7475b38a977127441fbfad2f177/src/content/Components/SpotlightCard/SpotlightCard.jsx
    // React Bits license notice is included in ui-journey.css.
    const spotlightMotion = matchMedia('(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)');
    const makeChannels = () => {
      const grid = node('div', undefined, 'ui-channel-grid');
      const channels = [
        ['survey', '消费者问卷', '可选主动调研 · 开启后生成本次品类问卷，回收结果表后导入']
      ];
      for (const [key, title, description] of channels) {
        const card = node('article', undefined, 'ui-channel');
        card.dataset.uiChannel = key;
        card.append(node('strong', title), node('p', description),
          node('small', '尚无本波数据', 'ui-channel-state'));
        card.addEventListener('pointermove', event => {
          if (!spotlightMotion.matches || event.pointerType !== 'mouse') return;
          const rect = card.getBoundingClientRect();
          card.style.setProperty('--spotlight-x', (event.clientX - rect.left) + 'px');
          card.style.setProperty('--spotlight-y', (event.clientY - rect.top) + 'px');
        }, { passive: true });
        grid.append(card);
      }
      return grid;
    };
    panes.collection.append(makeChannels());
    const collectionHome=node('div');
    collectionHome.id='ui-collection-home';
    const archivedRoutes=node('details',undefined,'ui-source-disclosure wb-archived-routes');
    archivedRoutes.id='ui-archived-collection-routes';
    archivedRoutes.append(node('summary','本次任务采集方式'));
    archivedRoutes.hidden=true;
    collectionHome.append(archivedRoutes);
    panes.collection.append(collectionHome);
    const quickCollection=node('section');
    quickCollection.setAttribute('aria-label','社媒和电商抓取');
    panes.collection.querySelector('.ui-journey-head').after(quickCollection);
    const startWorkbenchCollection=({keyword,platforms,channel})=>{
      const run=window.workbenchCollection.channelRun(getState()?.run,channel);
      if(!window.workbenchCollection.canAppend(run)){
        openResearchSetup({keyword,platforms,channel});
        return;
      }
      return window.action(()=>submitRunAction('append-sampling',{wave:1,platforms,keywords:[keyword],
        comments_per_item:run.settings?.comments_per_item||30,items_per_keyword:run.settings?.items_per_keyword||30}));
    };
    const collectionWorkbench=window.workbenchCollection.mount(quickCollection,{
      getState,start:startWorkbenchCollection,openSetup:openResearchSetup,isActive:()=>active==='collection'
    });
    const progressPanels=['dispatchPanel','collectionProgressPanel','dataQualityPanel','resumeOptions'].map(byId);for(const panel of progressPanels)collectionHome.append(panel);
    const sampleOverview=node('section',undefined,'card');
    sampleOverview.id='ui-default-comment-sample';
    sampleOverview.hidden=true;
    const syncCollectionPresentation=channel=>{
      const key=channel==='commerce'?'commerce':'collection';
      const pane=panes.collection;
      const head=pane.querySelector(':scope > .ui-journey-head');
      head.querySelector('h2').textContent=labels[key];
      head.querySelector('p').textContent=descriptions[key];
      pane.setAttribute('aria-label',labels[key]);
    };
    const formatCollectionReviewDisclosures=()=>{
      for(const disclosure of byId('collectionProgress').querySelectorAll('.stage > details:not([data-ui-review-disclosure])')){
        const summary=disclosure.querySelector(':scope > summary');
        const rows=[...disclosure.children].filter(child=>child!==summary&&child.tagName==='DIV');
        if(!summary||!rows.length)continue;
        disclosure.dataset.uiReviewDisclosure='true';
        disclosure.classList.add('ui-review-disclosure');
        summary.textContent='查看文案、AI判定与采评论依据 · '+rows.length+'条';
        const list=node('div',undefined,'ui-review-record-list');
        rows.forEach((row,index)=>{
          const heading=row.querySelector(':scope > h3'),fields=[...row.querySelectorAll(':scope > p')];
          if(!heading||fields.length<5){list.append(row);return;}
          const headingText=heading.textContent.trim(),splitAt=headingText.lastIndexOf(' · ');
          const subject=splitAt<0?headingText:headingText.slice(0,splitAt),decision=splitAt<0?'待审核':headingText.slice(splitAt+3);
          const decisionKey=decision.toLowerCase(),decisionLabel=['relevant','related','approved','approved_for_comments','keep'].includes(decisionKey)?'相关':
            ['irrelevant','unrelated','rejected','off_topic','reject'].includes(decisionKey)?'不相关':decision;
          const title=/^\d{8,}$/.test(subject)?'审核记录 '+(index+1):subject||'审核记录 '+(index+1);
          const record=node('details',undefined,'ui-review-record'),recordSummary=node('summary',undefined,'ui-review-record-summary');
          recordSummary.append(node('span',title,'ui-review-record-title'),node('span',decisionLabel,'ui-review-decision'));
          heading.textContent='审核对象：'+(subject||'未提供')+' · 原始判定：'+decision;
          heading.className='ui-review-record-id';
          const body=node('div',undefined,'ui-review-record-body');body.append(heading,fields[0]);
          const fieldDisclosure=(label,field)=>{const details=node('details',undefined,'ui-review-field');details.append(node('summary',label),field);return details;};
          body.append(fieldDisclosure('查看 AI 判定理由',fields[2]),fieldDisclosure('查看文案全文',fields[1]),fieldDisclosure('查看范围关联原文与校验',fields[3]),fields[4]);
          record.append(recordSummary,body);list.append(record);
        });
        disclosure.append(list);
      }
    };
    const collectionProgressRoot=byId('collectionProgress');
    if(collectionProgressRoot)new MutationObserver(formatCollectionReviewDisclosures).observe(collectionProgressRoot,{childList:true,subtree:true});
    const decisionOverview=node('div');decisionOverview.id='ui-decision-overview';
    const decisionLead=node('section');decisionLead.id='ui-workbench-decision';decisionLead.setAttribute('aria-label','选品建议与依据');
    const confirmSection=byId('confirmSection');
    confirmSection.querySelector('h2').textContent='确认研究产品';
    confirmSection.querySelector('p').textContent='查看候选依据，选择并确认要继续研究的产品。';
    const decisionContent=node('div',undefined,'wb-commerce-decision');
    decisionContent.id='wb-commerce-decision';
    decisionContent.append(decisionLead,confirmSection,decisionOverview);
    panes.decision.append(decisionContent);
    collectionWorkbench.pages.social.append(sampleOverview,surveyHome);
     const deepOverview=node('div');deepOverview.id='ui-deep-overview';panes.deep.append(deepOverview);
     const surveyDeepHome=node('section',undefined,'ui-survey-card');surveyDeepHome.dataset.uiSurveyHome='deep';surveyDeepHome.dataset.uiSurveyWave='2';surveyDeepHome.hidden=true;deepOverview.after(surveyDeepHome);
    const deepDisclosure=(id,title)=>{const disclosure=node('details',undefined,'ui-source-disclosure ui-deep-disclosure'),heading=node('summary'),meta=node('small',undefined,'ui-disclosure-meta');disclosure.id=id;heading.append(node('span',title,'ui-disclosure-title'),meta);disclosure.append(heading);panes.deep.append(disclosure);return{disclosure,meta};};
    const progressDisclosure=deepDisclosure('ui-deep-progress','本波采集、清洗与执行进度'),deepProgress=progressDisclosure.disclosure;
    const selectionDisclosure=deepDisclosure('ui-selection-record','选品确认记录'),decisionRecord=selectionDisclosure.disclosure;decisionRecord.append(byId('selectionDecisionPanel'));
    const planningOverview=node('div');planningOverview.id='ui-planning-overview';panes.planning.append(planningOverview);
    const designHandoffHome=node('section',undefined,'card ui-design-handoff');designHandoffHome.id='ui-design-handoff';
    // Keep this form alive through unrelated polling renders, including unsaved edits.
    let designContext=null,designGeneration=0;
    const designLabels={culture_ip:'文化 IP',prototype_id:'文化素材编号',product:'商品类型',style:'设计风格',origin:'方向来源',stage:'来源阶段',source_stage:'来源阶段',source:'数据来源',title:'材料',name:'名称',label:'材料',value:'已取得内容',summary:'调研内容',description:'说明',decision:'设计决定',design_decision:'设计决定',requirement:'设计要求',design_requirement:'设计要求',input:'输入',output:'产出',action:'下一步',status:'状态',evidence_ids:'证据编号',evidence_id:'证据编号',evidence_refs:'证据引用',evidence:'证据',quote:'原文',evidence_quote:'原文',evidence_quotes:'原文',limitations:'限制说明',limitation:'限制说明',gap:'补充说明',gaps:'补充说明',validation:'验证动作',validation_action:'验证动作',validation_method:'验证方法',reason:'依据',note:'说明',target:'设计目标',research_value:'调研内容',research_input:'调研输入',research_basis:'调研依据',proposed_application:'拟定设计应用',claim_status:'结论状态',support_status:'支持状态',basis:'依据',references:'引用',source_url:'来源链接',url:'来源链接',license:'素材授权',credit:'署名',synthetic:'模拟数据',classification:'性质',suggestion:'设计建议',content:'内容'};
    const designStatus=value=>({completed:'已完成',confirmed:'已确认',ready:'已就绪',pending:'待处理',proposed:'待确认方案',draft:'方向草案',waiting_research:'等待调研材料',awaiting_review:'待真实评审',awaiting_confirmation:'待人工确认',awaiting_manufacturer:'待厂家反馈',awaiting_manual_refinement:'待人工精修',awaiting_production:'待生产交付',not_executed:'尚未执行',blocked:'等待上游材料',user_proposed:'用户预设方向',user_edited:'用户调整方向',unsupported:'缺少支持证据',unknown:'待核实',observed:'样本中可观察',hypothesis:'设计假设',HYPOTHESIS:'设计假设'}[String(value)]||String(value||'待处理'));
    Object.assign(designLabels,{observations:'已有调研材料',research_observation:'调研发现',statistics:'样本统计',original_quotes:'原文摘录',target_steps:'用于流程步骤',verification_status:'验证状态',support_status:'证据关联',ranking:'观察到的候选',recommendation:'原研究建议',selection_decision:'原选品决定',pain_ranking:'痛点观察',target_audience:'样本人群',price_bands:'价格观察区间',recommended_band:'原研究价格建议',concept:'原产品概念',caveats:'解释边界',rows:'材料记录',source_register:'来源台账',sample_size:'有效样本量',age_distribution:'年龄分布',occupation_distribution:'职业分布',premium_distribution:'溢价意愿分布',category_preferences:'品类偏好',sampling_limitations:'抽样限制',retained_count:'保留评论数',preview:'原文预览',count:'样本数',comment_count:'评论数',content_count:'去重内容数',denominator:'统计分母',share:'样本占比',category:'品类',pain:'痛点',dimension:'需求维度',desired_outcome:'消费者期望',need:'用户需求',original_text:'原文',text:'原文',platform:'平台',published_at:'发布时间',parent_title:'对应内容标题',context_relevance:'相关性',technical_requirement:'拟定技术要求'});
    const designTerms={available:'已有材料',missing:'尚缺材料',needs_confirmation:'待人工核对',needs_input:'等待补充',needs_direction:'等待选择方向',awaiting_user_direction:'等待用户选择方向',source_linked_observation:'已关联来源，待验证适用性',missing_evidence_reference:'尚缺可核对的证据编号',DESIGN_INPUT:'用户设计输入',RESEARCH_INPUT:'原研究材料',DESIGN_HYPOTHESIS:'待验证设计要求',research_snapshot:'已登记研究结果',wave1:'第一波研究',wave2:'第二波研究',survey:'第一波消费者问卷',survey_wave2:'第二波消费者问卷',cleaning_wave1:'第一波评论清洗',cleaning:'第二波评论清洗',expectations_wave1:'第一波消费者期望',expectations_wave2:'第二波消费者期望',industrial_wave1:'第一波工业流程对照',industrial_wave2:'第二波工业流程对照',planning:'企划与产品定义',direct:'直接相关',contextual:'结合上下文相关',douyin:'抖音',xiaohongshu:'小红书',bilibili:'哔哩哔哩',weibo:'微博',jd:'京东',taobao:'淘宝',tmall:'天猫'};
    Object.assign(designLabels,{observations:'已登记的调研记录',research_observation:'研究观察',statistics:'样本统计',original_quotes:'原文引文',source_kind:'来源性质',verification_status:'验证状态',RESEARCH_INPUT:'调研输入',DESIGN_HYPOTHESIS:'待验证设计要求',available:'可用',missing:'缺失',ranking:'原候选记录',recommendation:'原选品说明',selection_decision:'原选品决定',pain_ranking:'原痛点统计',target_audience:'样本人群',price_bands:'观察价格区间',recommended_band:'原价格建议',concept:'原产品概念',caveats:'解释限制',preview:'保留原文预览',retained_count:'保留原文数',preview_limit:'页面预览上限',source_register:'来源台账',rows:'完整记录',usage_note:'使用范围'});
    const productDesignTerms={
      wave1:'品类研究',wave2:'单品分析',
      survey:'品类消费者问卷',survey_wave2:'单品消费者问卷',
      cleaning_wave1:'品类评论清洗',cleaning:'单品评论清洗',
      expectations_wave1:'品类消费者期望',expectations_wave2:'单品消费者期望',
      industrial_wave1:'品类工业流程对照',industrial_wave2:'单品工业流程对照',
      '第一波品类观察与原选品依据':'品类观察与选品依据',
      '没有已完成的第一波结果；预设设计方向不等同于第一波优胜品类':'暂无已完成的品类调研材料。',
      '第二波痛点、样本人群与价格观察':'单品痛点、样本人群与价格观察',
      '第二波尚无已完成材料；不展示旧痛点或旧价格结论':'单品痛点与价格材料尚未生成。',
      '该波问卷尚无已完成的适用材料':'暂无适用的问卷材料。',
    };
    const designText=value=>{
      if(value===null||value===undefined||value==='')return'未提供';
      if(typeof value==='boolean')return value?'是':'否';
      if(Array.isArray(value))return value.map(designText).join('；')||'无';
      if(typeof value==='object')return Object.entries(value).filter(([key])=>!['id','type','source_kind','classification','preview_limit'].includes(key)).map(([key,item])=>(designLabels[key]?designLabels[key]+'：':'')+designText(item)).join('；');
      if(typeof value==='number')return String(value);
      const key=String(value);
      if(isProductResearch(getState()?.run)&&Object.hasOwn(productDesignTerms,key))return productDesignTerms[key];
      return designTerms[key]||designStatus(value);
    };
    const designPreview=(value,depth=0)=>{
      if(value===null||value===undefined||value==='')return'未提供';
      if(Array.isArray(value)){const shown=value.slice(0,4).map(item=>designPreview(item,depth+1));return shown.join('；')+(value.length>4?'；共 '+value.length+' 项，完整记录见下方来源记录':'');}
      if(typeof value==='object'){if(depth>2)return'详细材料见下方完整来源记录';return Object.entries(value).filter(([key,item])=>!['id','type','source_kind','classification','preview_limit'].includes(key)&&item!==null&&item!==undefined).slice(0,8).map(([key,item])=>(designLabels[key]?designLabels[key]+'：':'')+designPreview(item,depth+1)).join('；');}
      const text=designText(value);return text.length>650?text.slice(0,650)+'…（全文见来源记录）':text;
    };
    const designSourceKey=r=>JSON.stringify([r.id,r.design_direction||null,stages().filter(x=>['wave1','wave2','planning'].includes(x.stage)).map(x=>[x.stage,x.snapshot_id,x.status]),(r.stages||[]).filter(x=>['wave1','wave2','planning'].includes(x.key)).map(x=>[x.key,x.status])]);
    const currentDesign=entry=>designContext===entry&&entry.generation===designGeneration&&getState()?.run?.id===entry.runId;
    const designRows=(parent,title,items)=>{
      if(!Array.isArray(items)||!items.length)return;
      const details=node('details',undefined,'ui-design-materials');details.open=items.length<=3;details.append(node('summary',title+'（'+items.length+'）'));
      const list=node('div',undefined,'ui-design-material-list');
      for(const item of items){const row=node('article',undefined,'ui-design-material');
        if(typeof item!=='object'||!item){row.append(node('p',designText(item)));list.append(row);continue;}
        const heading=item.title||item.name||item.label||item.requirement||item.design_requirement||item.decision||item.design_decision;
        if(heading)row.append(node('h4',designText(heading)));
        for(const [key,value]of Object.entries(item)){
          if(value===null||value===undefined||value===''||['id','type','source_kind','classification'].includes(key)||key==='title'&&heading===value||key==='name'&&heading===value||key==='label'&&heading===value)continue;
          if(key==='observations'&&value&&typeof value==='object'){const content=node('details');content.append(node('summary','查看完整调研记录'),node('pre',designText(value)));row.append(content);continue;}
          if(key==='source_url'||key==='url'){try{const url=new URL(value);if(!['http:','https:'].includes(url.protocol))continue;const line=node('p'),link=node('a','查看来源');link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';line.append(node('strong',(designLabels[key]||key)+'：'),link);row.append(line);}catch{}continue;}
          if(!designLabels[key])continue;
          const line=node('p');line.append(node('strong',designLabels[key]+'：'),node('span',key==='target_steps'&&Array.isArray(value)?value.join('、'):designPreview(value)));row.append(line);
        }
        list.append(row);
      }
      details.append(list);parent.append(details);
    };
    const drawDesign=entry=>{
      if(!currentDesign(entry))return;
      const previousDraft=entry.draft,previousFocus=document.activeElement?.closest?.('#ui-design-handoff')?document.activeElement?.dataset?.uiDesignField:null;
      designHandoffHome.replaceChildren();designHandoffHome.setAttribute('aria-busy',String(entry.loading||entry.saving));
      const head=node('div',undefined,'ui-design-heading');head.append(node('h2','从调研材料到美工设计'),node('p','先确定设计方向，再用本次调研逐项对照，进入文化 IP、视觉方案、评审与交付流程。','subtle'));designHandoffHome.append(head);
      if(entry.error){const notice=node('div',undefined,'notice error');notice.setAttribute('role','alert');notice.append(node('span',entry.error));const retry=node('button','重新读取设计材料');retry.type='button';retry.disabled=entry.loading||entry.saving;retry.onclick=()=>void requestDesign(entry,true);notice.append(retry);designHandoffHome.append(notice);}
      if(!entry.brief){designHandoffHome.append(node('p',entry.loading?'正在整理本次研究的设计衔接材料……':'打开产品优化后读取设计衔接材料。','subtle'));return;}
      const brief=isProductResearch(getState()?.run)
        ? {...entry.brief,research_inputs:(entry.brief.research_inputs||[]).filter(material=>!/^survey(?:_|$)/.test(material?.source_stage||''))}
        : entry.brief;
      const direction=brief.direction||{};
      const provenance=node('p',undefined,'ui-design-provenance');provenance.append(node('strong',designStatus(direction.origin||'user_proposed')),node('span',' · '+(brief.synthetic?'模拟回测材料':'本次研究材料')+' · 调研结果保留原口径'));designHandoffHome.append(provenance);
      const form=node('form',undefined,'ui-design-direction');form.setAttribute('aria-label','设计方向');
      const draftNotice=node('p',entry.dirty?'方向尚未保存，保存后才能将新方向带入视觉设计。':'','subtle ui-design-draft');draftNotice.setAttribute('role','status');draftNotice.hidden=!entry.dirty;
      const controls={};
      for(const [key,label]of [['culture_ip','文化 IP'],['product','商品类型'],['style','设计风格']]){const field=node('label',undefined,'ui-design-field');field.append(node('span',label));const input=node('input');input.type='text';input.name=key;input.maxLength=120;input.required=true;input.dataset.uiDesignField=key;input.value=previousDraft?.[key]??direction[key]??'';input.disabled=entry.saving;input.addEventListener('input',()=>{entry.draft={...entry.draft,[key]:input.value};entry.dirty=true;draftNotice.hidden=false;draftNotice.textContent='方向尚未保存，保存后才能将新方向带入视觉设计。';});controls[key]=input;field.append(input);form.append(field);}
      if(!entry.draft)entry.draft=Object.fromEntries(Object.entries(controls).map(([key,input])=>[key,input.value]));
      const actions=node('div',undefined,'ui-design-actions'),save=node('button',entry.saving?'正在保存方向……':'保存方向并更新对照');save.type='submit';save.disabled=entry.saving||entry.loading;save.dataset.uiDesignSave='true';actions.append(save);
      const exportBrief=node('a','导出设计简报 JSON','review-link');
      exportBrief.href='/api/v1/integrations/design-briefs/'+encodeURIComponent(entry.runId);
      exportBrief.onclick=event=>{if(entry.dirty||entry.saving){event.preventDefault();draftNotice.hidden=false;save.focus();}};
      actions.append(exportBrief);
      if(direction.input_id){const rawWord=node('a','导出方向原始输入 Word','review-link');rawWord.href='/api/v1/research/runs/'+encodeURIComponent(entry.runId)+'/design-brief/raw-word';actions.append(rawWord);}
      form.append(actions,draftNotice);form.onsubmit=event=>{event.preventDefault();if(entry.loading||entry.saving||!currentDesign(entry))return;entry.draft=Object.fromEntries(Object.entries(controls).map(([key,input])=>[key,input.value.trim()]));void saveDesign(entry);};designHandoffHome.append(form);
      if(entry.saved){const success=node('p','方向已保存，调研与设计对照已更新。','ui-design-success');success.setAttribute('role','status');designHandoffHome.append(success);}
      if(brief.conflicts?.length){const conflicts=node('div',undefined,'ui-design-conflicts');conflicts.append(node('h3','需要校准的地方'));const list=node('ul');for(const conflict of brief.conflicts){const row=node('li');if(conflict&&typeof conflict==='object'){row.append(node('p',conflict.message||conflict.reason||conflict.description||'请核对设计方向与当前研究材料的适用关系。'));if(conflict.research_selected||conflict.design_product)row.append(node('p','原研究选品：'+designText(conflict.research_selected)+'；预设设计：'+designText(conflict.design_product)));if(conflict.status)row.append(node('p',designText(conflict.status),'ui-design-conflict-status'));}else row.append(node('p',designText(conflict)));list.append(row);}conflicts.append(list);designHandoffHome.append(conflicts);}
      designRows(designHandoffHome,'本次调研提供的设计材料',brief.research_inputs);
      designRows(designHandoffHome,'调研依据与设计要求对照',brief.evidence_mapping);
      if(!brief.research_inputs?.length&&!brief.evidence_mapping?.length)designHandoffHome.append(node('p','本次任务尚无可对照的调研证据。设计方向可先准备。','subtle'));
      if(Array.isArray(brief.workflow)&&brief.workflow.length){const workflow=node('div',undefined,'ui-design-workflow');workflow.append(node('h3','美工岗位工作流程'));
        for(const phase of brief.workflow){const section=node('section',undefined,'ui-design-phase'),heading=node('div',undefined,'ui-design-phase-heading');heading.append(node('h4',phase.title||phase.id||'设计阶段'),node('span',designStatus(phase.status),'ui-design-stage-status'));section.append(heading);const steps=node('ol',undefined,'ui-design-steps');
          for(const step of phase.steps||[]){const row=node('li');row.dataset.uiDesignStep=String(step.id||'');const top=node('div',undefined,'ui-design-step-title');top.append(node('strong',(step.id?step.id+' ':'')+(step.title||'设计步骤')),node('span',designStatus(step.status),'ui-design-stage-status'));row.append(top);for(const key of ['input','output','action'])if(step[key]){const line=node('p');line.append(node('strong',({input:'需要材料',output:'交付内容',action:'操作'}[key])+'：'),node('span',designText(step[key])));row.append(line);}steps.append(row);}section.append(steps);workflow.append(section);
        }designHandoffHome.append(workflow);
      }
      if(brief.image_prompt){const prompt=node('details',undefined,'ui-design-prompt');prompt.append(node('summary','查看传给视觉创作的设计提示词'),node('pre',brief.image_prompt));designHandoffHome.append(prompt);}
      const raw=node('details',undefined,'ui-design-json');raw.append(node('summary','查看完整设计材料与来源记录'),node('pre',JSON.stringify(brief,null,2)));designHandoffHome.append(raw);
      if(previousFocus)controls[previousFocus]?.focus({preventScroll:true});
    };
    const requestDesign=async(entry,explicit=false)=>{
      if(!currentDesign(entry)||entry.loading||entry.saving)return;
      entry.loading=true;entry.error='';entry.saved=false;const requestId=++entry.requestId,controller=new AbortController();entry.controller=controller;const timeout=setTimeout(()=>controller.abort(),30000);drawDesign(entry);
      try{const response=await fetch('/api/v1/research/runs/'+encodeURIComponent(entry.runId)+'/design-brief',{credentials:'same-origin',signal:controller.signal});const payload=await response.json().catch(()=>null);if(!response.ok)throw new Error(payload?.message||payload?.detail||'设计材料读取失败（HTTP '+response.status+'）。');if(!currentDesign(entry)||requestId!==entry.requestId)return;const brief=payload?.design_brief;if(!brief||brief.run_id!==entry.runId)throw new Error('设计材料未绑定当前研究，请重新读取。');entry.brief=brief;entry.loaded=true;if(!entry.dirty)entry.draft=null;
      }catch(cause){if(currentDesign(entry)&&requestId===entry.requestId)entry.error=cause?.name==='AbortError'?'设计材料读取超时，请重新读取。':readError(cause);
      }finally{clearTimeout(timeout);if(currentDesign(entry)&&requestId===entry.requestId){entry.loading=false;entry.controller=null;drawDesign(entry);}}
    };
    const saveDesign=async entry=>{
      if(!currentDesign(entry)||entry.loading||entry.saving)return;
      entry.saving=true;entry.saved=false;entry.error='';const direction=entry.brief?.direction||{},draft=entry.draft||{};
      const body={culture_ip:draft.culture_ip,product:draft.product,style:draft.style};
      if(body.culture_ip===direction.culture_ip&&direction.prototype_id)body.prototype_id=direction.prototype_id;
      if(body.product===direction.product&&direction.product_value)body.product_value=direction.product_value;
      if(body.style===direction.style&&direction.style_value)body.style_value=direction.style_value;
      const requestId=++entry.requestId,controller=new AbortController();entry.controller=controller;const timeout=setTimeout(()=>controller.abort(),30000);drawDesign(entry);
      try{const response=await fetch('/api/v1/research/runs/'+encodeURIComponent(entry.runId)+'/design-brief',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:controller.signal});const payload=await response.json().catch(()=>null);if(!response.ok)throw new Error(typeof payload?.detail==='string'?payload.detail:payload?.message||'设计方向保存失败（HTTP '+response.status+'）。');if(!currentDesign(entry)||requestId!==entry.requestId)return;const brief=payload?.design_brief;if(!brief||brief.run_id!==entry.runId)throw new Error('保存结果未绑定当前研究，请重新读取核对。');entry.brief=brief;entry.draft=null;entry.dirty=false;entry.saved=true;
      }catch(cause){if(currentDesign(entry)&&requestId===entry.requestId)entry.error=cause?.name==='AbortError'?'保存请求超时，结果可能已保存，请重新读取核对。':readError(cause);
      }finally{clearTimeout(timeout);if(currentDesign(entry)&&requestId===entry.requestId){entry.saving=false;entry.controller=null;drawDesign(entry);}}
    };
    const ensureDesign=r=>{
      const runId=r?.id||null;
      if(designContext?.runId!==runId){designContext?.controller?.abort();designGeneration++;designContext=runId?{runId,generation:designGeneration,requestId:0,sourceKey:designSourceKey(r),brief:null,draft:null,dirty:false,loading:false,saving:false,error:'',loaded:false,saved:false}:null;if(designContext)drawDesign(designContext);else designHandoffHome.replaceChildren();}
      const entry=designContext;if(!entry||active!=='planning')return;
      const next=designSourceKey(r);if(entry.sourceKey!==next){entry.controller?.abort();entry.requestId++;entry.sourceKey=next;entry.loading=false;entry.saving=false;entry.loaded=false;entry.error='';entry.brief=null;drawDesign(entry);}
      if(!entry.loaded&&!entry.loading&&!entry.saving&&!entry.error)void requestDesign(entry);
    };
    const resultHome=byId('result').closest('.card');resultHome.id='ui-result-home';resultHome.classList.add('ui-result-home');decisionContent.append(resultHome);
    const historicalResult=node('details',undefined,'ui-source-disclosure ui-research-history');
    const historicalLabel=node('summary','历史研究记录');
    historicalResult.append(historicalLabel);
    const runsCard=byId('runs').closest('.card');panes.history.append(runsCard);
    const engine=byId('engineStatus').closest('.card'),capabilities=byId('capabilities').closest('details');panes.system.append(engine,capabilities);
    for(const id of ['artifacts','uploadForm','events']){const card=byId(id).closest('.card'),disclosure=node('details',undefined,'ui-source-disclosure');disclosure.append(node('summary',card.querySelector('h2')?.textContent||'研究资料'),card);panes.sources.append(disclosure);}
    runView.replaceChildren(summary);
    document.querySelector('.layout > .side')?.remove();
    const collectorLink=node('a','打开抖音评论采集工具 ↗','review-link');collectorLink.href='/douyin-comments';const collectorTools=node('div',undefined,'ui-decision-tools');collectorTools.append(collectorLink);panes.sources.append(collectorTools); main.prepend(runView);main.append(panesRoot);
    // Keep the run banner separate from each step's content, without duplicating IDs.
    document.body.classList.add('ui-journey-ready');
    let active='brief',lastRun=null,lastGate=null,signature='',scheduled=false,requestedStage='',journeyNavigationRevision=0,journeyPaneAnimation=null,userNavigatedRunId=null;
const summarySnapshots=new Map(),summaryRequests=new Map(),stageAttempts=new Map(),summaryErrors=new Map(),stageErrors=new Map();
let summaryRunId=null,summaryEpoch=0;
const summaryGeneration=()=>{const id=getState()?.run?.id||null;if(id!==summaryRunId){summaryRunId=id;summaryEpoch+=1;for(const [key,token] of summaryRequests)if(token.epoch!==summaryEpoch)summaryRequests.delete(key);stageAttempts.clear();requestedStage='';}return summaryEpoch;};
const summaryIdentity=(runId,key,entry)=>runId+':'+key+':'+entry?.snapshot_id;
const sameSnapshot=(detail,entry)=>Boolean(detail&&entry&&detail.stage===entry.stage&&(detail.snapshot_id??null)===(entry.snapshot_id??null));
const currentSummaryContext=(runId,key,snapshot,epoch)=>{const generation=summaryGeneration(),s=getState(),entry=(s?.stageIndex||[]).find(x=>x.stage===key);return (epoch===undefined||epoch===generation)&&s?.run?.id===runId&&entry&&(entry.snapshot_id??null)===(snapshot??null)?{s,entry}:null;};
const readError=cause=>cause?.name==='AbortError'?'读取超时，请点击重新读取。':cause instanceof Error?cause.message:'读取失败，请重试';
    const collectionChannel=route=>/^collection-(social|commerce)$/.exec(route||'')?.[1];
    const hashRoute=()=>/^#journey-([\w-]+)$/.exec(location.hash)?.[1];
    const canonicalRoute=route=>({
      scope:'brief', collection:'collection-social', galaxy1:'collection-social',
      galaxy2:'collection-social'
    })[route]||route;
    const validRoute=route=>{
      const canonical=canonicalRoute(route);
      return keys.includes(canonical)||Boolean(collectionChannel(canonical));
    };
    let collectionRoute='collection-social';
    const activeRoute=()=>active==='collection'?collectionRoute:active;
    const updateRoute=(route,push=false)=>{
      const url=new URL(location.href);
      url.hash='journey-'+route;
      if(url.hash===location.hash)return;
      history[push?'pushState':'replaceState'](history.state,'',url.pathname+url.search+url.hash);
    };
    const initial=hashRoute();let explicit=validRoute(initial)?initial:null;
    const stages=()=>getState()?.stageIndex||[];
    const groupFor=key=>key==='planning'||key==='concept'?'planning':key==='scope'||key==='brief'?'brief':key==='wave1'||key==='selection'||/^(taxonomy_wave1|expectations_wave1|industrial_wave1|scoring_wave1|evidence_wave1)$/.test(key)?'decision':key==='wave2'||key==='acceptance'||key==='cleaning'||/wave2$|_w2_/.test(key)?'deep':key==='survey'||/wave1$|_w1_/.test(key)?'collection':'sources';
    const ready=entry=>typeof stageResultAvailable==='function'&&stageResultAvailable(entry,getState()?.run);
    const resultStageFor=key=>({decision:isProductResearch(getState()?.run)?'wave2':'wave1',deep:'wave2',planning:'planning'}[key]||null);
    const resultKeys=['decision','deep','planning'];
    const resultContainer=key=>key==='decision'?decisionContent:panes[key];
    const chooseStage=()=>{
      const result=active;
      if(!resultKeys.includes(result))return;
      const s=getState();if(!s?.run)return;
      const target=resultStageFor(result),entry=stages().find(x=>x.stage===target);
 if(!target||!ready(entry))return;
 const epoch=summaryGeneration(),runId=s.run.id,snapshot=entry.snapshot_id,attempt=summaryIdentity(runId,target,entry);
 const cached=summarySnapshots.get(attempt);
 const adopted=!sameSnapshot(s.stageDetails[target],entry)&&sameSnapshot(cached,entry);
 if(adopted)s.stageDetails[target]=cached;
 if(summaryRequests.has(attempt))return;
 if(stageErrors.has(attempt)||summaryErrors.has(attempt))return;
 if(adopted||(!sameSnapshot(s.stageDetails[target],entry)&&!stageAttempts.has(attempt))||s.tab!==target){
 if(requestedStage===attempt||stageAttempts.has(attempt))return;const token={epoch};stageAttempts.set(attempt,token);requestedStage=attempt;
 let failure='';
 Promise.resolve().then(()=>selectStage(target)).catch(cause=>{failure=readError(cause);}).finally(()=>{
 if(stageAttempts.get(attempt)===token){stageAttempts.delete(attempt);if(requestedStage===attempt)requestedStage='';}
 const context=currentSummaryContext(runId,target,snapshot,epoch);
 if(context){if(sameSnapshot(context.s.stageDetails[target],context.entry)){stageErrors.delete(attempt);summaryErrors.delete(attempt);}else stageErrors.set(attempt,failure||'阶段详情读取失败，点击重试重新读取。');signature='';schedule();}
 });
      }
    };
    const applyResult=()=>{
      const result=active,s=getState(),show=resultKeys.includes(result)&&!!s?.run;
      resultHome.hidden=!show;
      const target=resultStageFor(result),entries=stages();
      Array.from(byId('tabs').children).forEach((button,i)=>{const key=entries[i]?.stage;if(key){button.dataset.uiStage=key;button.hidden=key!==target;}});
      if(!show){historicalResult.hidden=true;return;}
      const imported=Boolean(s.run.first_wave_comment_reference?.wave2_file_id);
      historicalResult.hidden=!imported;
      const container=resultContainer(result);
      if(imported){
        if(historicalResult.parentNode!==container){
          historicalResult.open=false;
          container.append(historicalResult);
        }
        if(resultHome.parentNode!==historicalResult)historicalResult.append(resultHome);
        historicalLabel.textContent=result==='decision'?'历史选品与采集明细':result==='deep'?'历史单品研究明细':'历史企划明细';
      }else if(resultHome.parentNode!==container)container.append(resultHome);
      const has=entries.some(x=>x.stage===target&&ready(x));
      resultHome.dataset.uiResultEmpty=String(!has);
      byId('tabs').hidden=!(has&&Array.from(byId('tabs').children).filter(button=>button.tagName==='BUTTON'&&!button.hidden).length>1);
      byId('result').hidden=!has;byId('metrics').hidden=!has;
      let empty=resultHome.querySelector('.ui-no-stage');
      if(!has&&!empty){empty=node('p','本阶段研究结果尚未生成。生成后会自动显示。','subtle ui-no-stage');resultHome.append(empty);}
      if(empty)empty.hidden=has;
      resultHome.querySelector('h2').textContent=result==='planning'?'产品优化方案':result==='deep'||isProductResearch(s.run)?'单品研究结果':'品类研究结果';
    };
    const navigate=(route,options={})=>{
      if(!validRoute(route))return;
      route=canonicalRoute(route);
      const channel=collectionChannel(route),key=channel?'collection':route;
      const run=getState()?.run;
      if(channel&&!options.channelReady&&channelSwitchPending)return;
      const owner=window.workbenchCollection.channelOfRun(run);
      if(channel&&!options.channelReady&&((owner&&owner!==channel)||(!run&&channelTrackByProject.has(byId('project').value)))){
        void activateCollectionChannel(channel,route,options);
        return;
      }
      if(!options.automatic&&!channel){channelSwitchRevision++;channelSwitchPending=false;}
      const sample=run?.sample_import;
      const completedRun=sample?.completed_research_run;
      if(sample?.role==='default_comment_sample'&&!run.selected&&completedRun&&completedRun!==run.id
        &&['deep','planning','discussion'].includes(key)){
        const url='/research?run='+encodeURIComponent(completedRun)+'#journey-'+key;
        if(options.automatic)location.replace(url);
        else location.assign(url);
        return;
      }
      if(!options.automatic){explicit=route;userNavigatedRunId=getState()?.run?.id||null;}
      if(!journeyPaneAnimation&&active===key&&panes[key].dataset.active==='true'&&activeRoute()===route&&hashRoute()===route)return;
      const previous=active,revision=++journeyNavigationRevision;
      const commit=()=>{
        if(revision!==journeyNavigationRevision)return;
        active=key;
        if(key==='collection')collectionRoute=route;
        document.body.dataset.uiJourneyKey=key;
        summary.hidden=['brief','history','system'].includes(key);
        for(const [k,pane]of Object.entries(panes)){const value=String(k===key);if(pane.dataset.active!==value)pane.dataset.active=value;}
        const primaryHistory=Object.hasOwn(navigationStages,route)||Object.hasOwn(navigationStages,hashRoute());
        updateRoute(route,primaryHistory&&!options.automatic&&!options.fromLocation);
        if(key==='collection'){
          collectionWorkbench.setChannel(channel);
          syncCollectionPresentation(channel);
        }
        applyResult();
        if(!options.automatic&&!options.fromLocation)window.scrollTo({top:0,behavior:'instant'});
        window.dispatchEvent(new CustomEvent('workbench:journey',{detail:{key,route}}));
        chooseStage();schedule();
      };
      const previousPane=panes[previous];
      const currentOpacity=journeyPaneAnimation?.effect?.target===previousPane?getComputedStyle(previousPane).opacity:'1';
      journeyPaneAnimation?.cancel();
      journeyPaneAnimation=null;
      const animate=!options.automatic&&!options.fromLocation&&previous!==key&&!reduceMotion.matches;
      if(animate&&typeof previousPane.animate==='function'&&typeof panes[key].animate==='function'){
        const outgoing=previousPane.animate([{opacity:currentOpacity},{opacity:0}],{duration:100,easing:'cubic-bezier(.4,0,1,1)',fill:'forwards'});
        journeyPaneAnimation=outgoing;
        outgoing.finished.then(()=>{
          if(revision!==journeyNavigationRevision)return;
          if(journeyPaneAnimation===outgoing)journeyPaneAnimation=null;
          outgoing.cancel();
          commit();
          const incoming=panes[key].animate([{opacity:0},{opacity:1}],{duration:180,easing:'cubic-bezier(.2,.72,.2,1)',fill:'both'});
          journeyPaneAnimation=incoming;
          incoming.finished.then(()=>{
            if(journeyPaneAnimation===incoming){journeyPaneAnimation=null;incoming.cancel();}
          },()=>{});
        },()=>{});
        return;
      }
      commit();
    };
    window.__workbenchJourneyNavigate=navigate;
    window.__workbenchCollectionStarted=()=>{
      rememberChannelRun(getState()?.run);
      const origin=collectionOrigin;
      collectionOrigin=null;
      navigate(origin?.project===byId('project').value?origin.route:'collection-social');
    };
    document.addEventListener('click',event=>{const b=event.target instanceof Element?event.target.closest('[data-ui-go]'):null;if(b){event.preventDefault();navigate(b.dataset.uiGo);}});
    const visibleControl=element=>!!element&&!element.disabled&&!element.hidden&&!element.closest('[hidden],.hidden')&&element.getClientRects().length>0;
    const focusControl=element=>{
      if(!element)return false;
      for(let parent=element.parentElement;parent;parent=parent.parentElement)if(parent instanceof HTMLDetailsElement)parent.open=true;
      if(!visibleControl(element))return false;
      if(!element.matches('a,button,input,select,textarea,[tabindex]'))element.tabIndex=-1;
      element.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth',block:'center'});element.focus({preventScroll:true});return true;
    };
    const guideTarget=(key,r)=>{
      if(!r){if(key==='brief')return{element:byId('category'),label:'填写研究大类',message:'先填写研究大类并创建研究任务。'};return{destination:'brief',message:'当前还没有研究任务，先回到新建研究。'};}
      if(key==='brief'){
        if(r.category_scope?.status==='pending'||r.status==='waiting_category_confirmation')return{element:document.querySelector('#scopeSuggestions input:not([disabled])')||document.querySelector('#scopeForm input:not([type=hidden]),#scopeForm textarea'),fallback:byId('scopePanel'),label:'确认研究范围',message:'研究范围尚待确认，完成确认后才会启动采集。'};
        if(r.status==='created')return{element:document.querySelector('[data-ui-scope-start="true"]'),fallback:scopeSummary,label:'前往启动研究',message:'研究范围已经确认，点击原有的启动按钮开始采集。'};
        return{destination:'collection',message:'研究范围已确认，可以在社交媒体和电商平台查看采集进度。'};
      }
      if(key==='deep'){
        if(!r.selected)return{destination:'decision',message:'先在选品决策中确认具体产品。'};
        if(!wave2DeepStarted(r))return{element:deepProgress,fallback:deepProgress,label:'查看单品采集进度',message:'商品、竞品和相关评论的采集与清洗记录显示在本页下方。'};
        return{destination:'planning',message:'根据单品研究结果查看产品优化方案。'};
      }
      if(key==='planning')return{destination:'discussion',message:'可以围绕本次结果提问、比较证据或继续讨论产品优化；未完成的研究结果会保持待验证状态。'};
      return null;
    };
    const guideCopy=(key,r)=>{
      if(!r)return key==='brief'?'填写研究大类并创建项目内的研究任务。':'尚未创建研究任务。';
      const error=journeyErrorsFor(r)[key];if(error)return error.label+'：'+error.message;
      if(r.status==='cancelled')return '本次研究已取消，当前仅展示已保存的进度与结果。';
      if(['failed','interrupted'].includes(r.status))return '本次研究'+(r.status==='failed'?'执行失败':'执行中断')+'，请在任务菜单检查原因与恢复操作；当前仅展示已保存结果。';
      if(key==='brief')return r.status==='created'?'研究范围已确认，启动后即可查看采集进度。':r.category_scope?.status==='pending'?'请核对品类、纳入范围和地域后确认。':'研究范围已经确认，可以查看采集结果。';
      if(key==='deep')return !r.selected?'尚未确认具体产品，先完成第一波选品。':!wave2DeepStarted(r)?'第二波单品与竞品采集、清洗进度显示在本页下方。':activityFor(r,key)?'第二波单品及竞品已进入深度分析，正在形成需求与痛点证据。':navigationStateFor(r,key)==='completed'?'第二波结果已就绪，可查看产品优化方案。':'在这里查看单品竞品、评论痛点、人群场景与价格证据。';
      if(key==='planning')return navigationStateFor(r,key)==='completed'?'产品优化结果已生成，可以检查概念、改进需求和验证计划。':'围绕第二波证据查看产品方案；尚未生成的内容会标明状态。';
      if(key==='discussion')return '围绕本次研究提问或继续推进；尚未完成的结果会保留待验证状态。';
      return'';
    };
    const renderStepGuides=r=>{
      for(const [index,key]of primarySteps.entries()){
        const item=stepGuides[key],stateName=navigationStateFor(r,key),target=guideTarget(key,r);
        item.guide.hidden=key==='discussion'&&Boolean(researchTrack(r));
        item.guide.dataset.status=stateName;
        const message=researchCopy(r,guideCopy(key,r));
        if(item.message.textContent!==message)item.message.textContent=message;
        const previousKey=primarySteps[index-1],nextKey=primarySteps[index+1];
        item.position.textContent='第 '+(index+1)+' 步，共 '+primarySteps.length+' 步';
        const backRoute=key==='deep'?'decision':previousKey;
        item.previous.hidden=!backRoute;item.previous.dataset.uiGo=backRoute||'';
        item.previous.textContent=backRoute?'上一步 · '+labels[backRoute]:'';
        item.next.hidden=!nextKey;
        if(!nextKey)continue;
        const navigationTarget=target?.destination||nextKey;
        item.next.dataset.destination=navigationTarget;
        item.next.dataset.focusTarget=target?.element?.id||'';
        item.next.dataset.focusFallback=target?.fallback?.id||'';
        item.next.dataset.action=target?.element?'focus':'navigate';
        item.next.title=researchCopy(r,target?.message||'');
        const linkIndex=primarySteps.indexOf(navigationTarget);
        const backwards=navigationTarget==='decision'&&key==='deep'||linkIndex>=0&&linkIndex<index;
        item.next.textContent=target?.element?(researchCopy(r,target.label||'前往操作')):target?.destination==='brief'?'返回新建研究':(backwards?'返回 · ':'下一步 · ')+labels[navigationTarget];
      }
    };
    document.addEventListener('click',event=>{
      const button=event.target instanceof Element?event.target.closest('[data-ui-step-next]'):null;if(!button)return;
      event.preventDefault();const key=button.dataset.uiStepNext,r=getState()?.run,target=guideTarget(key,r);
      if(target?.element||target?.fallback){if(!focusControl(target.element))focusControl(target.fallback);return;}
      navigate(target?.destination||primarySteps[primarySteps.indexOf(key)+1]);
    });
    const navigateFromLocation=()=>{
      const route=hashRoute();
      if(validRoute(route))navigate(route,{fromLocation:true});
    };
    addEventListener('hashchange',navigateFromLocation);
    addEventListener('popstate',navigateFromLocation);
    const textValue=value=>value===null||value===undefined||value===''?'未提供':Array.isArray(value)?value.join('、'):String(value);
    const action=(text,key)=>{const b=node('button',text);b.type='button';b.dataset.uiGo=key;return b;};
    const guidance=(title,text,key,label)=>{const e=node('div',undefined,'ui-empty-guidance');e.append(node('strong',title),node('p',text));if(key)e.append(action(label||'前往下一步',key));return e;};
    const facts=(values)=>{const e=node('div',undefined,'ui-stat-strip');for(const [v,l]of values){const d=node('div');d.dataset.uiMetricKind=typeof v==='number'?'number':'text';d.append(node('strong',v===null||v===undefined?'—':String(v)),node('span',l));e.append(d);}return e;};
    const addLabeled=(parent,label,value)=>{const p=node('p');p.append(node('strong',label+'：'),document.createTextNode(textValue(value)));parent.append(p);};
    const barChart=(title,rows,valueFor,note)=>{
      const card=node('section',undefined,'card ui-evidence-chart');card.append(node('h3',title));
      const data=rows.slice(0,7).map(row=>({label:row.category||row.name||row.label||row.pain||'未命名',value:valueFor(row)}));
      const valid=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0;
      const max=Math.max(1,...data.filter(item=>valid(item.value)).map(item=>item.value));
      for(const {label,value} of data){
        const row=node('div',undefined,'ui-chart-row'),caption=node('div');
        caption.append(node('span',label),node('b',valid(value)?String(Math.round(value*100)/100):'—'));
        const track=node('div',undefined,'ui-chart-track'),fill=node('i');
        track.setAttribute('aria-hidden','true');
        if(valid(value))fill.style.width=(value/max*100)+'%';
        else track.dataset.missing='true';
        track.append(fill);row.append(caption,track);card.append(row);
      }
      card.append(node('p',note,'subtle'));return card;
    };
    const wave2CollectionStages=new Set(['collection_wave2','videos_wave2','products_cleaning_wave2','cleaning']);
    const wave2DeepStages=new Set(['taxonomy_wave2','expectations_wave2','evidence_wave2','sampling_wave2','industrial_wave2','scoring_wave2','wave2']);
    const stageFor=(r,key)=> (r?.stages||[]).find(item=>(item.key||item.stage)===key);
    const stageStarted=entry=>!!entry&&(['running','waiting','completed','completed_with_gaps','failed','error','errored','interrupted'].includes(String(entry.status||'').toLowerCase())||!!entry.started_at||!!entry.finished_at);
    const wave2DeepStarted=r=>!!r?.selected&&([...wave2DeepStages].some(key=>stageStarted(stageFor(r,key)))||!!r.results?.wave2);
    const flowGateFor=r=>{
      if(!r||r.status==='waiting_category_confirmation')return'brief';
      if(r.status==='created'&&r.category_scope?.status!=='confirmed')return'brief';
      if(researchTrack(r)){
        const result=isProductResearch(r)?'wave2':'wave1';
        return r.results?.[result]&&['completed','completed_with_gaps'].includes(r.status)?'decision':'collection';
      }
      if(!r.selected&&r.status==='waiting_product_confirmation')return'decision';
      if(r.selected)return r.results?.planning&&['completed','completed_with_gaps'].includes(r.status)?'planning':'deep';
      return'collection';
    };
    window.__workbenchJourneyGateForRun=flowGateFor;
    const gateFor=flowGateFor;
    const collectionWaveFor=r=>isProductResearch(r)?2:1;
    const stageLabel=entry=>typeof statusNames!=='undefined'?statusNames[entry?.status]||entry?.status:entry?.status;
    const statusFor=(r,key)=>{
      if(key==='discussion')return r?'多轮对话':'先打开研究';
      if(key==='brief'){
        if(!r)return'输入研究大类';
        return r.category_scope?.status==='confirmed'?'范围已确认':r.category_scope?.status==='pending'?'待确认研究范围':'研究任务已创建';
      }
      if(!r)return'等待创建研究';
      if(key==='decision'&&r.status==='waiting_product_confirmation')return'等待你确认具体产品';
      const wave=collectionWaveFor(r);
      if(key==='collection'){
        const stage=stageFor(r,'collection_wave'+wave);
        return stage?stageLabel(stage):'等待采集';
      }
      if(r.status==='running'&&r.selected&&key==='deep'){
        const current=(r.stages||[]).find(stage=>stage.status==='running');
        if(current&&wave2CollectionStages.has(current.key||current.stage))return'单品与竞品采集中';
        if(current?.title?.includes('清洗'))return'正在清洗';
        if(current?.title?.includes('采集')||current?.key==='collection_wave2')return'正在取证';
        return'第二波分析中';
      }
      const stageKey=resultStageFor(key);
      const stage=stageFor(r,stageKey);
      return stage?stageLabel(stage):'等待分析';
    };
    const journeyErrorKey=(stage,r=getState()?.run)=>{
      const key=String(stage?.key||stage?.stage||'');
      if(key==='product_form_discovery')return'collection';
      if(isProductResearch(r)){
        if(wave2CollectionStages.has(key)||/^content_review_w2_/.test(key)||key==='survey_wave2')return'collection';
        if(wave2DeepStages.has(key))return'decision';
      }else if(r?.selected){if(wave2CollectionStages.has(key)||/^content_review_w2_/.test(key)||wave2DeepStages.has(key))return'deep';}
      const group=groupFor(key);
      return['brief','collection','decision','deep','planning'].includes(group)?group:'';
    };
    const journeyErrorsFor=r=>{
      const errors={};
      const text=value=>typeof value==='string'?value.trim():String(value?.message||value?.detail||'').trim();
      const add=(key,label,message)=>{
        if(!primarySteps.includes(key)&&key!=='decision')return;
        const detail=text(message).replace(/\s+/g,' ');
        if(!detail)return;
        const prior=errors[key];
        if(prior?.message.includes(detail))return;
        errors[key]={label:prior?.label||label,message:(prior?prior.message+'；':'')+detail.slice(0,800)};
      };
      for(const stage of r?.stages||[]){
        if(!['failed','error','errored'].includes(String(stage.status||'').toLowerCase()))continue;
        const key=journeyErrorKey(stage,r)||(r.selected?'deep':'collection');
        const name=stage.title||stage.name||stage.stage||stage.key||'研究阶段';
        const message=stage.error||stage.error_message||stage.failure_reason||stage.message||'阶段执行失败，请查看任务详情。';
        add(key,'阶段失败',name+'：'+text(message));
      }
      if(['failed','interrupted'].includes(r?.status)){
        const failed=(r.stages||[]).find(stage=>['failed','error','errored'].includes(String(stage.status||'').toLowerCase()));
        const key=failed?journeyErrorKey(failed,r)||(r.selected?'deep':'collection'):r.selected?'deep':'collection';
        add(key,r.status==='failed'?'研究失败':'执行中断',r.error||r.waiting_reason||(r.status==='failed'?'研究任务执行失败，请查看任务详情。':'研究任务已中断，请检查执行记录。'));
      }
      if(r?.id){
        for(const key of resultKeys){
          const stage=resultStageFor(key);
          const entry=stages().find(item=>item.stage===stage&&ready(item));
          if(!entry)continue;
          const id=summaryIdentity(r.id,stage,entry),error=summaryErrors.get(id)||stageErrors.get(id);
          if(error)add(key,'结果读取失败',(entry.title||stage)+'：'+error);
        }
      }
      return errors;
    };
    const activityFor=(r,key)=>{
      if(!r||key==='discussion')return false;
      if(key==='brief'&&getState()?.scopeOptionsLoadingRun===r.id)return true;
      // A waiting/failed/stopped run can retain a stage's old running marker.
      if(r.status!=='running')return false;
      const running=(r.stages||[]).filter(stage=>stage.status==='running').map(stage=>stage.key||stage.stage||'');
      const wave=collectionWaveFor(r);
      if(key==='brief')return running.includes('brief')||running.includes('scope');
      if(key==='planning')return running.includes(key);
      if(key==='decision')return running.includes(resultStageFor(key))||!researchTrack(r)&&running.includes('selection');
      if(key==='collection')return isProductResearch(r)
        ? running.some(stage=>wave2CollectionStages.has(stage)||/^content_review_w2_/.test(stage)||stage==='survey_wave2')
        : running.some(stage=>stage==='survey'||/^(?:collection|videos|products_cleaning|cleaning|expectations|evidence|sampling|industrial|scoring|taxonomy)_wave1$/.test(stage)||/^content_review_w1_/.test(stage)||stage==='product_form_discovery');
      if(key==='deep')return running.some(stage=>wave2CollectionStages.has(stage)||/^content_review_w2_/.test(stage)||wave2DeepStages.has(stage));
      return false;
    };
    const navigationStateFor=(r,key)=>{
      if(!r||key==='discussion')return'idle';
      if(activityFor(r,key))return'working';
      if(key==='brief')return r.category_scope?.status==='confirmed'||!r.category_scope&&(r.stages||[]).some(stage=>(stage.key||stage.stage)==='brief'&&stage.status==='completed')?'completed':'idle';
      if(key==='decision'&&!r.selected&&r.status==='waiting_product_confirmation')return'idle';
      const stageKey=key==='collection'?'collection_wave'+collectionWaveFor(r):resultStageFor(key);
      if(!stageKey)return'idle';
      const entry=stages().find(item=>item.stage===stageKey),stage=(r.stages||[]).find(item=>(item.key||item.stage)===stageKey);
      const status=String(stage?.status||entry?.status||'').toLowerCase();
      if(['failed','error','errored','interrupted'].includes(status))return'error';
      const available=entry?ready(entry):r.results?.[stageKey]!==undefined&&r.results?.[stageKey]!==null;
      if(!['completed','completed_with_gaps'].includes(status)||!available)return'idle';
      if(key==='decision'&&!r.selected&&!isCategoryResearch(r))return'idle';
      // Collection and deep research contain several stages: a finished data
      // download is not a completed workflow while its cleaning is still pending.
      if(['collection','deep'].includes(key)){
        const related=(r.stages||[]).filter(item=>journeyErrorKey(item,r)===key);
        if(related.some(item=>!['completed','completed_with_gaps','skipped'].includes(item.status)))return'idle';
      }
      return'completed';
    };
const payloadFor=key=>{const s=getState(),entry=stages().find(x=>x.stage===key);if(!s?.run||!entry)return;const local=s.stageDetails?.[key],detail=sameSnapshot(local,entry)?local:summarySnapshots.get(summaryIdentity(s.run.id,key,entry));return sameSnapshot(detail,entry)?detail.payload:undefined;};
    const ensureSummarySnapshots=()=>{
      const s=getState(),runId=s?.run?.id;if(!runId)return;
      // Large immutable reports are only needed by their result surfaces. Do
      // not make the collection pages wait for a decision/planning snapshot.
      if(!resultKeys.includes(active))return;
 summaryGeneration();
      for(const key of ['wave1','wave2','planning']){
        const entry=stages().find(x=>x.stage===key);if(!ready(entry))continue;
 const id=summaryIdentity(runId,key,entry);
 if(sameSnapshot(s.stageDetails[key],entry)||summarySnapshots.has(id)||summaryRequests.has(id)||summaryErrors.has(id)||stageErrors.has(id))continue;
 void requestSummary(key);
      }
    };
const requestSummary=async(key,explicit=false)=>{
 const s=getState(),entry=stages().find(x=>x.stage===key);if(!s?.run||!ready(entry))return false;
 const epoch=summaryGeneration(),runId=s.run.id,snapshot=entry.snapshot_id,id=summaryIdentity(runId,key,entry);
 if(summaryRequests.has(id)||stageAttempts.has(id))return false;
 const token={epoch};summaryRequests.set(id,token);
 if(explicit){summaryErrors.delete(id);stageErrors.delete(id);signature='';schedule();}
 const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),30000);
 const releaseLoading=window.__workbenchUiAcquireLoading?.(null,{foregroundOnly:true});
 try{
 const response=await fetch('/api/v1/research/runs/'+encodeURIComponent(runId)+'/stages/'+encodeURIComponent(key),{credentials:'same-origin',signal:controller.signal});
 if(!response.ok)throw new Error('读取失败（HTTP '+response.status+'），请重试。');
 let detail;try{detail=await response.json();}catch(cause){if(cause?.name==='AbortError')throw cause;throw new Error('读取失败：返回内容无法解析，请重试。');}
 const context=currentSummaryContext(runId,key,snapshot,epoch);
 if(!context)return false;
 if(!detail||typeof detail!=='object'||detail.stage!==key||!sameSnapshot(detail,context.entry))throw new Error('阶段或快照已变化，未展示未核验数据，请重试。');
 summarySnapshots.set(id,detail);summaryErrors.delete(id);stageErrors.delete(id);if(typeof clearStageReadError==='function')clearStageReadError(runId,key);
 if(explicit){context.s.stageDetails[key]=detail;if(context.s.tab===key&&typeof renderResults==='function')renderResults();}
 signature='';schedule();return true;
 }catch(cause){if(currentSummaryContext(runId,key,snapshot,epoch)){summaryErrors.set(id,readError(cause));signature='';schedule();}return false;
 }finally{clearTimeout(timeout);if(summaryRequests.get(id)===token)summaryRequests.delete(id);if(currentSummaryContext(runId,key,snapshot,epoch))schedule();releaseLoading?.();}
};
window.__workbenchJourneyRetrySummary=key=>requestSummary(key,true);
const renderSummaryErrors=()=>{
 summaryGeneration();const s=getState(),runId=s?.run?.id;
 for(const [container,group,summary] of [['ui-decision-overview','decision','wave1'],['ui-deep-overview','deep','wave2'],['ui-planning-overview','planning','planning']]){
 const parent=document.getElementById(container);if(!parent)continue;
 const expectedStage=resultStageFor(group);
 const rows=runId?stages().filter(entry=>entry.stage===expectedStage&&ready(entry)).map(entry=>{const id=summaryIdentity(runId,entry.stage,entry);return{entry,id,error:summaryErrors.get(id)||stageErrors.get(id),busy:summaryRequests.has(id)||stageAttempts.has(id)};}).filter(row=>row.error):[];
 const next=JSON.stringify(rows.map(row=>[row.id,row.error,row.busy]));
 if(parent.dataset.uiSummaryErrors===next&&parent.querySelectorAll('[data-ui-summary-error]').length===rows.length)continue;parent.dataset.uiSummaryErrors=next;
 parent.querySelectorAll('[data-ui-summary-error]').forEach(node=>node.remove());
 for(const row of rows){
 const notice=document.createElement('div');notice.className='notice error';notice.dataset.uiSummaryError=row.entry.stage;notice.setAttribute('role','alert');
 const message=document.createElement('span');message.textContent=(row.entry.title||row.entry.stage)+'：'+row.error+' ';
 const retry=document.createElement('button');retry.type='button';retry.dataset.uiRetrySummary=row.entry.stage;retry.textContent='重新读取';retry.disabled=row.busy;retry.setAttribute('aria-busy',String(row.busy));retry.addEventListener('click',()=>void requestSummary(row.entry.stage,true));notice.append(message,retry);parent.append(notice);
 }
 }
};
    const renderOverview=r=>{
      const sample=r?.sample_import;
      const commentReference=r?.first_wave_comment_reference;
      const importedAnalysis=Boolean(commentReference?.wave2_file_id);
      const defaultSample=sample?.role==='default_comment_sample';
      sampleOverview.hidden=!defaultSample&&!commentReference?.run_id;
      sampleOverview.replaceChildren();
      if(defaultSample){
        const stats=r.results?.cleaning_wave1?.summary||r.results?.cleaning_wave1||{};
        const downloads=node('div',undefined,'ui-decision-tools');
        if(sample.completed_research_run){
          const research=node('a','查看'+displayProductName(r)+'研究结果','review-link');
          research.href='/research?run='+encodeURIComponent(sample.completed_research_run)+'#journey-decision';
          downloads.append(research);
        }
        const sheet=(r.artifacts||[]).find(item=>item.stage==='cleaning_wave1'&&item.media_type==='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
        if(sheet){
          const link=node('a','下载清洗明细 Excel','review-link');
          link.href='/api/v1/research/runs/'+encodeURIComponent(r.id)+'/artifacts/'+encodeURIComponent(sheet.id);
          link.download=sheet.name;
          downloads.append(link);
        }
        sampleOverview.append(node('h2',sample.label),facts([[stats.input_count,'导入评论'],[stats.retained_count,'通过规则检查'],[stats.removed_count,'排除']]),
          node('p',sample.note,'subtle'),downloads);
      }else if(commentReference?.run_id){
        const formatCount=value=>Number.isInteger(value)?value.toLocaleString('zh-CN'):undefined;
        const count=formatCount(commentReference.input_comment_count??commentReference.input_count);
        const tools=node('div',undefined,'ui-decision-tools');
        const semantic=commentReference.semantic_summary;
        const semanticFile=commentReference.semantic_excel_file_id;
        const hasSemantic=semantic&&/^[a-f0-9]{32}$/i.test(semanticFile||'')
          &&['completed','completed_with_pending_pain_review'].includes(commentReference.semantic_status);
        if(hasSemantic){
          const link=node('a','下载语义清洗明细 Excel','review-link');
          link.href='/api/v1/research/runs/'+encodeURIComponent(r.id)+'/files/'+encodeURIComponent(semanticFile);
          link.setAttribute('download','');
          tools.append(link);
        }
        if(commentReference.cleaning_excel_artifact_id){
          const link=node('a','下载规则清洗明细 Excel','review-link');
          link.href='/api/v1/research/runs/'+encodeURIComponent(commentReference.run_id)+'/artifacts/'+encodeURIComponent(commentReference.cleaning_excel_artifact_id);
          link.setAttribute('download','');
          tools.append(link);
        }
        const metrics=[[count,'原始导入评论'],[formatCount(commentReference.retained_comment_count),'规则清洗保留'],
          [formatCount(commentReference.removed_comment_count),'规则清洗排除']];
        if(hasSemantic)metrics.push([formatCount(semantic.retained_count),'语义清洗保留'],
          [formatCount(semantic.removed_count),'语义清洗排除']);
        metrics.push([commentReference.filename,'来源表']);
        sampleOverview.append(node('h2',researchCopy(r,'第一波评论样本')),facts(metrics),tools);
      }
      scopeSummary.replaceChildren();scopeSummary.hidden=!r||r.status==='waiting_category_confirmation'&&r.category_scope?.status==='pending';
      if(r?.category_scope?.status==='confirmed'){scopeSummary.append(node('h2','本次研究范围'));for(const [label,value]of [['具体品类',r.category_scope.category||r.category],['纳入范围',r.category_scope.description],['地域',r.category_scope.geography],['排除项',r.category_scope.exclusions]])addLabeled(scopeSummary,label,value);scopeSummary.append(action(researchCopy(r,'查看第一波采集'),'collection'));}
      else if(r?.status==='created')scopeSummary.append(guidance('任务已创建','继续启动当前任务。'));
      else if(r)scopeSummary.append(guidance('当前任务未保存已确认的研究范围','请以此任务的实际记录与阶段结果为准。'));
      if(r?.status==='created'){const start=node('button',byId('start').textContent);start.type='button';start.dataset.uiScopeStart='true';start.disabled=byId('start').disabled;start.onclick=()=>byId('start').click();scopeSummary.append(start);}
      decisionOverview.replaceChildren();deepOverview.replaceChildren();planningOverview.replaceChildren();
      if(!r){window.workbenchDecision?.render(decisionLead,{run:null});for(const key of ['collection','decision','deep','planning']){const container=resultContainer(key);let e=container.querySelector('.ui-run-needed');if(!e){e=guidance('这里还没有研究任务','从一个研究大类开始，逐步完成范围确认与两波研究。','brief','创建研究');e.classList.add('ui-run-needed');container.append(e);}}return;}
      document.querySelectorAll('.ui-run-needed').forEach(e=>e.remove());
      const optimization=r.product_optimization;
      const selectionReview=optimization?.selection_review;
      const competitorReview=optimization?.competitor_review;
      const hasOptimization=optimization?.name&&Array.isArray(optimization.features)&&Array.isArray(optimization.validation_plan);
      if(selectionReview&&selectionReview.product===r.selected){
        const recommendation=node('section',undefined,'ui-concept-summary ui-research-review');
        recommendation.append(node('h2',importedAnalysis?selectionReview.product+'有试销潜力，已确认选品':'首发优先推荐'+selectionReview.product),
          node('p',selectionReview.basis),node('p',selectionReview.limit,'subtle'));
        const actions=node('div',undefined,'ui-decision-tools');
        if(commentReference?.run_id&&Number.isInteger(commentReference.input_count)){
          const count=commentReference.input_count.toLocaleString('en-US');
          recommendation.append(facts([[count,'第一波原始评论'],[commentReference.mention_count,displayProductName(r)+'相关提及'],[displayProductName(r),'已确认产品']]));
          actions.append(action('查看评论痛点解析','collection-social'));
        }
        actions.append(action(importedAnalysis?'查看'+displayProductName(r)+'痛点解析':researchCopy(r,'查看单品反馈'),'deep'));
        recommendation.append(actions);
        decisionOverview.append(recommendation);
        const sampleComparison=commentReference?.category_comparison;
        const categories=sampleComparison?.rows||commentReference?.category_mentions;
        if(categories?.length){
          const comparison=barChart(sampleComparison?'第一波品类比较样本':'第一波品类关联评论',categories,row=>row.count,
            sampleComparison
              ?'每个品类最多纳入 '+sampleComparison.limit+' 条通过结构检查的评论。超出时按原表标注的平台比例抽样。'
              :'按原文及关联内容里的品类词统计，一条评论可关联多个品类。');
          comparison.classList.add('ui-research-review','ui-category-comment-chart');
          comparison.firstElementChild.id='ui-category-comment-title';
          comparison.lastElementChild.id='ui-category-comment-note';
          comparison.setAttribute('aria-labelledby','ui-category-comment-title');
          comparison.setAttribute('aria-describedby','ui-category-comment-note');
          if(sampleComparison?.file_id){
            const link=node('a','下载抽样明细','review-link');
            link.href='/api/v1/research/runs/'+encodeURIComponent(r.id)+'/files/'+encodeURIComponent(sampleComparison.file_id);
            comparison.append(link);
          }
          decisionOverview.append(comparison);
        }
      }
      if(competitorReview?.items?.length){
        const review=node('section',undefined,'ui-concept-summary ui-research-review');
        review.append(node('h2',importedAnalysis?researchCopy(r,'第二波 · '+displayProductName(r)+'痛点解析'):displayProductName(r)+'的缺点与选购障碍'),node('p',competitorReview.scope,'subtle'));
        const items=node('ul',undefined,importedAnalysis?'ui-plush-pain-list':undefined);
        for(const item of competitorReview.items){
          const row=node('li'),quote=node('blockquote',item.quote);
          row.append(node('strong',item.title));
          if(item.explanation)row.append(node('p',item.explanation));
          if(item.quote)row.append(quote);
          if(item.context)row.append(node('p',item.context,'subtle'));
          const url=typeof safeLink==='function'?safeLink(item.source_url):null;
          if(url){
            const source=node('a','查看评论来源 · '+item.evidence_id,'review-link');
            source.href=url;source.target='_blank';source.rel='noopener noreferrer';
            row.append(source);
          }
          if(importedAnalysis&&item.improvement)addLabeled(row,'改进方向',item.improvement);
          items.append(row);
        }
        review.append(items);
        const actions=node('div',undefined,'ui-decision-tools');
        actions.append(action('查看单品优化','planning'));
        review.append(actions);
        deepOverview.append(review);
      }
      if(hasOptimization){
        const section=node('section',undefined,'card ui-concept-summary');
        section.append(node('h2',optimization.name),node('p','首发试销方向 · 待验证','subtle'),
          node('p',optimization.rationale));
        const features=node('ul');
        for(const feature of optimization.features)features.append(node('li',feature));
        if(competitorReview?.items?.length){
          section.append(node('h3',isProductResearch(r)?'针对单品痛点的改进':'针对第二波问题的改法'));
          const fixes=node('ul');
          for(const item of competitorReview.items){
            const fix=node('li');
            fix.append(node('strong',item.title+'：'),document.createTextNode(item.improvement));
            fixes.append(fix);
          }
          section.append(fixes);
        }
        const details=node('details'),steps=node('ol');
        details.append(node('summary','查看打样与试销计划'),steps);
        for(const step of optimization.validation_plan)steps.append(node('li',step));
        section.append(features,details);
        if(optimization.report_id){
          const link=node('a','下载选品对比与优化方案','review-link');
          link.href='/api/v1/research/runs/'+encodeURIComponent(r.id)+'/files/'+encodeURIComponent(optimization.report_id);
          section.append(link);
        }
        planningOverview.append(section);
      }
      planningOverview.append(designHandoffHome);
      const results=r.results||{},w1=payloadFor('wave1')||results.wave1||{},w2=payloadFor('wave2')||results.wave2||{},planning=payloadFor('planning')||results.planning,ranking=Array.isArray(w1.ranking)?w1.ranking:[];
      window.workbenchDecision?.render(decisionLead,{run:r,wave1:w1,wave2:w2});
      if(!importedAnalysis&&!isProductResearch(r)){
        const counts=[[ranking.length||null,isCategoryResearch(r)?'候选品类':'第一波候选产品']];
        if(!isCategoryResearch(r)){
          const eligibleCount=typeof selectableCandidates==='function'?selectableCandidates(w1).length:null;
          counts.push([eligibleCount,'有研究依据的候选'],[r.selected||'待选择','已确认具体产品']);
        }
        decisionOverview.append(facts(counts));
      }
      if(!importedAnalysis&&ranking.length){
        const evidence=typeof evidenceReviewPolicy==='function'&&evidenceReviewPolicy(w1),eligibleRows=typeof selectableCandidates==='function'?selectableCandidates(w1):[];
        const card=node('section',undefined,'card ui-candidate-panel');card.append(node('h2',evidence?'研究候选与来源依据':'第一波候选排名'),node('p',evidence?'候选沿用来源顺序，样本计数用于核对证据，不代表市场排名。':'热度与潜力沿用当前任务快照。选择产品后，在上方确认启动第二波。','subtle'));
        const wrap=node('div',undefined,'ui-ranking-table ui-table-wrap'),table=node('table'),thead=node('thead'),head=node('tr');table.classList.toggle('ui-candidates-evidence',!!evidence);wrap.tabIndex=0;wrap.setAttribute('role','region');wrap.setAttribute('aria-label','研究候选，可展开查看全部');
        const columns=[evidence?'目录顺序（非排名）':'原快照名次','候选产品',...(evidence?['样本依据']:['热度','潜力']),'下一步操作'];for(const title of columns)head.append(node('th',title));thead.append(head);table.append(thead);
        const tbody=node('tbody');tbody.id='ui-candidate-rows';
        for(const [index,item] of ranking.entries()){const tr=node('tr'),eligible=eligibleRows.includes(item),name=item.category||item.name||'未命名';
          tr.dataset.uiCandidatePreview=String(index<6||r.selected===name);
          const values=[evidence?'—':item.rank??'—',name,...(evidence?[typeof candidateSampleLabel==='function'?candidateSampleLabel(item):'查看来源证据']:[item.hot_score??'—',item.potential_score??'—'])];
          for(const [index,value]of values.entries()){
            const cell=node('td');cell.dataset.label=columns[index];
            if(!evidence&&index===3&&item.rank===1&&Number.isFinite(value)){
              cell.append(node('strong',String(value),'ui-candidate-top-score'));
            }else cell.textContent=String(value);
            tr.append(cell);
          }
          const cell=node('td'),button=node('button',r.selected===name?'已确认产品':'选择此产品','ui-candidate-choice');button.type='button';button.dataset.uiCandidate=name;tr.dataset.selected=String(r.selected===name);
          button.disabled=!eligible||r.status!=='waiting_product_confirmation'||!!getState()?.mutating||(typeof dispatchActive==='function'&&dispatchActive(r))||(typeof dispatchUncertain==='function'&&dispatchUncertain(r));
          button.onclick=()=>{if(typeof chooseResearchCandidate==='function')chooseResearchCandidate(name);};cell.append(button);
          if(!eligible){const limitation=item.selection_limitation||(typeof candidateReviewStatus==='function'?candidateReviewStatus(item,false):'资料不足或未放行');const state=node('span','证据不足','ui-candidate-state');state.title=limitation;cell.replaceChildren(state);cell.title=limitation;}
          tr.append(cell);tbody.append(tr);
        }
        table.append(tbody);wrap.append(table);card.append(wrap);
        const footer=node('div',undefined,'ui-candidate-footer'),count=node('span',undefined,'subtle'),toggle=node('button',undefined,'ui-candidate-expand');toggle.type='button';toggle.setAttribute('aria-controls',tbody.id);
        const updateCandidateVisibility=()=>{const expanded=expandedCandidateRuns.has(r.id);let visible=0;for(const row of tbody.rows){row.hidden=!expanded&&row.dataset.uiCandidatePreview!=='true';if(!row.hidden)visible++;}card.dataset.expanded=String(expanded);count.textContent='显示 '+visible+' / '+ranking.length+' 个候选';toggle.textContent=expanded?'收起列表':'展开全部 '+ranking.length+' 个候选';toggle.setAttribute('aria-expanded',String(expanded));toggle.hidden=visible===ranking.length&&!expanded;};
        toggle.onclick=()=>{const expanded=expandedCandidateRuns.has(r.id);if(expanded)expandedCandidateRuns.delete(r.id);else expandedCandidateRuns.add(r.id);updateCandidateVisibility();if(expanded){wrap.scrollTop=0;toggle.scrollIntoView({block:'nearest'});}};
        updateCandidateVisibility();footer.append(count,toggle);card.append(footer);decisionOverview.append(card);
      }else if(!importedAnalysis&&!isProductResearch(r))decisionOverview.append(guidance('候选品类尚未生成',sample?.role==='default_comment_sample'?'本批只有评论。补齐商品与价格、销量资料后，可比较候选品类。':'候选会随品类分析结果自动显示。可先查看当前采集和处理进度。','collection','查看采集进度'));
      if(!importedAnalysis&&!isProductResearch(r)){
        if(ranking.length){const grid=node('div',undefined,'ui-evidence-charts'),v2=typeof evidenceReviewPolicy==='function'&&evidenceReviewPolicy(w1);if(v2){grid.append(barChart('候选商品样本',ranking,x=>x.raw_metrics?.product_count,'按来源顺序展示前七项，全部候选可在列表中展开查看。'),barChart('候选评论样本',ranking,x=>x.raw_metrics?.comment_count,'样本计数不代表市场需求、销量或商业排名。'));}else{grid.append(barChart('热度概览',ranking,x=>x.hot_score,'显示当前快照前七项的热度分，完整数据见候选表与阶段报告。'),barChart('潜力概览',ranking,x=>x.potential_score,'沿用历史快照口径；分数不是成功概率，缺失不补零。'));}decisionOverview.append(grid);}
      }
      if(!r.selected)deepOverview.append(guidance('先确认一个具体产品','第一波的候选不会自动替你完成选品。确认后，第二波才围绕这个产品继续研究。','decision','回到选品决策'));
      else if(importedAnalysis){
        deepOverview.prepend(facts([[displayProductName(r),'研究对象'],[commentReference.wave2_comment_count,'纳入单品分析'],[commentReference.wave2_pain_count,'涉及痛点的原文']]));
      }else{deepOverview.append(facts([[displayProductName(r),'已确认产品'],[Array.isArray(w2.competitors)?w2.competitors.length:null,researchCopy(r,'第二波竞品记录')],[Array.isArray(w2.pain_ranking)?w2.pain_ranking.length:null,'已形成的痛点主题']]));
        const wave2Entry=stages().find(x=>x.stage==='wave2');
        if(!ready(wave2Entry)){const running=(r.stages||[]).find(x=>x.status==='running');const pending=guidance(researchCopy(r,'第二波结果正在准备 · ')+displayProductName(r),researchCopy(r,running?running.title+'：'+(running.message||'处理中。'):'等待后台完成本波采集、清洗和分析。')+' 无需重复提交，分析完成后会自动展示。');pending.dataset.uiWave2Pending='true';deepOverview.append(pending);}
      }
      if(!importedAnalysis&&Array.isArray(w2.pain_ranking)&&w2.pain_ranking.length){const parentUnit=w2.pain_ranking.some(x=>x.content_count!==undefined);deepOverview.append(barChart(parentUnit?'痛点证据 · 去重内容数':'痛点证据 · 评论样本数',w2.pain_ranking,x=>parentUnit?x.content_count:x.comment_count??x.count,parentUnit?'按去重父内容统计；每个痛点的分母、平台与原文见本波完整报告。':'这里只计样本中的评论，不表示总体消费者发生率。分母、来源与原文见本波完整报告。'));}
      if(!hasOptimization){
        const concept=planning?.concept||w2.concept;
        if(concept){const card=node('section',undefined,'card ui-concept-summary');card.append(node('span','待验证方案','ui-journey-eyebrow'),node('h2',concept.name||'当前产品概念'));if(concept.value_proposition)card.append(node('p',concept.value_proposition));if(Array.isArray(concept.features)&&concept.features.length){const ul=node('ul');for(const feature of concept.features)ul.append(node('li',String(feature)));card.append(ul);}if(Array.isArray(concept.validation_plan)&&concept.validation_plan.length){const details=node('details');details.append(node('summary','查看方案的验证计划'));const ol=node('ol');for(const step of concept.validation_plan)ol.append(node('li',String(step)));details.append(ol);card.append(details);}planningOverview.append(card);}
        else planningOverview.append(guidance('产品概念摘要暂未就绪','这里显示已登记的产品概念与优化需求；当前没有可读摘要时，请查看单品深研进度和下方完整阶段结果。','deep','查看单品深研'));
      }
      const discussionCta=node('div',undefined,'ui-discussion-cta'),discussionCopy=node('div');discussionCopy.append(node('strong','围绕本次结果，继续提问'),node('p','比较证据、讨论产品优化，或让助手用图表继续分析。'));discussionCta.append(discussionCopy,action('进入结果问答 →','discussion'));planningOverview.append(discussionCta);
      for(const key of ['collection','deep']){
        const wave=key==='deep'?'wave2':'wave1';
        const payload=results['collection_'+wave]||{};
        const surveyResult=wave==='wave2'?results.survey_wave2:results.survey;
        const scope=panes[key];
        if(key==='deep'&&!scope.querySelector('.ui-channel-grid'))deepOverview.after(makeChannels());
        if(key==='deep')scope.querySelector('.ui-channel-grid').hidden=importedAnalysis;
        for(const card of scope.querySelectorAll('[data-ui-channel]')){
          const kind=card.dataset.uiChannel,payloadSources=payload.sources;
          if(kind==='survey')card.hidden=isProductResearch(r);
          if(key==='deep'){
            const copy={commerce:['单品与竞品','围绕已确认单品核对商品形态、价格与销售展示，并比较同类竞品。'],social:['单品讨论与评论','围绕已确认单品检索社交内容，审核后整理对应评论、痛点与改进期待。'],survey:['单品消费者问卷','围绕已确认单品补充使用场景、改进偏好与价格接受度。']}[kind];
            if(copy){card.querySelector('strong').textContent=copy[0];card.querySelector('p').textContent=copy[1];}
          }
          const sourceList=Array.isArray(payloadSources)?payloadSources:[];
          const platforms=kind==='commerce'?['jd','taobao','tmall']:kind==='social'?['douyin','bilibili','xiaohongshu','weibo']:['survey'];
          const matches=sourceList.filter(x=>platforms.includes(x.platform||x.source));
          let text='本波尚无已登记数据';
          if(kind==='commerce'&&payload.product_count!==undefined)text=payload.product_count+' 条商品记录';
          if(kind==='social'&&payload.comment_count!==undefined)text=payload.comment_count+' 条本波评论 · 平台覆盖见下方明细';
          if(kind==='survey'){
            const setting=wave==='wave2'?'survey_enabled_wave2':'survey_enabled';
            if(getState()?.run?.settings?.[setting]===false||surveyResult?.status==='disabled'||surveyResult?.status==='skipped')text='本次未启用';
            else if(surveyResult?.status==='awaiting_answers'||surveyResult?.status==='awaiting_responses')text='已启用 · 等待问卷结果表';
            else if(surveyResult)text='已登记本波问卷结果 · 来源见问卷阶段';
            else text=wave==='wave2'?'已启用 · 问卷状态见单品深研':'已启用 · 问卷与答卷状态见上方';
          }
          if(matches.length)text+=' · '+matches.length+' 项来源记录';
          card.querySelector('.ui-channel-state').textContent=researchCopy(r,text);
        }
      }
    };
    const refresh=()=>{scheduled=false;const s=getState(),r=s?.run;rememberChannelRun(r);ensureBalancedSocialComparison(r);document.body.dataset.runReady=String(!!r);if(setupRunId!==r?.id)setupRunId=undefined;startGrid.hidden=!!r&&setupRunId!==r.id;const selected=r?.selected,rawProductName=typeof selected==='string'?selected:selected?.name||selected?.product_name||'',productName=isProductResearch(r)?displayProductName(r):rawProductName;currentProduct.hidden=!productName;currentProduct.textContent=productName?'商品 · '+productName:'';currentProduct.title=productName;const runTitle=document.getElementById('runTitle');if(runTitle&&isProductResearch(r))runTitle.textContent='文创挂件 · 单品深研';for(const d of panes.sources.querySelectorAll(':scope > .ui-source-disclosure'))d.hidden=!r;ensureSummarySnapshots();
      for(const [key,pane] of Object.entries(panes)){
        if(key==='collection')continue;
        const title=labels[key],head=pane.querySelector(':scope > .ui-journey-head');
        const copy=researchCopy(r,descriptions[key]);
        pane.setAttribute('aria-label',title);
        if(head.querySelector('h2').textContent!==title)head.querySelector('h2').textContent=title;
        if(head.querySelector('p').textContent!==copy)head.querySelector('p').textContent=copy;
      }
      const progressTitle=progressDisclosure.disclosure.querySelector('.ui-disclosure-title');
      const progressCopy='采集、清洗与执行进度';
      if(progressTitle.textContent!==progressCopy)progressTitle.textContent=progressCopy;
      const gate=gateFor(r),runId=r?.id||null;
      const changed=lastRun!==runId,gateChanged=gate!==lastGate;
      if(changed){
        const choice=explicit;
        const next=choice||(lastRun===null&&gate!=='brief'?'collection':gate);
        navigate(next,{automatic:true});
        userNavigatedRunId=choice?runId:null;
        explicit=null;
      }else if(gateChanged&&r&&active!=='discussion'&&userNavigatedRunId!==runId){
        navigate(gate,{automatic:true});
      }
      lastRun=runId;lastGate=gate;
      collectionWorkbench.sync(r);
      window.dispatchEvent(new CustomEvent('workbench:research-context',{detail:{run:r||null}}));
      // API reads replace these records. Compare their identities instead of
      // serializing megabytes of evidence again on every local pane switch.
      formatCollectionReviewDisclosures();
      const sig=[r,runId,r?.updated_at,r?.status,r?.selected,s?.mutating,s?.scopeOptionsLoadingRun,r?.agent_dispatch,r?.category_scope,r?.results?.wave1,r?.results?.wave2?.concept,r?.results?.planning,r?.stages,s?.stageIndex,payloadFor('wave1'),payloadFor('wave2'),payloadFor('planning')];
      if(!Array.isArray(signature)||sig.some((value,index)=>value!==signature[index])){
        signature=sig;
        renderOverview(r);
        const navValues=read=>Object.fromEntries(Object.entries(navigationStages).map(([route,key])=>[route,read(key,runForNavigation(route))]));
        window.dispatchEvent(new CustomEvent('workbench:journey-status',{detail:{
          ...navValues((key,run)=>activityFor(run,key)?'正在执行':researchCopy(run,statusFor(run,key))),
          runId, working:navValues((key,run)=>activityFor(run,key)), states:navValues((key,run)=>navigationStateFor(run,key))
        }}));
      }
      renderStepGuides(r);
      const productProgress=active==='deep'||isProductResearch(r);
      const progressTarget=active==='deep'?deepProgress:collectionHome;
      for(const panel of progressPanels)if(panel.parentNode!==progressTarget)progressTarget.append(panel);
      const collectionPanel=byId('collectionProgressPanel');
      collectionPanel.querySelector('h2').textContent=productProgress?'单品采集与清洗进度':'品类采集与文案审核进度';
      collectionPanel.querySelector('p').textContent=productProgress
        ?'查看单品的评论、商品采集和清洗记录。'
        :'查看当前品类的文案审核、采集进度和平台状态。';
      if(active==='deep'&&r?.selected&&(r.status==='running'||dispatchActive(r)))deepProgress.open=true;
progressDisclosure.meta.textContent=!r?.selected?'尚未开始':({created:'等待执行',running:'执行中',completed:'已完成',completed_with_gaps:'已完成',cancelled:'已取消',failed:'执行失败',interrupted:'已中断',waiting_sources:'等待补充资料',waiting_scoring:'等待分析'}[r.status]||'进度明细');selectionDisclosure.meta.textContent='已确认';
renderSummaryErrors();
      const errors=journeyErrorsFor(r);
      window.dispatchEvent(new CustomEvent('workbench:journey-errors',{detail:{runId,errors:{
        ...errors, 'collection-social':errors.collection, 'collection-commerce':errors.collection
      }}}));
      // Bind every sample metric to this view, including when a wave has no data yet.
      const viewWave=isProductResearch(r)||['deep','planning'].includes(active)?2:1;
      const collectionKey='collection_wave'+viewWave;
      renderResearchSampleMetrics(byId('metrics'),r,viewWave);
      // Only the selected wave is visible; the original records remain intact.
      const progress=byId('collectionProgress');
      if([...progress.children].some(e=>e.tagName==='H3')){let group;for(const child of [...progress.children]){if(child.tagName==='H3'){group=node('div');group.dataset.uiWave=child.dataset.uiWave||(child.textContent.includes('第二')?'wave2':'wave1');progress.insertBefore(group,child);}if(group)group.append(child);}}
      const visibleWave=collectionKey==='collection_wave2'?'wave2':'wave1';
      for(const group of progress.querySelectorAll(':scope > [data-ui-wave]')){
        group.hidden=group.dataset.uiWave!==visibleWave;
        const title=group.querySelector(':scope > h3');
        if(title)title.textContent=group.dataset.uiWave==='wave2'?'单品采集记录':'品类采集记录';
      }
      const quality=byId('dataQuality'),qualityWave=visibleWave;
      for(const group of quality.querySelectorAll('[data-ui-wave]'))group.hidden=group.dataset.uiWave!==qualityWave;
      byId('dataQualityPanel').hidden=!quality.querySelector('[data-ui-wave]:not([hidden])');
      const qualityPanel=byId('dataQualityPanel');
      const commerceRoute=activeRoute()==='collection-commerce';
      qualityPanel.querySelector('h2').textContent=commerceRoute?(viewWave===2?'单品商品数据与来源':'品类商品数据与来源'):(viewWave===2?'单品数据与来源':'品类数据与来源');
      qualityPanel.querySelector('p').textContent=commerceRoute?(viewWave===2?'只展示当前单品的商品采集与来源登记。':'只展示当前品类的商品采集与来源登记。'):(viewWave===2?'只展示当前单品的评论清洗与来源登记。':'只展示研究品类的评论清洗与来源登记。');
      if(typeof renderDataQuality==='function')renderDataQuality();
      if(r&&!validRoute(hashRoute()))updateRoute(activeRoute());
      ensureDesign(r);applyResult();chooseStage();
    };
    function schedule(){if(scheduled)return;scheduled=true;requestAnimationFrame(refresh);}
    window.__workbenchJourneySchedule=schedule;
    // Business renders replace these children; observing them avoids intercepting business handlers.
    const observer=new MutationObserver(schedule);for(const id of ['runTitle','runStatus','tabs','result','stages','scopePanel','confirmSection']){const options={childList:true,subtree:id==='result'};if(id==='scopePanel'||id==='confirmSection'){options.attributes=true;options.attributeFilter=['class'];}observer.observe(byId(id),options);}
    byId('project').addEventListener('change',schedule);new MutationObserver(schedule).observe(runView,{attributes:true,attributeFilter:['class']});
    window.__workbenchJourneySnapshot=()=>{const s=getState(),r=s?.run;return{key:active,route:activeRoute(),runId:r?.id||null,status:r?.status||null,selected:r?.selected||null,selectionDecision:r?.selection_decision||r?.decision||null,panes:Object.entries(panes).map(([key,pane])=>({key,active:pane.dataset.active==='true'})),resultStage:s?.tab||null,summaryPending:summaryRequests.size,stagePending:stageAttempts.size,summaryErrorCount:summaryErrors.size+stageErrors.size};};
    navigate(validRoute(initial)?initial:'collection-social',{automatic:true,fromLocation:true});refresh();
  };
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',setup,{once:true});else setup();
})();

/* Compact task state in the navigation context. */
(() => {
  'use strict';
  const mount = () => {
    if(document.getElementById('ui-run-nav-state'))return;
    const context=document.querySelector('.ui-project-context'),summary=document.querySelector('.ui-run-summary');
    const status=document.getElementById('runStatus'),mode=document.getElementById('modeLabel'),runView=document.getElementById('runView');
    if(!context||!summary||!status||!runView)return;
    const make=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text!==undefined)el.textContent=text;return el;};
    const animateVisibility=(element,open)=>{
      if(typeof window.__workbenchUiAnimateVisibility==='function')return window.__workbenchUiAnimateVisibility(element,open);
      if(element)element.hidden=!open;
    };
    const bar=make('div','ui-run-nav-state');bar.id='ui-run-nav-state';bar.hidden=true;
    const statusIndicator=make('span','ui-run-nav-status');statusIndicator.append(status);statusIndicator.setAttribute('role','status');
    const errorIndicator=make('span','ui-run-nav-alert','接口错误');errorIndicator.hidden=true;errorIndicator.setAttribute('role','status');
    const menu=make('details','ui-run-nav-menu');menu.id='ui-run-nav-menu';
    const menuLabel=make('summary',undefined,'任务');menu.append(menuLabel);
    const panel=make('div','ui-run-nav-panel');panel.id='ui-run-nav-panel';panel.hidden=true;panel.setAttribute('aria-label','当前任务状态与操作');
    const error=document.getElementById('error'),notice=document.getElementById('runNotice'),title=document.getElementById('runTitle');
    if(error)panel.append(error);
    if(title){title.dataset.uiRunOnly='true';panel.append(title);}
    const actions=make('div','ui-run-nav-actions');actions.dataset.uiRunOnly='true';
    for(const id of ['start','resume','cancel','reload','retryComments']){const el=document.getElementById(id);if(el)actions.append(el);}
    panel.append(actions);
    const stageDetails=summary.querySelector('.ui-stage-disclosure');
    if(stageDetails){stageDetails.dataset.uiRunOnly='true';panel.append(stageDetails);}
    document.body.append(panel);
    const closeProjectPopups=()=>{
      const list=document.getElementById('ui-project-list'),create=document.getElementById('ui-project-create-toggle'),form=document.querySelector('.ui-project-create-menu');
      if(list)animateVisibility(list,false);
      if(create)create.open=false;
      if(form)animateVisibility(form,false);
      document.querySelector('.ui-project-trigger')?.setAttribute('aria-expanded','false');
    };
    const syncTaskPopup=()=>{
      animateVisibility(panel,menu.open);
      if(menu.open){closeProjectPopups();if(stageDetails&&visible(notice))stageDetails.open=true;}
    };
    menuLabel.setAttribute('aria-controls',panel.id);
    menu.addEventListener('toggle',syncTaskPopup);
    bar.append(statusIndicator);if(mode)bar.append(mode);bar.append(errorIndicator,menu);context.append(bar);
    summary.dataset.uiNavRelocated='true';
    const visible=el=>!!el&&!el.hidden&&!el.classList.contains('hidden');
    const update=()=>{
      const hasRun=visible(runView),hasError=visible(error)&&!!error.textContent.trim();
      bar.hidden=!hasRun&&!hasError;bar.dataset.hasRun=String(hasRun);
      statusIndicator.hidden=!hasRun;if(mode)mode.hidden=!hasRun;errorIndicator.hidden=!hasError;
      for(const el of panel.querySelectorAll('[data-ui-run-only]'))el.hidden=!hasRun;
      const reason=hasError?error.textContent.trim():visible(notice)?notice.textContent.trim():'';
      statusIndicator.title=[status.textContent.trim(),reason].filter(Boolean).join('：');
      statusIndicator.setAttribute('aria-label',statusIndicator.title||'当前任务状态');
      errorIndicator.title=hasError?error.textContent.trim():'';
      errorIndicator.setAttribute('aria-label',hasError?'接口错误：'+error.textContent.trim():'接口错误');
      if(bar.hidden)menu.open=false;
    };
    document.addEventListener('pointerdown',event=>{if(menu.open&&!bar.contains(event.target)&&!panel.contains(event.target)){menu.open=false;animateVisibility(panel,false);}});
    document.addEventListener('pointerdown',event=>{
      const create=document.getElementById('ui-project-create-toggle'),form=document.querySelector('.ui-project-create-menu');
      if(create?.open&&!create.contains(event.target)&&!form?.contains(event.target)){create.open=false;if(form)animateVisibility(form,false);}
    });
    document.addEventListener('keydown',event=>{if(event.key!=='Escape')return;if(menu.open){menu.open=false;animateVisibility(panel,false);menuLabel.focus();}const projectList=document.getElementById('ui-project-list');if(projectList&&!projectList.hidden){animateVisibility(projectList,false);document.querySelector('.ui-project-trigger')?.setAttribute('aria-expanded','false');document.querySelector('.ui-project-trigger')?.focus();}const createDetails=document.getElementById('ui-project-create-toggle');if(createDetails?.open){createDetails.open=false;createDetails.querySelector('summary')?.focus();}});
    const observer=new MutationObserver(update);
    for(const el of [runView,status,error,notice])if(el)observer.observe(el,{childList:true,subtree:true,attributes:true,attributeFilter:['class']});
    window.addEventListener('workbench:journey-status',update);
    window.addEventListener('workbench:journey-errors',update);
    update();
  };
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});else mount();
})();
