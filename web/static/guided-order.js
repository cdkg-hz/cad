'use strict';

const guidedSteps=['导入 STEP','一起设参数','看展开、定工序','核对下载'];
const guidedOrder={job:null,step:1,selected:null,settingsPart:null,formal:false};

function guidedResumeStep(job){
  if(job.production_ready)return 4;
  if(job.guided_settings_saved || Object.keys(job.intake?.decisions||{}).length){
    return job.parts.some(p=>p.size)?3:2;
  }
  return 1;
}
function guidedProgressKey(job){return 'fold-desk:order-steps:'+job.id;}
function guidedSaveProgress(){
  if(current?.id!==guidedOrder.job)return;
  try{localStorage.setItem(guidedProgressKey(current),JSON.stringify({step:guidedOrder.step,selected:guidedOrder.selected}));}catch{}
}
function guidedEnter(job){
  if(guidedOrder.job===job.id)return;
  let saved;
  try{saved=JSON.parse(localStorage.getItem(guidedProgressKey(job)));}catch{}
  guidedOrder.job=job.id;
  guidedOrder.step=Number.isInteger(saved?.step)&&saved.step>=1&&saved.step<=4?saved.step:guidedResumeStep(job);
  guidedOrder.selected=saved?.selected??null;
  guidedOrder.settingsPart=null;
  guidedOrder.formal=false;
}
function guidedGo(step,n=null){
  guidedOrder.step=step;
  if(n!=null)guidedOrder.selected=Number(n);
  guidedOrder.settingsPart=step===2?n:null;
  guidedSaveProgress();
  intakeState.classic=false;
  intakeState.legacy=false;
  detail();
  $('#guidedTitle')?.focus({preventScroll:true});
}
function guidedName(part){
  const name=part.part_name||part.definition_name||'';
  return guidedOrder.aliases?.get(part.n) || (
    !name || /^([a-z]{0,3})_{2,}(-\d+)?(\.st[e]?p)?$/i.test(name)
      ? guidedOrder.archivedNames?.get(part.occurrence_key)||part.kind||'零件' : name);
}
function guidedDisplayNames(job){
  const names=new Map(), aliases=new Map();
  for(const recipe of ruleSet.recipe_catalog||[]){
    if(recipe.digest!==job.source_sha256)continue;
    for(const callout of recipe.stock_callouts||[])for(const key of callout.occurrences){
      if(!names.has(key))names.set(key,callout.part_name);
      else if(names.get(key)!==callout.part_name)names.set(key,null);
    }
  }
  for(const group of job.assembly_groups||[])if(group.alias)for(const n of group.parts)aliases.set(n,group.alias);
  guidedOrder.archivedNames=names;
  guidedOrder.aliases=aliases;
}
function guidedPartLabel(p){return `#${number(p.n)} ${guidedName(p)}`;}
function guidedStageButton(label,step,style=''){
  return `<button type="button" class="btn ${style}" data-guide-step="${step}">${h(label)}</button>`;
}
function guidedReferences(job){
  if(!job.references?.length)return '';
  return `<h3>装配附属件</h3><p class="sub">按型号购买的五金选「标准件采购」，由供应商按图制作的选「按图外购」，只用来表示装配位置的选「仅作装配参考」。</p>
    <ul class="guide-refs">${job.references.map(ref=>{
      const supply=intakeRefSupply[intakeRefDisposition(ref)];
      return `<li><strong>${h(ref.name)}</strong> · 每套 ${h(ref.quantity)} 个 · ${h(supply||'待确认交付方式')}
        <button type="button" class="text-btn" data-guide-reference="${h(intakeRefId(ref))}">${supply?'查看交付记录':'选择交付方式'}</button></li>`;
    }).join('')}</ul>`;
}
function guidedHasDrawable(p){
  return p.classification==='make' && !!p.size && !p.failure_code;
}
function guidedOverview(job){
  const groups=new Map();
  for(const p of job.parts){
    const key=p.definition_id||p.occurrence_key||p.n;
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push(p);
  }
  return `<section class="panel guided-panel"><h2>识别到的零件</h2>
    <div class="guide-list">${[...groups.values()].map(ps=>{
      const p=ps[0];
      return `<div class="guide-line"><strong>${h(guidedName(p))}</strong><span>${h(ps.map(a=>'#'+number(a.n)).join('、'))}</span><span>${p.thickness!=null?h(p.thickness)+' mm · ':''}${ps.length} 个位置</span></div>`;
    }).join('')||'<p>没有可识别的实体零件。</p>'}</div>
    ${guidedReferences(job)}
    <div class="guide-footer">${guidedStageButton('设置材料和工艺',2,'primary')}</div></section>`;
}
function guidedQuestions(job,p){
  return (job.intake?.questions||[]).filter(q=>q.parts?.includes(p.n));
}
function guidedTestQuestions(job,p){
  const needsOperationChoice=p.test_cut?.issues?.some(issue=>issue.kind==='operations');
  return guidedQuestions(job,p).filter(q=>q.kind!=='operations'||needsOperationChoice);
}
function guidedPartReason(job,p){
  if(p.failure_code==='MISSING_BEND_RULE')return p.reason;
  if(p.classification==='make' && !p.material)return '待确认材料';
  if(guidedHasDrawable(p))return p.size.join(' × ')+' mm';
  return p.reason||p.kind;
}
function guidedPartJobs(job){
  const parts=job.parts;
  const p=parts.find(p=>p.n===guidedOrder.selected)||parts.find(guidedHasDrawable)||parts[0];
  if(!p)return '<section class="panel guided-panel"><p>本单没有可展开的板件。</p></section>';
  guidedOrder.selected=p.n;
  position=parts.indexOf(p);
  return `<section class="guide-work"><div class="panel guide-parts"><h2>选择零件</h2>
    ${parts.map(part=>`<button type="button" data-guide-part="${part.n}" aria-pressed="${p.n===part.n}"><strong>${h(guidedPartLabel(part))}</strong><small>${h(guidedPartReason(job,part))}</small></button>`).join('')}</div>
    <section class="panel guided-panel" id="guidePartView" aria-live="polite"><h2>${h(guidedPartLabel(p))}</h2></section></section>
    <div class="guide-footer">${guidedStageButton('核对本单并下载',4,'primary')}</div>`;
}
function guidedRenderPart(job,p){
  const el=$('#guidePartView');
  if(!el||current!==job||guidedOrder.selected!==p.n)return;
  const desired=job.intake.decisions?.[p.n]?.operations;
  const pressExcluded=Array.isArray(desired) && !desired.includes('press');
  const pending=guidedTestQuestions(job,p);
  const rows=p.processes||[];
  const press=rows.filter(r=>r.kind==='press');
  const drawable=guidedHasDrawable(p);
  const fill=p.failure_code==='MISSING_BEND_RULE' || (!p.material && p.classification==='make');
  el.innerHTML=`<h2>${h(guidedPartLabel(p))}</h2>
    ${drawable?`<p class="sub">${h(p.material)} · 厚 ${h(p.thickness)} mm · 展开 ${h(p.size.join(' × '))} mm</p>
      ${p.detailLoaded?drawing(p):'<p role="status">正在读取展开图…</p>'}
      <div class="actions guide-task-actions"><button class="btn primary" type="button" data-guide-press="${p.n}" ${p.detailLoaded && p.hole_features?.length?'':'disabled'}>${pressExcluded?'设置切割孔':'设置压铆孔'}</button>
      ${pressExcluded?`<button class="btn" type="button" data-guide-fix="${p.n}">更改本件工序范围</button>`:''}
      <button class="btn" type="button" data-guide-batch="${p.n}" ${p.detailLoaded?'':'disabled'}>批量设置工序</button>
      <button class="btn" type="button" data-guide-edit="${p.n}" ${p.detailLoaded?'':'disabled'}>编辑其他工序</button></div>
      ${p.batch_process_problem?`<p class="error">${h(p.batch_process_problem)}</p>`:''}
      ${!p.hole_features?.length&&p.detailLoaded?'<p class="sub">当前展开图没有可选择的圆孔。</p>':''}
      <p class="sub">${desired?'本件工序：'+(desired.length?h(desired.map(k=>intakeOperations[k]||k).join('、')):'无附加工序')+' · ':''}已登记压铆 ${press.length} 处${p.guided_press_pending?' · '+h(p.guided_press_problem):''}</p>`
    :`<p>${h(guidedPartReason(job,p))}</p>${fill?`<button class="btn primary" data-guide-fix="${p.n}">${p.material?'去补折弯扣除':'去补材料'}</button>`:''}`}
    ${pending.length?`<h3>本件待确认</h3><ul class="guide-pending">${pending.map(q=>`<li><button class="text-btn" type="button" ${['bend','material','operations'].includes(q.kind)?`data-guide-fix="${p.n}"`:q.kind==='press'&&drawable&&p.hole_features?.length?`data-guide-press="${p.n}"`:`data-guide-question="${h(q.id)}"`}>${h(q.title)}</button></li>`).join('')}</ul>`:''}
    <button type="button" class="text-btn" data-guide-classic="${p.n}">打开逐件工作台</button>`;
}
function guidedNeedsTemplate(job){
  return !job.process_template && job.parts.some(p=>p.classification==='make' &&
    (p.bend_count || p.bend_input_conditions?.length || p.formed_bends?.length));
}
function guidedReleaseNote(job){
  if(!job.test_cut?.total)return '';
  return `<p class="guide-release-note">第 ④ 步可下载测试切割 DXF。已展开并通过数字校验的零件，处理完识别到的工序即可下载。
    ${guidedStageButton('查看测试下载',4,'text-btn')}</p>`;
}
function guidedReleaseRequirements(job){
  const drawable=job.parts.filter(guidedHasDrawable);
  const missingSpec=drawable.filter(p=>!p.acceptance);
  const pendingScope=job.parts.filter(p=>guidedQuestions(job,p).length || p.intake_pending?.length || p.guided_press_pending);
  const pendingApproval=drawable.filter(p=>!p.signed);
  const remaining=job.parts.some(p=>p.classification==='make' && p.quality_level!=='A');
  if(!remaining)return '';
  return `<div id="guideReleaseRequirements">
    <p class="sub">${drawable.length?'可以先下载核对稿。填写资料并通过验收的零件可下载正式切割 DXF。'
      :'本版尚无已展开的板件。请先核对材料和折弯参数，再查看展开结果。'}</p>
    <ul class="guide-release-list">
      ${guidedNeedsTemplate(job)?`<li><strong>尚未选择折弯工艺模板</strong><span>使用工艺卡确认设备、模具和各道折弯扣除。</span>
        <button type="button" class="text-btn" data-guide-template>选择本单工艺模板</button></li>`:''}
      ${missingSpec.length?`<li><strong>${missingSpec.length} 件缺少加工图验收依据</strong><span>在下方对应零件的「填写验收依据」中录入图号、版次、目标尺寸和允许偏差。</span></li>`:''}
      ${pendingScope.length?`<li><strong>${pendingScope.length} 件还有工序或参数待确认</strong><span>按下表的提示逐件处理。</span></li>`:''}
      ${pendingApproval.length?`<li><strong>${pendingApproval.length} 件待核准</strong><span>本件验收通过后，可在下方核准该件。</span></li>`:''}
    </ul></div>`;
}
function guidedDeliveryStatus(job,p){
  if(p.quality_level==='A')return '正式图可下载';
  if(p.classification==='buy')return h(p.signed?'已核准':p.reason||'待核对外购明细');
  if(!guidedHasDrawable(p))return h(p.reason||'待展开');
  const questions=guidedQuestions(job,p);
  const unresolved=questions.find(q=>q.kind==='operations');
  const missingChecks=p.check_blockers || p.acceptance_result?.failures?.length;
  const lines=[];
  if(p.guided_press_pending)lines.push(`<button type="button" class="text-btn" data-guide-part="${p.n}">核对 ${p.guided_press_pending} 处压铆孔</button>`);
  if(unresolved)lines.push(`<button type="button" class="text-btn" data-guide-fix="${p.n}">确认附加工序</button>`);
  else if(questions.length)lines.push(`<button type="button" class="text-btn" data-guide-part="${p.n}">处理本件待确认项</button>`);
  const status=p.acceptance?'核对验收依据':'填写验收依据';
  lines.push(`<button type="button" class="text-btn" data-guide-requirements="${p.n}">${status}</button>`);
  if(missingChecks || p.dxf_validation_problem)lines.push(h(p.reason));
  if(!p.signed && p.reviewable && p.acceptance_result?.passed){
    lines.push(`<button type="button" class="btn" data-guide-approve="${p.n}">核准此版</button>`);
  }
  if(lines.length===1 && !p.reviewable && !missingChecks && !p.dxf_validation_problem)lines.push(h(p.reason));
  return `<div class="guide-part-status">${lines.map(line=>`<div>${line}</div>`).join('')}</div>`;
}
async function guidedChooseTemplate(job){
  const {templates}=await api('/api/process-templates');
  if(current!==job || guidedOrder.step!==4 || dialog.open)return;
  const grades=new Set(job.parts.filter(p=>p.classification==='make' && p.material).map(p=>p.material));
  const active=templates.filter(t=>t.active);
  const applicable=active.filter(t=>(!t.account || t.account===job.account) &&
    [...grades].every(grade=>grade===t.material.grade));
  const catalogLink='<a class="link" id="guideTemplateCatalog" href="#rules">打开「工艺模板与目录」</a>';
  if(!applicable.length){
    modal('选择本单工艺模板',`<p>${active.length?'没有适用于本单材料或客户的已生效折弯工艺模板。':'目前没有已生效的折弯工艺模板。'}</p>
      <p class="sub">请按工艺卡登记材料、折弯设备和模具，再新建并发布对应的模板版本。</p>
      <p>${catalogLink}</p>`,'返回工单',async()=>{});
  }else{
    modal('选择本单工艺模板',`<p class="sub">按本单工艺卡选模板。应用后会重新计算展开，尺寸和工序需按新版核对。</p>
      <label class="field">工艺模板<select id="guideTemplateSelect" required><option value="">请选择</option>
      ${applicable.map(t=>`<option value="${h(t.id)}">${h(t.name)} · V${h(t.revision)} · ${h(t.material.grade)}</option>`).join('')}
      </select></label><p>${catalogLink}</p>`,'应用模板并重算',async()=>{
      await post(jobUrl()+'/recalculate',{run:job.run,process_template_id:$('#guideTemplateSelect').value});
      await refresh();
    });
  }
  $('#guideTemplateCatalog').onclick=()=>dialog.close();
}
async function guidedReleasePartAction(job,n,action,focusAcceptance=false){
  const index=job.parts.findIndex(p=>p.n===n);
  if(index<0)return;
  await loadPart(job,index);
  if(current!==job || guidedOrder.step!==4 || dialog.open)return;
  position=index;
  await dispatch(action);
  if(focusAcceptance)$('#useAcceptance')?.focus();
}
function guidedFormalDownloads(job){
  return `${orderFiles(job,guidedReleaseRequirements(job))}<section class="panel guided-panel"><h2>逐件核对</h2><div class="tablewrap"><table class="guide-review-parts"><thead><tr>
    <th>零件</th><th>展开尺寸 mm</th><th>已改孔</th><th>已登记工序</th><th>当前状态</th></tr></thead>
    <tbody>${job.parts.map(p=>`<tr><td><button type="button" class="rowlink" data-guide-part="${p.n}">${h(guidedPartLabel(p))}</button></td>
    <td>${h(p.size?.join(' × ')||'—')}</td><td>${Object.keys(p.edit?.hole_diameters||{}).length}</td>
    <td>${h(guidedOperationSummary(p))}</td>
    <td>${guidedDeliveryStatus(job,p)}</td></tr>`).join('')}</tbody></table></div>
    ${guidedReferences(job)}
    <div class="actions guide-task-actions">${btn('整单设置','settings')}<button class="btn" data-guide-review>查看核准条件</button>
    ${job.production_ready?btn('签发并下载整单','issue','primary','download'):''}</div></section>`;
}
function guidedTestIssue(p,issue){
  let action='';
  if(issue.kind==='question'){
    action=`<button type="button" class="text-btn" data-guide-classic="${issue.part}" data-guide-question="${h(issue.question)}">处理此项</button>`;
  }else if(issue.kind==='operations'){
    action=`<button type="button" class="text-btn" data-guide-fix="${p.n}">确认工序</button>`;
  }else if(issue.kind==='checks'){
    action=`<button type="button" class="text-btn" data-guide-checks="${p.n}">核对工艺要求</button>`;
  }else if(issue.kind==='geometry'){
    action=`<button type="button" class="text-btn" data-guide-part="${p.n}">查看展开</button>`;
  }else if(['press','punch','mark'].includes(issue.kind)){
    action=`<button type="button" class="text-btn" data-guide-part="${p.n}">完善工序</button>`;
  }
  return `<li><span>${h(issue.message)}</span> ${action}
    ${issue.source?`<small class="sub">${h(issue.source)}</small>`:''}
    ${issue.sources?.length?`<details class="sub"><summary>查看识别依据</summary><ul>${issue.sources.map(source=>
      `<li>${h(source.source)} · ${h(source.detail)}</li>`).join('')}</ul></details>`:''}</li>`;
}
function guidedDownloads(job){
  const state=job.test_cut;
  const run=encodeURIComponent(job.run);
  const rows=job.parts.filter(p=>p.test_cut);
  return `<section class="panel guided-panel"><h2>测试切割 DXF</h2>
    <p class="sub">${rows.length?`${state.ready_count} / ${state.total} 件可下载。识别到的工序须先处理。`:'本单暂无自制板件。'}</p>
    ${state?.ready?`<div class="actions gap"><a class="btn primary" href="${jobUrl()}/test-dxf?run=${run}">${icon('download')}下载整单测试 DXF（ZIP）</a></div>`:''}
    ${rows.length?`<div class="tablewrap"><table class="guide-review-parts"><thead><tr><th>零件</th><th>展开尺寸 mm</th><th>测试下载</th></tr></thead>
    <tbody>${rows.map(p=>`<tr><td>${h(guidedPartLabel(p))}</td><td>${h(p.size?.join(' × ')||'—')}</td>
    <td>${p.test_cut.ready?`<a class="link" href="${jobUrl()}/parts/${p.n}/test-dxf?run=${run}">下载测试 DXF</a>`:
      `<ul class="guide-test-issues">${p.test_cut.issues.map(issue=>guidedTestIssue(p,issue)).join('')}</ul>`}</td></tr>`).join('')}</tbody></table></div>`:''}
    </section><details class="panel" id="guidedFormalDelivery" ${guidedOrder.formal?'open':''}>
    <summary>正式交付</summary><div class="stack gap">${guidedFormalDownloads(job)}</div></details>`;
}
function guidedOperationSummary(p){
  const counts=new Map();
  for(const op of p.processes||[])counts.set(op.kind,1+(counts.get(op.kind)||0));
  return [...counts].map(([k,n])=>`${processLabels[k]||k} ${n} 处`).join('、')||'—';
}
function renderGuidedOrder(job){
  guidedEnter(job);
  guidedDisplayNames(job);
  const step=guidedOrder.step;
  const old=job.needs_upgrade||job.stale;
  const paused=job.state!=='done';
  const title=guidedSteps[step-1];
  main.innerHTML=`<div class="guided-order"><header class="guide-header"><div><a class="link" href="#orders">返回订单</a><h1>${h(job.filename)}</h1>
    <p class="sub">${job.order_sets} 套 · ${job.parts.length} 个实体位置</p></div>
    <button class="btn" type="button" data-guide-classic>逐件工作台</button></header>
    <nav class="guide-steps" aria-label="拆图步骤">${guidedSteps.map((s,i)=>`<button type="button" data-guide-step="${i+1}" ${i+1===step?'aria-current="step"':''}><b>${i+1}</b><span>${s}</span></button>`).join('')}</nav>
    <div class="guide-stage"><h2 id="guidedTitle" tabindex="-1">${title}</h2>
    ${!paused&&!old&&step<4?guidedReleaseNote(job):''}
    ${paused?`<section class="panel guided-panel" role="status"><p>${h(progressText(job))}</p>${btn('取消计算','job-cancel')}</section>`:
    old?`<section class="panel guided-panel"><p>${job.stale?'本单的工艺规则已更新。':'本单使用较早版本的计算结果。'}重新计算后可继续分步操作。</p>${btn('重新计算本单','recalc','primary')} <a class="link" href="${jobUrl()}/handoff">下载已有核对稿</a></section>${step===4?issueHistory(job):''}`:
    step===1?guidedOverview(job):step===2?'<section id="guidedSettings" class="panel guided-panel" aria-live="polite">正在读取本单参数…</section>':
    step===3?guidedPartJobs(job):guidedDownloads(job)}</div></div>`;
  const wrapper=main.querySelector('.guided-order');
  const formal=$('#guidedFormalDelivery');
  if(formal)formal.ontoggle=()=>{if(formal.isConnected)guidedOrder.formal=formal.open;};
  wrapper.onclick=e=>{
    const target=e.target.closest('button');
    if(!target || target.disabled)return;
    if(target.hasAttribute('data-guide-step'))guidedGo(Number(target.dataset.guideStep));
    if(target.hasAttribute('data-guide-part'))guidedGo(3,Number(target.dataset.guidePart));
    if(target.hasAttribute('data-guide-fix'))guidedGo(2,Number(target.dataset.guideFix));
    if(target.hasAttribute('data-guide-reference')){
      const reference=target.dataset.guideReference;
      intakeState.classic=true;intakeState.legacy=false;intakeState.tab='overview';
      detail();attempt(()=>intakeAction('intake-reference',{dataset:{reference}}));
    }
    if(target.hasAttribute('data-guide-classic')||target.hasAttribute('data-guide-question')){
      const n=Number(target.dataset.guideClassic)||guidedOrder.selected;
      const q=target.dataset.guideQuestion;
      intakeState.classic=true;intakeState.legacy=false;intakeState.tab='overview';
      if(n){intakeState.initialized=true;intakeState.reference=null;intakeState.active=null;intakeSetPart(n);}
      detail();
      if(q)attempt(()=>intakeAction('intake-question',{dataset:{question:q}}));
      else if(n)attempt(()=>focusIntakePart(n,{scope:true}));
    }
    if(target.hasAttribute('data-guide-review')){
      intakeState.legacy=true;expert=true;detail();attempt(()=>loadPart(job,position));
    }
    if(target.hasAttribute('data-guide-template'))attempt(()=>guidedChooseTemplate(job));
    if(target.dataset.guideRequirements)attempt(()=>guidedReleasePartAction(job,Number(target.dataset.guideRequirements),'requirements',true));
    if(target.dataset.guideChecks)attempt(()=>guidedReleasePartAction(job,Number(target.dataset.guideChecks),'requirements'));
    if(target.dataset.guideApprove)attempt(()=>guidedReleasePartAction(job,Number(target.dataset.guideApprove),'approve'));
    if(target.dataset.guidePress)attempt(()=>openGuidedPress(job.parts[position]));
    if(target.dataset.guideBatch)attempt(()=>openBatchProcess(job.parts[position]));
    if(target.dataset.guideEdit)openEditor(job.parts[position]);
  };
  if(paused||old)return;
  if(step===2)renderGuidedSettings(job,document.getElementById('guidedSettings'),guidedOrder.settingsPart);
  if(step===3 && job.parts[position]){
    const p=job.parts[position];
    guidedRenderPart(job,p);
    if(!p.detailLoaded)attempt(async()=>{await loadPart(job,position);guidedRenderPart(job,p);});
  }
}
