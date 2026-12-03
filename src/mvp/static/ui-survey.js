/* Wave-specific questionnaires, answer-file provenance and run-owned file exports. */
(() => {
  'use strict';
  if (typeof document==='undefined' || document.documentElement.dataset.uiSurface!=='research') return;
  const el=(tag,text,cls)=>{const node=document.createElement(tag);if(text!==undefined)node.textContent=String(text);if(cls)node.className=cls;return node;};
  const button=(text,handler,cls='')=>{const node=el('button',text,cls);node.type='button';node.addEventListener('click',handler);return node;};
  const root='/api/v1/research',runPrefix=id=>root+'/runs/'+encodeURIComponent(id),qPrefix=id=>runPrefix(id)+'/questionnaire';
  const currentRun=()=>window.__workbenchResearchContext?.() || null;
  const selectedProject=()=>String(document.getElementById('project')?.value || currentRun()?.project_id || '');
  const filename=value=>String(value || '导出.txt').replace(/[\\/:*?"<>|\x00-\x1f]/g,'_').slice(0,150);
  async function request(url,options={}) {
    const response=await fetch(url,{...options,credentials:'same-origin',headers:{Accept:'application/json',...(options.body instanceof FormData?{}:options.body?{'Content-Type':'application/json'}:{}),...options.headers}});
    let value;try{value=await response.json();}catch{value={};}
    if(!response.ok)throw Error(typeof value.detail==='string'?value.detail:value.message || '操作未完成（'+response.status+'），请重试。');
    return value;
  }
  function localHref(href,runId,projectId) {
    try{const url=new URL(href,location.origin);return url.origin===location.origin&&url.pathname.startsWith(projectId?root+'/projects/'+encodeURIComponent(projectId)+'/':runPrefix(runId)+'/')&&!url.username&&!url.password?url.href:null;}catch{return null;}
  }
  function downloadLink(href,name) {const anchor=el('a');anchor.href=href;anchor.download=filename(name);document.body.append(anchor);anchor.click();anchor.remove();}
  async function archiveDownload(content,name,type='text/plain;charset=utf-8',runId=currentRun()?.id) {
    const capturedRunId=runId;
    if(!capturedRunId)throw Error('请先打开所属研究，再导出文件。');
    let blob=content instanceof Blob?content:null;
    if(!blob&&typeof content==='string'&&/^data:[^,]+,/.test(content))blob=await (await fetch(content)).blob();
    if(!blob)blob=new Blob([content],{type});
    const body=new FormData();body.append('file',blob,filename(name));
    const result=await request(runPrefix(capturedRunId)+'/exports',{method:'POST',body});
    const file=result.file || result,href=localHref(file.download_href,capturedRunId);
    if(!href)throw Error('文件已保存，但下载地址无效。请从项目文件中下载。');
    downloadLink(href,file.name || name);
    window.dispatchEvent(new CustomEvent('workbench:files-changed',{detail:{runId:capturedRunId}}));
    return file;
  }
  window.WorkbenchArchive={download:archiveDownload,open:()=>openProjectFiles()};
  const model={run:null,wave:1,epoch:0,data:null,error:'',busy:false,pendingEnabled:null,loading:false,poll:null,lastSignature:'',refreshVersion:0};
  const hosts=[];
  const surveyViews=new WeakMap();
  let filesDialog=null,selectionDialog=null;
  const context=()=>({runId:model.run?.id,projectId:String(model.run?.project_id || ''),epoch:model.epoch,wave:model.wave});
  const numberFormat=new Intl.NumberFormat('zh-CN');
  const same=ctx=>ctx.epoch===model.epoch&&ctx.runId===model.run?.id&&ctx.wave===model.wave&&(!selectedProject()||ctx.projectId===selectedProject());
  const enabled=()=>model.pendingEnabled ?? model.data?.questionnaire?.enabled ?? (model.wave===2?model.run?.settings?.survey_enabled_wave2:model.run?.settings?.survey_enabled) ?? true;
  const waveQuery=(path,wave=model.wave)=>path+(path.includes('?')?'&':'?')+'wave='+wave;
  const independentStudy = run => ['category','product'].includes(run?.settings?.research_track);
  const productSurvey = () => model.run?.settings?.research_track === 'product';
  const finishedProduct = () => productSurvey() && model.wave === 2 && Boolean(model.run.selected) &&
    model.run.mode === 'live' && !model.run.synthetic && ['completed','completed_with_gaps'].includes(model.run.status);
  const mutable=()=>model.run&&(!['running','completed','completed_with_gaps','cancelled'].includes(model.run.status)||finishedProduct())&&!['queued','running','unknown'].includes(model.run.agent_dispatch?.status)&&!model.run.agent_dispatch?.requires_reconciliation;
  const formatTime=value=>{if(!value)return '尚未导入';const date=new Date(value);return Number.isNaN(date.valueOf())?String(value):date.toLocaleString('zh-CN',{hour12:false});};
  const bytes=value=>value>=1048576?(value/1048576).toFixed(1)+' MB':value>=1024?(value/1024).toFixed(1)+' KB':value+' B';
  function dialog(title) {
    const node=el('dialog',undefined,'ui-files-dialog'),head=el('div',undefined,'ui-files-dialog-head'),body=el('div',undefined,'ui-files-dialog-body');
    head.append(el('h2',title),button('关闭',()=>node.close()));node.append(head,body);document.body.append(node);
    node.addEventListener('close',()=>node.remove(),{once:true});node.addEventListener('click',event=>{if(event.target===node)node.close();});node.showModal();
    return {node,body,head};
  }
  function notice(parent,text,error=false) {if(text)parent.append(el('p',text,error?'ui-survey-error':'ui-survey-notice'));}
  function schedulePoll() {
    clearTimeout(model.poll);model.poll=null;
    const job=model.data?.job;
    if(model.run&&enabled()&&['queued','running','generating'].includes(job?.status))model.poll=setTimeout(()=>void refresh(),2200);
  }
  async function refresh(check=false) {
    const ctx=context();if(!ctx.runId)return;const ticket=++model.refreshVersion,valid=()=>same(ctx)&&ticket===model.refreshVersion;
    model.loading=true;render();
    try{
      const data=await request(waveQuery(qPrefix(ctx.runId),ctx.wave));if(!valid())return;
      if(check&&data.source?.track_source_changes){const source=await request(waveQuery(qPrefix(ctx.runId)+'/source?check=true',ctx.wave));if(!valid())return;Object.assign(data,source);}
      model.data=data;model.error='';
    }catch(error){if(valid())model.error=error.message;}
    finally{if(valid()){model.loading=false;render();schedulePoll();}}
  }
  async function updateResearch(ctx,result) {
    if(!same(ctx))return;
    if(result?.run)model.run=result.run;
    if(typeof loadRun==='function'){await loadRun(ctx.runId);if(!same(ctx))return;}
    await refresh();
  }
  async function perform(task) {
    if(model.busy)return false;const ctx=context();if(!ctx.runId)return false;model.busy=true;model.error='';render();
    try{const result=await task(ctx);if(same(ctx))await updateResearch(ctx,result);return true;}
    catch(error){if(same(ctx))model.error=error.message;return false;}
    finally{if(same(ctx)){model.busy=false;render();}}
  }
  function setQuestionnaireEnabled(next) {
    if(model.busy||!mutable())return;
    const ctx=context(),previous=enabled();
    model.pendingEnabled=next;
    const setting=ctx.wave===2?'survey_enabled_wave2':'survey_enabled';
    void perform(ctx=>request(waveQuery(qPrefix(ctx.runId)+'/enabled',ctx.wave),{method:'PATCH',body:JSON.stringify({enabled:next})})).then(saved=>{
      if(!same(ctx))return;
      model.pendingEnabled=null;
      const confirmed=saved?next:previous;
      if(model.data?.questionnaire)model.data.questionnaire.enabled=confirmed;
      if(model.run?.settings)model.run.settings[setting]=confirmed;
      render();
    });
  }
  const surveyName = () => productSurvey() ? '单品消费者问卷' : '第二波单品问卷';
  const categorySurvey = () => model.run?.settings?.research_track === 'category';

  function questionnaireToggleTitle() {
    if(model.busy)return '正在保存问卷设置。';
    if(mutable()&&productSurvey())return '设置单品研究是否启用消费者问卷。';
    if(mutable()&&categorySurvey())return '设置品类研究是否启用消费者问卷。';
    if(mutable())return model.wave===2?'切换第二波单品研究是否启用消费者问卷。':'切换第一波品类研究是否启用消费者问卷。';
    if(model.run?.status==='running'||['queued','running','unknown'].includes(model.run?.agent_dispatch?.status))return '研究正在执行，等待本轮结束后可以切换。';
    if(['completed','completed_with_gaps','cancelled'].includes(model.run?.status))return '研究已结束，补充内容请建立新的研究版本。';
    return '当前研究暂不可修改问卷设置。';
  }
  function stateCopy() {
    if(!enabled())return model.wave===2?'本次未启用'+surveyName()+'，单品分析会继续使用商品、竞品与社交证据；重新开启后可继续收集答卷。':'本次未启用，研究继续使用已采集的电商与社交证据。';
    if(model.wave===2){
      const data=model.data || {},q=data.questionnaire || {},job=data.job;
      if(model.loading&&!model.data)return '正在读取'+surveyName()+'…';
      if(productSurvey()&&!model.run?.selected)return '确认单品研究范围后，可以生成问卷。';
      if(['queued','running','generating'].includes(job?.status))return '正在根据已选单品生成消费者问卷…';
      if(productSurvey()&&data.analysis?.status==='ready'){
        const count=data.analysis.sample_size;
        return Number.isFinite(count)?'问卷分析已完成，共 '+numberFormat.format(count)+' 份有效答卷。':'问卷分析已完成。';
      }
      if(data.source)return productSurvey()?'答卷已导入，分析结果待更新。':'已绑定该单品的真实消费者答卷；来源与导入版本保存在本次研究中。';
      if(['failed','interrupted'].includes(job?.status))return surveyName()+'生成未完成，可重新生成；已完成的单品与竞品采集会保留。';
      if(q.txt_path)return productSurvey()?'问卷已生成，等待导入回收的答卷。':'问卷已按已选单品生成。请发布、回收答卷并导入结果表，再继续单品深研。';
      return '尚未生成'+surveyName()+'。启用后可生成问卷、导入答卷，补充单品体验与改进需求。';
    }
    const data=model.data || {},q=data.questionnaire || {},job=data.job;
    if(model.loading&&!model.data)return '正在读取问卷…';
    if(['queued','running','generating'].includes(job?.status))return '正在根据本次研究范围生成问卷…';
    if(data.source)return '已绑定真实答卷，来源与导入版本保存在本次研究中。';
    if(['failed','interrupted'].includes(job?.status))return '问卷生成未完成，可重新生成；其他取证继续进行。';
    if(q.status==='awaiting_scope'||model.run?.category_scope?.status==='pending')return '确认研究范围后，自动生成本品类问卷。';
    if(q.txt_path)return '问卷已生成，等待你发布、回收并选择结果表。';
    return '尚未生成问卷；你也可以直接选择已有的匹配答卷。';
  }
  async function previewTxt(ctx) {
    const q=model.data?.questionnaire;if(!q?.txt_path)return;
    const response=await fetch(waveQuery(qPrefix(ctx.runId)+'/download',ctx.wave),{credentials:'same-origin'});if(!response.ok)throw Error('问卷预览读取失败，请重试。');
    const text=await response.text();if(!same(ctx))return;
    selectionDialog?.close();const view=dialog('消费者问卷 · 第'+(q.version || 1)+'版');selectionDialog=view.node;view.node.addEventListener('close',()=>{if(selectionDialog===view.node)selectionDialog=null;},{once:true});view.body.append(el('pre',text,'ui-survey-preview'));
  }
  function renderSource(parent,source) {
    const box=el('div',undefined,'ui-survey-source');box.append(el('strong',source.original_filename || '已绑定问卷结果表'));
    box.append(el('p','答卷第'+(source.answer_version || 1)+'版 · '+(source.valid_row_count ?? source.input_row_count ?? 0)+' 份有效样本 · '+(source.sheet_name || '默认工作表')));
    box.append(el('p','最后导入：'+formatTime(source.imported_at)));
    const paths=el('details');paths.append(el('summary','查看来源路径与归档位置'));
    paths.append(el('span','源文件：'+(source.source_path || '通过上传导入，未提供本机原路径'),'ui-survey-path'),el('span','归档副本：'+(source.snapshot_path || source.snapshot_relative_path || '已保存在本次研究'),'ui-survey-path'));
    if(source.source_path)paths.append(button('复制源路径',async()=>{try{await navigator.clipboard.writeText(source.source_path);}catch{notice(paths,'复制未完成，请选中上面的路径手动复制。',true);}}));
    box.append(paths);
    const label=el('label',undefined,'ui-survey-switch'),input=el('input');input.type='checkbox';input.checked=Boolean(source.track_source_changes);input.disabled=model.busy||source.source_kind!=='local_file';input.addEventListener('change',()=>void perform(ctx=>request(waveQuery(qPrefix(ctx.runId)+'/source/tracking',ctx.wave),{method:'PATCH',body:JSON.stringify({enabled:input.checked})})));label.append(input,el('span','跟踪源文件更新'));box.append(label);
    const descriptions={source_changed:'源文件已有更新，当前统计仍使用上次保存的版本。',source_missing:'源文件已移动或不存在，已归档的答卷仍可使用。',source_unavailable:'暂时无法读取源文件，已归档的答卷仍可使用。',unchanged:'源文件与导入版本一致。'};
    if(source.track_source_changes)notice(box,descriptions[source.source_status] || '来源追踪已开启。');
    if(source.source_status==='source_changed'){const update=button('导入源表新版本',()=>void perform(ctx=>request(waveQuery(qPrefix(ctx.runId)+'/source/reimport',ctx.wave),{method:'POST'})));update.disabled=model.busy||!mutable();box.append(update);}
    parent.append(box);
  }
  function createSurveyView(host) {
    const head=el('div',undefined,'ui-survey-head'),text=el('div');
    const title = productSurvey() ? '单品消费者问卷' : categorySurvey() ? '品类消费者问卷' : model.wave===2 ? '第二波 · 已选单品消费者问卷' : '第一波 · 品类消费者问卷';
    text.append(el('h3',title),el('p',model.wave===2?'可选的主动调研 · 围绕已确认产品收集体验、购买因素与改进需求。':'可选的主动调研，补充品类人群、使用场景与产品偏好。','ui-survey-copy'));
    const toggle=el('label',undefined,'ui-survey-switch'),input=el('input'),label=el('span');
    input.type='checkbox';
    input.setAttribute('aria-label','启用本次消费者问卷');
    input.addEventListener('change',()=>setQuestionnaireEnabled(input.checked));
    toggle.append(input,label);
    head.append(text,toggle);
    const toolbar=el('div',undefined,'ui-survey-toolbar');
    const status=el('p',undefined,'ui-survey-state');
    status.setAttribute('role','status');
    const actions=el('div',undefined,'ui-survey-actions');
    const refreshButton=button('刷新问卷',()=>void refresh(true));
    actions.append(refreshButton,button('本次研究全部文件',()=>openProjectFiles(model.run?.id)));
    toolbar.append(actions,status);
    const region=el('div',undefined,'ui-survey-content'),body=el('div',undefined,'ui-survey-content-body');
    const messages=el('div');
    region.append(body);
    host.replaceChildren(head,toolbar,region,messages);
    return {epoch:model.epoch,toggle,input,label,status,refreshButton,region,body,messages,layoutKey:null,motion:null};
  }
  function renderSurveyContent(view, content, layoutKey) {
    const {region,body}=view;
    const changed=view.layoutKey!==null&&view.layoutKey!==layoutKey;
    view.layoutKey=layoutKey;
    if(!changed){body.replaceChildren(content);return;}
    const startHeight=region.getBoundingClientRect().height;
    const previousExit=region.querySelector('.ui-survey-content-exit');
    const bodyOpacity=body.hasChildNodes()?Number(getComputedStyle(body).opacity):0;
    const exitOpacity=previousExit?Number(getComputedStyle(previousExit).opacity):0;
    const visibleLayer=exitOpacity>bodyOpacity?previousExit:body;
    const outgoingOpacity=Math.max(bodyOpacity,exitOpacity);
    view.motion?.cancel();
    if(!region.getClientRects().length||matchMedia('(prefers-reduced-motion:reduce)').matches||!region.animate){
      body.replaceChildren(content);
      return;
    }
    // Keep the fading controls out of the tab order and the height calculation.
    const outgoing=el('div',undefined,'ui-survey-content-body ui-survey-content-exit');
    outgoing.setAttribute('aria-hidden','true');
    outgoing.inert=true;
    if(outgoingOpacity>0){
      outgoing.append(...visibleLayer.childNodes);
      region.append(outgoing);
    }
    body.replaceChildren(content);
    const endHeight=body.getBoundingClientRect().height,style=getComputedStyle(region);
    const easeOut=style.getPropertyValue('--ui-ease-out').trim()||'ease-out';
    const easeIn=style.getPropertyValue('--ui-ease-in').trim()||'ease-in';
    const exitDuration=outgoingOpacity>0?100:0;
    const resizeDuration=endHeight>startHeight?240:180;
    const enterDelay=exitDuration+(endHeight>startHeight?120:0);
    region.dataset.motion='';
    const animations=[region.animate([{height:startHeight+'px'},{height:endHeight+'px'}],{
      duration:resizeDuration,delay:exitDuration,easing:easeOut,fill:'both'
    })];
    if(exitDuration)animations.push(outgoing.animate([{opacity:outgoingOpacity},{opacity:0}],{duration:exitDuration,easing:easeIn,fill:'forwards'}));
    if(endHeight){
      body.inert=true;
      animations.push(body.animate([{opacity:0},{opacity:1}],{duration:140,delay:enterDelay,easing:easeOut,fill:'both'}));
    }
    const motion={cancel(){
      animations.forEach(animation=>animation.cancel());
      outgoing.remove();
      body.inert=false;
      delete region.dataset.motion;
      if(view.motion===motion)view.motion=null;
    }};
    view.motion=motion;
    void Promise.all(animations.map(animation=>animation.finished)).then(()=>motion.cancel(),()=>{});
  }
  function render() {
    const active=enabled();
    for(const host of hosts){
      const hostWave=Number(host.dataset.uiSurveyWave || 1);
      host.hidden=!model.run||independentStudy(model.run)||hostWave!==model.wave||productSurvey()!==(host.dataset.uiSurveyHome==='product');
      let view=surveyViews.get(host);
      if(host.hidden){
        if(view){view.motion?.cancel();host.replaceChildren();surveyViews.delete(host);}
        continue;
      }
      if(view?.epoch!==model.epoch){
        view?.motion?.cancel();
        view=createSurveyView(host);
        surveyViews.set(host,view);
      }
      const {toggle,input,label,status,refreshButton,messages}=view;
      input.checked=active;
      input.disabled=model.busy||!mutable();
      toggle.toggleAttribute('data-saving',model.pendingEnabled!==null);
      input.title=questionnaireToggleTitle();
      toggle.title=input.title;
      const labelText=active?'已开启':'未启用';
      if(label.textContent!==labelText)label.textContent=labelText;
      const stateText=stateCopy();
      if(status.textContent!==stateText)status.textContent=stateText;
      refreshButton.disabled=model.loading||model.busy;
      const content=document.createDocumentFragment();
      const actions=el('div',undefined,'ui-survey-actions'),q=model.data?.questionnaire || {},busyJob=['queued','running','generating'].includes(model.data?.job?.status);
      const hasPreview=active&&Boolean(q.txt_path);
      const canGenerate=active&&!busyJob&&model.run.category_scope?.status!=='pending'&&(model.wave===1||Boolean(model.run.selected));
      const hasSource=active&&Boolean(model.data?.source);
      if(active){
        if(hasPreview){
          const preview=button('预览问卷',()=>{const ctx=context();previewTxt(ctx).catch(error=>{if(same(ctx)){model.error=error.message;render();}});});preview.disabled=model.busy;actions.append(preview);
          const download=el('a','下载问卷 TXT','ui-survey-link');download.href=waveQuery(qPrefix(model.run.id)+'/download');download.download=categorySurvey()?'品类消费者问卷.txt':model.wave===2?surveyName()+'.txt':'第一波问卷导入.txt';actions.append(download);
        }
        if(canGenerate&&!hasSource){
          const generate=button(q.txt_path?'重新生成问卷':model.wave===2?'生成单品问卷':'生成问卷',()=>void perform(ctx=>request(waveQuery(qPrefix(ctx.runId)+'/generate'+(q.txt_path?'?refresh=true':''),ctx.wave),{method:'POST'})));generate.disabled=model.busy||!mutable();actions.append(generate);
        }
        const choose=button(productSurvey()?'导入问卷结果表':model.wave===2?'选择单品问卷结果表':'选择问卷结果表',()=>void chooseAnswers(),'ui-survey-primary');choose.disabled=model.busy||!mutable()||(model.wave===2&&!q.txt_path);choose.title=model.wave===2&&!q.txt_path?'请先生成'+surveyName()+'，再选择答卷表。':mutable()?'选择回收后的 Excel 或 CSV 结果表':'请在研究等待时选择结果表；已结束研究可建立新版本。';actions.append(choose);
        const analysisHref=productSurvey()&&model.data?.analysis?.status==='ready'&&localHref(model.data.analysis.preview_href,model.run.id);
        if(analysisHref){
          const report=el('a','查看问卷分析','ui-survey-link');
          report.href=analysisHref;report.target='_blank';report.rel='noopener';
          actions.append(report);
        }
        content.append(actions);
      }
      if(hasSource)renderSource(content,model.data.source);
      if(active&&q.notice)notice(content,q.notice);if(active&&q.scope_current===false)notice(content,'研究范围已变化，请重新生成当前范围的问卷。');
      if(active&&['failed','interrupted'].includes(model.data?.job?.status))notice(content,model.data.job.error?.message || model.data.job.error || model.data.job.message);
      if(model.run&&!mutable()&&active&&!hasSource)notice(content,model.run.status==='running'?'研究正在执行，等待本轮结束后即可选择答卷。':'本研究已结束，补充答卷请建立新的研究版本。');
      messages.replaceChildren();
      if(model.error)notice(messages,model.error,true);
      renderSurveyContent(view,content,[active,hasPreview,canGenerate,hasSource].join(':'));
    }
  }
  async function chooseAnswers() {
    if(model.busy||!mutable())return;const ctx=context();model.busy=true;model.error='';render();
    try{const preview=await request(waveQuery(qPrefix(ctx.runId)+'/select-file',ctx.wave),{method:'POST'});if(!same(ctx)||preview.cancelled)return;showSelection(preview,ctx);}
    catch(error){if(same(ctx))model.error=error.message;}
    finally{if(same(ctx)){model.busy=false;render();}}
  }
  function showSelection(preview,ctx) {
    if(!same(ctx))return;selectionDialog?.close();
    const view=dialog('选择问卷结果表'),selection=el('div');selectionDialog=view.node;let data=preview,version=0,busy=false,selectionError='';
    view.node.addEventListener('close',()=>{if(selectionDialog===view.node)selectionDialog=null;},{once:true});view.body.append(selection);
    const draw=()=>{
      selection.replaceChildren(el('strong',data.filename),el('p',data.source_path,'ui-survey-path'));
      const label=el('label','答卷工作表'),sheet=el('select');sheet.setAttribute('aria-label','答卷工作表');for(const name of data.sheets || []){const option=el('option',name);option.value=name;option.selected=name===data.sheet_name;sheet.append(option);}sheet.disabled=busy;label.append(sheet);selection.append(label);
      sheet.addEventListener('change',async()=>{const ticket=++version;busy=true;const wanted=sheet.value;selectionError='';draw();try{const next=await request(waveQuery(qPrefix(ctx.runId)+'/selections/'+encodeURIComponent(data.selection_id)+'?sheet_name='+encodeURIComponent(wanted),ctx.wave));if(!same(ctx)||!view.node.open||ticket!==version)return;data=next;}catch(error){if(same(ctx)&&view.node.open&&ticket===version)selectionError=error.message;}finally{if(same(ctx)&&view.node.open&&ticket===version){busy=false;draw();}}});
      notice(selection,'预览前 '+(data.rows || []).length+' 行；确认每道题对应的结果列后导入。多选、排序题可按住 Ctrl 选择多个结果列；整题存在同一列时只选择该列。');
      const scroll=el('div',undefined,'ui-files-scroll'),table=el('table',undefined,'ui-files-table'),thead=el('thead'),heading=el('tr'),columns=data.columns || [];
      for(const column of columns)heading.append(el('th',column.label || column.key));thead.append(heading);table.append(thead);const tbody=el('tbody');for(const row of data.rows || []){const tr=el('tr');for(const column of columns)tr.append(el('td',row[column.key] ?? ''));tbody.append(tr);}table.append(tbody);scroll.append(table);selection.append(scroll);
      const mapping=el('div',undefined,'ui-survey-mapping'),controls=[];
      const questions=data.questions?.length?data.questions:[{id:'id',title:'匿名答卷编号'},{id:'age',title:'年龄'},{id:'occupation',title:'职业'},{id:'premium',title:'溢价意愿'},{id:'category_preferences',title:'品类偏好'},{id:'pain_points',title:'反馈问题'},{id:'purchase_factors',title:'购买因素'}];
      for(const question of questions){
        const suggested=data.suggested_mapping?.[question.id],full=(model.data?.questionnaire?.questions || []).find(item=>item.id===question.id) || question;
        const rows=question.type==='matrix'?(full.rows || Object.keys(suggested || {})):null;
        const addControl=(row=null)=>{
          const recommendation=row?suggested?.[row]:suggested,multi=!row&&['multiple','ranking'].includes(question.type),id='survey-map-'+question.id+'-'+controls.length+'-'+ctx.epoch;
          const title=el('label',(question.title || question.id)+(row?' · '+row:''));title.htmlFor=id;const select=el('select');select.id=id;select.setAttribute('aria-label','题目列：'+(question.title || question.id)+(row?' · '+row:''));select.multiple=multi;select.disabled=busy;
          if(!multi){const blank=el('option','暂不绑定');blank.value='';select.append(blank);}
          const values=Array.isArray(recommendation)?recommendation:[recommendation];
          for(const column of columns){const option=el('option',column.label || column.key);option.value=column.key;option.selected=values.includes(column.key);select.append(option);}mapping.append(title,select);controls.push({question,select,row});
        };
        if(rows?.length)for(const row of rows)addControl(row);else addControl();
      }
      selection.append(mapping);const track=el('label',undefined,'ui-survey-switch'),checkbox=el('input');checkbox.type='checkbox';checkbox.checked=true;track.append(checkbox,el('span','跟踪源文件更新'));selection.append(track);
      const actions=el('div',undefined,'ui-survey-actions'),confirm=button(busy?'正在读取…':'确认导入结果表',async()=>{
        if(busy||!same(ctx))return;busy=true;confirm.disabled=true;confirm.textContent='正在校验并保存…';const chosen={};
        for(const {question,select,row} of controls){const values=Array.from(select.selectedOptions).map(option=>option.value).filter(Boolean);if(!values.length)continue;if(row){chosen[question.id]??={};chosen[question.id][row]=values[0];}else chosen[question.id]=select.multiple&&values.length>1?values:values[0];}
        try{const result=await request(waveQuery(qPrefix(ctx.runId)+'/import',ctx.wave),{method:'POST',body:JSON.stringify({selection_id:data.selection_id,sheet_name:data.sheet_name,mapping:chosen,track_source_changes:checkbox.checked})});if(!same(ctx))return;view.node.close();await updateResearch(ctx,result);}
        catch(error){if(same(ctx)&&view.node.open)notice(selection,error.message,true);}
        finally{if(same(ctx)&&view.node.open){busy=false;confirm.disabled=false;confirm.textContent='确认导入结果表';}}
      },'ui-survey-primary');confirm.disabled=busy;actions.append(confirm,button('取消',()=>view.node.close()));selection.append(actions);if(selectionError)notice(selection,selectionError,true);
    };draw();
  }
  async function openProjectFiles(preferredRunId) {
    const projectId=selectedProject();if(!projectId)return;
    filesDialog?.close();const view=dialog('项目文件'),ctxProject=projectId;filesDialog=view.node;
    const alive=()=>view.node.open&&selectedProject()===ctxProject;let requestVersion=0,currentId=preferredRunId || model.run?.id || '',payload=null;
    const message=el('p','正在读取项目文件…','ui-survey-notice'),error=el('p',undefined,'ui-survey-error'),directory=el('p',undefined,'ui-survey-path');
    const toolbar=el('div',undefined,'ui-files-toolbar'),runField=el('div',undefined,'ui-files-field'),runSelect=el('select');runSelect.setAttribute('aria-label','选择研究文件夹');runField.append(el('label','研究记录'),runSelect);
    const categoryField=el('div',undefined,'ui-files-field'),category=el('select');category.setAttribute('aria-label','文件类型');for(const [value,label] of [['all','全部类型'],['sheet','表格'],['document','文档'],['chart','图表'],['survey','消费者问卷'],['chat','聊天产物'],['process','过程数据']]){const option=el('option',label);option.value=value;category.append(option);}categoryField.append(el('label','文件类型'),category);
    const search=el('input');search.type='search';search.placeholder='搜索文件名或路径';search.setAttribute('aria-label','搜索项目文件');
    const history=el('label',undefined,'ui-survey-switch'),includeHistory=el('input');includeHistory.type='checkbox';includeHistory.checked=true;history.append(includeHistory,el('span','显示历史版本'));
    toolbar.append(runField,categoryField,history);const actions=el('div',undefined,'ui-survey-actions'),open=button('打开文件夹',async()=>{const rid=currentId;if(!rid||rid==='__project__'||!alive())return;try{await request(runPrefix(rid)+'/files/open-folder',{method:'POST'});}catch(cause){if(alive())error.textContent=cause.message;}}),reload=button('刷新文件',()=>void loadFiles());actions.append(open,reload);
    const list=el('div',undefined,'ui-files-scroll');view.body.append(message,toolbar,search,directory,actions,error,list);
    const paint=()=>{
      list.replaceChildren();const files=payload?.files || [],term=search.value.toLocaleLowerCase(),filter=category.value;
      const filtered=files.filter(file=>{const path=file.relative_path || file.name || '',extension=path.split('.').at(-1).toLowerCase(),group=file.group || '',historical=file.current===false||group==='历史版本'||file.status==='historical';if(!includeHistory.checked&&historical)return false;if(term&&!path.toLocaleLowerCase().includes(term))return false;return filter==='all'||filter==='sheet'&&['xlsx','xls','csv','tsv'].includes(extension)||filter==='document'&&['docx','pdf','md','txt','html'].includes(extension)||filter==='chart'&&['png','jpg','jpeg','svg','webp'].includes(extension)||filter==='survey'&&(group.includes('问卷')||/questionnaire|survey/i.test(path))||filter==='chat'&&(group.includes('聊天')||path.startsWith('chat/'))||filter==='process'&&group==='过程数据';});
      message.textContent=(payload?'已保存 '+files.length+' 个文件，当前显示 '+filtered.length+' 个。':'暂无文件。');
      if(!filtered.length){notice(list,'当前条件下没有文件。研究生成的资料会自动保存在这里。');return;}
      const table=el('table',undefined,'ui-files-table'),head=el('thead'),tr=el('tr');for(const label of ['文件','分组','大小'])tr.append(el('th',label));head.append(tr);table.append(head);const body=el('tbody');
      for(const file of filtered){const row=el('tr'),name=el('td'),href=localHref(file.download_href,currentId,currentId==='__project__'?ctxProject:null);if(href){const link=el('a',file.name);link.href=href;link.download=file.name;name.append(link);}else name.append(el('span',file.name));name.append(el('small',file.relative_path));row.append(name,el('td',file.group || '过程数据'),el('td',bytes(file.size || 0)));body.append(row);}table.append(body);list.append(table);
    };
    const loadFiles=async()=>{const rid=runSelect.value || currentId;if(!rid)return;const ticket=++requestVersion;currentId=rid;payload=null;list.replaceChildren();reload.disabled=true;open.disabled=true;message.textContent='正在读取归档文件…';error.textContent='';try{const result=await request(rid==='__project__'?root+'/projects/'+encodeURIComponent(ctxProject)+'/files':runPrefix(rid)+'/files');if(!alive()||ticket!==requestVersion)return;payload=result;directory.textContent=(rid==='__project__'?'项目文件夹：':'研究文件夹：')+result.directory;paint();}catch(cause){if(alive()&&ticket===requestVersion)error.textContent=cause.message;}finally{if(alive()&&ticket===requestVersion){reload.disabled=false;open.disabled=rid==='__project__';}}};
    runSelect.addEventListener('change',()=>void loadFiles());for(const control of [category,includeHistory])control.addEventListener('change',paint);search.addEventListener('input',paint);
    const changed=event=>{if(alive()&&event.detail?.runId===currentId)void loadFiles();};window.addEventListener('workbench:files-changed',changed);
    view.node.addEventListener('close',()=>{window.removeEventListener('workbench:files-changed',changed);if(filesDialog===view.node)filesDialog=null;},{once:true});
    try{const project=await request(root+'/projects/'+encodeURIComponent(projectId)+'/files');if(!alive())return;const shared=el('option','项目公共资料 · 企业与市场上传文件');shared.value='__project__';runSelect.append(shared);for(const run of project.runs || []){const id=run.id || run.run_id,option=el('option',(run.category || '研究')+' · '+formatTime(run.created_at)+' · '+id.slice(0,8));option.value=id;runSelect.append(option);}if(Array.from(runSelect.options).some(option=>option.value===currentId))runSelect.value=currentId;else currentId=runSelect.value;directory.textContent='项目文件夹：'+project.directory;if(currentId)await loadFiles();else{message.textContent='项目文件夹已建立。开始研究后，过程资料会自动保存在这里。';open.disabled=true;reload.disabled=true;}}
    catch(cause){if(alive())error.textContent=cause.message;}
  }
  function sync(run) {
    if(run?.settings?.research_track==='product')run=null;
    if(run&&selectedProject()&&String(run.project_id)!==selectedProject())run=null;
    const nextWave=run?.selected||run?.settings?.research_track==='product'?2:1,changed=(run?.id || null)!==(model.run?.id || null),waveChanged=nextWave!==model.wave;model.run=run;model.wave=nextWave;
    if(changed||waveChanged){model.epoch++;model.data=null;model.error='';model.busy=false;model.pendingEnabled=null;model.loading=false;clearTimeout(model.poll);for(const node of document.querySelectorAll('dialog.ui-files-dialog[open]')){node.close();node.remove();}selectionDialog=null;filesDialog=null;render();if(run&&!independentStudy(run))void refresh(true);}
    else render();
  }
  function setup() {
    for(const host of document.querySelectorAll('[data-ui-survey-home]')){host.classList.add('ui-survey-card');hosts.push(host);}
    const menu=document.getElementById('ui-utility-panel');
    if(menu){const entry=button('项目文件',()=>{menu.hidden=true;document.querySelector('.ui-utility-toggle')?.setAttribute('aria-expanded','false');void openProjectFiles();},'ui-nav-item');entry.setAttribute('aria-label','项目文件');menu.append(entry);}
    window.addEventListener('workbench:research-context',event=>sync(event.detail?.run || null));
    document.getElementById('project')?.addEventListener('change',()=>{if(model.run&&String(model.run.project_id)!==selectedProject())sync(null);else filesDialog?.close();});
    window.addEventListener('workbench:journey',event=>{if(['brief','collection','deep'].includes(event.detail?.key)&&model.run&&!independentStudy(model.run)){const signature=model.run.id+':'+model.run.updated_at+':'+event.detail.key;if(signature!==model.lastSignature){model.lastSignature=signature;void refresh(true);}}});
    window.addEventListener('pagehide',()=>clearTimeout(model.poll));sync(currentRun());
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',setup,{once:true});else setup();
})();
