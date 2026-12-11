'use strict';

const assemblyCategories={sheet:'板件与疑似板件',purchase:'采购候选与已确认件',outsource:'外协候选与已确认件',other:'其他实体'};
const assemblySharedKinds=new Set(['material','supply','operations','bend']);
const assemblyIndexes=new WeakMap();
const assemblyState={};

function resetAssemblyWorkspace(id){
  Object.assign(assemblyState,{id,mode:null,job:null,group:null,anchor:null,member:null,reference:null,focus:null,detail:false,
    search:'',categories:new Set(['sheet']),kinds:new Set(),dim:true,materialParts:new Set(),
    material:'',evidence:'',preview:false,error:'',conflicts:[],aliasEdit:null,busy:false,scroll:0});
}

function assemblyDefaultView(job){
  if(job.state!=='done'||!job.assembly_groups?.length)return false;
  const positions=job.source_inventory?.solid_position_count??job.solid_count??new Set(job.parts.filter(p=>
    (p.forming_parent??p.n)===p.n&&(p.source_n??p.n)===p.n&&(p.view_source_n??p.n)===p.n).map(p=>p.n)).size;
  return positions>=100;
}

function assemblyUsesGroups(job){
  if(job.id!==assemblyState.id)resetAssemblyWorkspace(job.id);
  if(job.state==='processing')return assemblyState.mode==='groups'&&!!assemblyState.job;
  if(job.state!=='done'||!job.assembly_groups?.length)return false;
  assemblyState.job=job;
  assemblyState.mode??=assemblyDefaultView(job)?'groups':'individual';
  return assemblyState.mode==='groups';
}

function assemblyQuestionParts(question,group,n){
  if(!group||!assemblySharedKinds.has(question.kind)||!group.parts.includes(n)||!question.parts.includes(n))return [n];
  const members=new Set(group.parts);
  return question.parts.filter(part=>members.has(part));
}

function assemblySupplyUnit(question,n,{parts,bySupplyUnit}=assemblyIndex()){
  if(question.kind!=='supply'||question.revision||!question.parts.includes(n))return null;
  const id=parts.get(n)?.supply_unit;
  const positions=bySupplyUnit.get(id);
  if(!positions||positions.length<2)return null;
  const eligible=new Set([...question.parts,...(question.compatible_parts||[])]);
  return {id,positions,parts:positions.filter(part=>eligible.has(part))};
}

function assemblyIndex(job=assemblyState.job){
  if(!assemblyIndexes.has(job)){
    const groups=new Map(job.assembly_groups.map(g=>[g.id,g]));
    const parts=new Map(job.parts.map(p=>[p.n,p]));
    const byPart=new Map(), pending=new Set(), byKind=new Map(), bySupplyUnit=new Map();
    for(const group of groups.values()){
      for(const n of group.parts)byPart.set(n,group);
      for(const n of group.material_parts)pending.add(n);
    }
    for(const q of intakeQuestions(job)){
      if(!byKind.has(q.kind))byKind.set(q.kind,[]);
      byKind.get(q.kind).push(q);
    }
    for(const part of parts.values()){
      if(!part.supply_unit)continue;
      if(!bySupplyUnit.has(part.supply_unit))bySupplyUnit.set(part.supply_unit,[]);
      bySupplyUnit.get(part.supply_unit).push(part.n);
    }
    assemblyIndexes.set(job,{groups,parts,byPart,pending,byKind,bySupplyUnit});
  }
  return assemblyIndexes.get(job);
}

function assemblyPosition(n){return `#${number(n)}`;}
function assemblyGroupName(group){return group.alias||group.title;}
function assemblyGroupFacts(group,parts){
  let quantity=0;
  const materials=new Set(),thicknesses=new Set(),bendCounts=new Set();
  for(const n of group.parts){
    const part=parts.get(n);
    quantity+=part?.per_set||1;
    materials.add(part?.material||'材料未登记');
    thicknesses.add(part?.thickness>0?`板厚 ${part.thickness} mm`:'板厚未知');
    const measured=part?.bend_count??part?.bends?.length;
    const bends=measured>0?measured:part?.formed_bends?.length||((part?.size||part?.kind==='平板')?(measured??0):null);
    bendCounts.add(bends==null?'折弯数未知':`${bends} 道折弯`);
  }
  const common=(values,alternative)=>values.size===1?[...values][0]:alternative;
  return [`${quantity} 件/套`,common(materials,'材料各异'),common(thicknesses,'板厚各异'),common(bendCounts,'折弯数各异')];
}

function assemblyButton(text,action,attributes='',style='text-btn'){
  return `<button type="button" class="${style}" data-assembly-action="${action}" ${attributes}>${h(text)}</button>`;
}

function assemblyWorkspace(){
  return `<div id="assemblyWorkspace" class="assembly-workspace">
    <div class="assembly-grid">
      <section class="intake-pane assembly-model" aria-labelledby="assemblyModelTitle">
        <header class="intake-pane-head"><h2 id="assemblyModelTitle">装配模型</h2><div class="actions">
          <label class="check"><input id="assemblyDim" type="checkbox" ${assemblyState.dim?'checked':''}>淡化其他零件</label>
          ${assemblyButton('恢复全景','reset-view')}</div></header>
        <div class="intake-board"><canvas id="assemblyCanvas" tabindex="0" aria-label="STEP 装配模型，拖动旋转，滚轮缩放，点击选择零件"></canvas></div>
        <div class="assembly-model-caption"><p id="assemblySelection" aria-live="polite"></p><p id="assemblyModelStatus" class="meta" role="status"></p></div>
        <section id="assemblyMaterial" class="assembly-material" aria-labelledby="assemblyMaterialTitle"></section>
      </section>
      <section class="intake-pane assembly-groups" aria-labelledby="assemblyGroupTitle">
        <header class="intake-pane-head"><h2 id="assemblyGroupTitle">装配分组</h2><span id="assemblyGroupCount" class="meta"></span></header>
        <div class="intake-tree-tools"><input type="search" id="assemblySearch" value="${h(assemblyState.search)}"
          aria-label="按原名称、别名或位置查找" placeholder="按原名称、别名或位置查找"></div>
        <div id="assemblyGroupList" class="assembly-group-list"></div>
        <div id="assemblyMembers" class="assembly-members"></div>
      </section>
      <section class="intake-pane assembly-questions" aria-labelledby="assemblyQuestionTitle">
        <header class="intake-pane-head"><h2 id="assemblyQuestionTitle">待确认信息</h2></header>
        <div id="assemblyQuestions"></div>
      </section>
    </div>
    <section id="assemblyPartDetails" class="assembly-part-details" aria-labelledby="assemblyPartTitle" ${assemblyState.detail?'':'hidden'}>
      <header><h2 id="assemblyPartTitle" tabindex="-1">逐件预览与处理</h2>${assemblyButton('收起逐件预览','close-details')}</header>
      <div class="assembly-detail-grid"><section id="intakeViewer" class="intake-pane" aria-label="零件预览"></section>
      <section id="intakeAnswers" class="intake-pane" aria-label="确认问题与工艺"></section></div>
    </section>
  </div>`;
}

function assemblySearchMatch(part,term){
  if(!part)return false;
  const position=term.match(/^#?0*(\d+)$/u);
  return position&&Number(position[1])===part.n||[intakeTitle(part),part.definition_name,part.occurrence_name,
    part.occurrence,part.instance,...(part.assembly_path||[])].some(value=>String(value??'').toLowerCase().includes(term));
}

function assemblyGroupList(){
  const list=$('#assemblyGroupList');
  const {groups,parts,byKind}=assemblyIndex();
  const term=assemblyState.search.trim().toLowerCase();
  const categories=new Map(Object.keys(assemblyCategories).map(key=>[key,[]]));
  let matches=0;
  for(const group of groups.values()){
    if(term&&![group.title,group.alias].some(value=>String(value??'').toLowerCase().includes(term))&&
       !group.parts.some(n=>assemblySearchMatch(parts.get(n),term)))continue;
    categories.get(Object.hasOwn(assemblyCategories,group.category)?group.category:'other').push(group);
    matches++;
  }
  const job=assemblyState.job;
  const references=(job.references||[]).filter(ref=>!term||[ref.name,...(ref.path||[]),...(ref.paths||[]).flat()].some(value=>String(value).toLowerCase().includes(term)));
  const pendingRefs=new Set((byKind.get('attachment')||[]).map(q=>q.id));
  $('#assemblyGroupCount').textContent=`${matches} / ${groups.size} 组`;
  list.innerHTML=[...categories].filter(([,rows])=>rows.length).map(([category,rows])=>`<details data-assembly-category="${category}" ${term||assemblyState.categories.has(category)?'open':''}>
    <summary>${assemblyCategories[category]} <span>${rows.length} 组</span></summary><ul>${rows.map(group=>`
      <li><button type="button" class="assembly-group-option intake-part" data-assembly-action="group" data-group="${h(group.id)}" aria-pressed="${assemblyState.group===group.id&&assemblyState.reference===null}">
        <canvas data-assembly-thumb="${group.parts[0]}" aria-hidden="true"></canvas><span><strong>${h(assemblyGroupName(group))}</strong>
        ${group.alias?`<small>原名 ${h(group.title)}</small>`:''}<small>${h(assemblyGroupFacts(group,parts).join(' · '))}</small>
        <small>${group.parts.length} 个位置${group.material_parts.length?` · ${group.material_parts.length} 个待补材料`:''}</small></span>
      </button></li>`).join('')}</ul></details>`).join('')+ (references.length?`
    <details data-assembly-category="references" ${term||assemblyState.categories.has('references')?'open':''}>
      <summary>非实体附属项 <span>${references.length} 项</span></summary>
      <ul>${references.map(ref=>`<li><button class="intake-part" type="button" data-assembly-action="reference" data-ref="${h(intakeRefId(ref))}"
        aria-pressed="${assemblyState.reference===intakeRefId(ref)}"><span><strong>${h(ref.name)}</strong><small>${h(ref.quantity)} 个/套</small></span>
        ${pendingRefs.has(intakeRefId(ref))?'<span class="intake-dot" aria-label="待确认"></span>':''}</button></li>`).join('')}</ul></details>`:'');
  if(!matches&&!references.length)list.innerHTML='<p class="intake-empty">没有匹配的分组或附属项。</p>';
  for(const el of list.querySelectorAll('[data-assembly-category]')){
    el.addEventListener('toggle',()=>{
      if(term||!el.isConnected)return;
      if(el.open)assemblyState.categories.add(el.dataset.assemblyCategory);
      else assemblyState.categories.delete(el.dataset.assemblyCategory);
    });
  }
  list.scrollTop=assemblyState.scroll;
}

function assemblyMembers(){
  const area=$('#assemblyMembers');
  const {groups,parts}=assemblyIndex();
  const group=groups.get(assemblyState.group);
  if(!group||assemblyState.reference){area.innerHTML='';return;}
  const pending=new Set(group.material_parts);
  const busy=assemblyState.busy||current.state!=='done';
  const draft=assemblyState.aliasEdit;
  const all=pending.size&&group.material_parts.every(n=>assemblyState.materialParts.has(n));
  const term=assemblyState.search.trim().toLowerCase();
  const members=group.parts.map(n=>parts.get(n)).filter(Boolean);
  if(term)members.sort((a,b)=>Number(assemblySearchMatch(b,term))-Number(assemblySearchMatch(a,term)));
  const before=area.querySelector('ul')?.scrollTop||0;
  area.innerHTML=`<div class="assembly-member-head"><div><h3>${h(assemblyGroupName(group))}</h3><p class="meta">${group.parts.length} 个位置</p></div>
    ${assemblyButton(group.alias?'修改工单别名':'设置工单别名','alias-open',busy?'disabled':'')}</div>
    ${draft?.group===group.id?`<form id="assemblyAliasForm" class="assembly-alias-form">
      <label class="field">本单别名<input id="assemblyAlias" maxlength="100" value="${h(draft.value)}" placeholder="留空可清除别名" ${busy?'disabled':''}></label>
      <p class="error" role="alert">${h(draft.error)}</p>
      ${draft.reviewAlias!==null?`<p class="meta">当前别名 ${h(draft.reviewAlias||'未设置')}</p>
        ${assemblyButton('已核对当前别名','alias-review',busy?'disabled':'')}`:''}
      <div class="actions"><button type="submit" class="btn primary" ${busy||draft.reviewAlias!==null?'disabled':''}>保存别名</button>
      ${assemblyButton('取消','alias-close',busy?'disabled':'')}</div></form>`:''}
    ${pending.size?`<div class="assembly-material-tools"><span>待补材料 ${pending.size} 个位置</span>
      ${assemblyButton(all?'取消勾选本组':'勾选本组待补材料','material-group',busy?'disabled':'')}</div>`:''}
    <ul aria-label="组内位置">${members.map(part=>`<li data-member-row="${part.n}">
      ${assemblyButton(`${assemblyPosition(part.n)} 定位`,'member',`data-part="${part.n}" title="${h(intakeTitle(part))}" aria-label="${assemblyPosition(part.n)} ${h(intakeTitle(part))}，在模型中定位" aria-pressed="${assemblyState.member===part.n}"`,'assembly-member-position')}
      <span class="assembly-member-name" title="${h(intakeDescription(part))}">${h(intakeTitle(part))}</span>
      ${assemblyButton('逐件处理','member-details',`data-part="${part.n}" aria-label="逐件处理 ${assemblyPosition(part.n)}" ${current.state==='done'?'':'disabled'}`)}
      ${pending.has(part.n)?`<label class="check assembly-member-material"><input type="checkbox" data-assembly-material="${part.n}"
        ${assemblyState.materialParts.has(part.n)?'checked':''} ${busy?'disabled':''}>加入补料<span class="assembly-sr-only"> ${assemblyPosition(part.n)}</span></label>`:''}</li>`).join('')}</ul>`;
  const list=area.querySelector('ul');
  list.scrollTop=before;
  const row=list.querySelector(`[data-member-row="${assemblyState.member}"]`);
  assemblyScrollToRow(list,row);
}

function assemblyScrollToRow(list,row){
  if(!row)return;
  const outer=list.getBoundingClientRect(),inner=row.getBoundingClientRect();
  if(inner.top<outer.top)list.scrollTop+=inner.top-outer.top;
  else if(inner.bottom>outer.bottom)list.scrollTop+=inner.bottom-outer.bottom;
}

function assemblyQuestions(){
  const area=$('#assemblyQuestions');
  if(current.state==='processing'){
    area.innerHTML='<p class="intake-empty">重新计算完成后更新待确认信息。</p>';
    return;
  }
  const {byKind}=assemblyIndex();
  const open=byKind.size?[...byKind.keys()].filter(kind=>assemblyState.kinds.has(kind)):[];
  area.innerHTML=byKind.size?[...byKind].map(([kind,questions])=>{
    const count=kind==='attachment'?questions.length:new Set(questions.flatMap(q=>q.parts)).size;
    return `<details data-assembly-kind="${h(kind)}" ${open.includes(kind)?'open':''}>
      <summary>${h(intakeKinds[kind]||kind)} <span>${count} ${kind==='attachment'?'项':'个位置'}</span></summary><ul></ul></details>`;
  }).join(''):'<p class="intake-empty">当前没有待确认信息。</p>';
  for(const el of area.querySelectorAll('[data-assembly-kind]')){
    const kind=el.dataset.assemblyKind;
    const fill=()=>{
      if(!el.isConnected)return;
      if(el.open){assemblyState.kinds.add(kind);assemblyQuestionRows(el,byKind.get(kind));}
      else assemblyState.kinds.delete(kind);
    };
    el.addEventListener('toggle',fill);
    if(el.open)fill();
  }
}

function assemblyQuestionRows(detail,questions){
  const group=assemblyState.reference?null:assemblyIndex().groups.get(assemblyState.group);
  detail.querySelector('ul').innerHTML=questions.map(q=>{
    const n=q.parts.find(part=>group?.parts.includes(part));
    const candidates=n==null?[]:assemblyQuestionParts(q,group,n);
    const attributes=`data-question="${h(q.id)}"`;
    if(q.kind==='attachment')return `<li>${assemblyButton(q.name,'question',attributes)}<span class="meta">${h(q.quantity)} 个/套</span></li>`;
    const units=new Map(), complete=new Set();
    if(q.kind==='supply'){
      for(const n of q.parts){
        const unit=assemblySupplyUnit(q,n);
        if(!unit)continue;
        complete.add(n);
        if(!units.has(unit.id))units.set(unit.id,assemblySupplyButton(q,n,unit));
      }
    }
    const active=intakeState.active?.id===q.id;
    return `<li><strong>${h(q.title)}</strong><div class="assembly-question-parts">
      ${q.parts.map(n=>assemblyButton(assemblyPosition(n),'question',`${attributes} data-part="${n}" aria-pressed="${active&&intakeState.part===n}"`,'assembly-member-position')).join('')}</div>
      ${candidates.length>1&&!candidates.some(n=>complete.has(n))?assemblyButton(`在所选组一起确认（${candidates.length} 个位置）`,'question',`${attributes} data-part="${n}" data-shared`):''}
      ${[...units.values()].join('')}</li>`;
  }).join('');
}

function assemblySupplyButton(question,n,unit){
  const positions=unit.positions.slice(0,6).map(assemblyPosition).join('、');
  const remaining=unit.positions.length>6?` 等 ${unit.positions.length} 个位置`:'';
  return assemblyButton(`按完整采购件确认（${positions}${remaining}）`,'question',`data-question="${h(question.id)}" data-part="${n}" data-complete-unit`);
}

function assemblyMaterial(){
  const area=$('#assemblyMaterial');
  const {materialParts,preview,material,evidence,error,conflicts,busy}=assemblyState;
  const count=materialParts.size;
  const {groups,pending}=assemblyIndex();
  const invalid=[...materialParts].filter(n=>!pending.has(n));
  const previousResult=current.stale||current.needs_upgrade;
  const ready=current.state==='done'&&!busy&&!previousResult;
  area.innerHTML=`<div class="assembly-material-head"><h3 id="assemblyMaterialTitle">批量补材料</h3>
    <p role="status">已勾选 ${count} 个位置</p>
    ${preview?assemblyButton('收起应用预览','material-close',busy?'disabled':''):
      assemblyButton('预览补料范围','material-preview',count&&ready?'':'disabled','btn')}</div>
    ${previousResult&&current.state==='done'?`<div class="actions"><p class="meta">本单沿用旧版拆件结果，重新计算后可按组补料。</p>${btn('重新计算','recalc','','refresh')}</div>`:''}
    ${preview?`<form id="assemblyMaterialForm" class="assembly-material-form">
      <div class="assembly-material-scope"><strong>应用范围</strong>
        <ul>${[...groups.values()].map(group=>{
          const ids=group.material_parts.filter(n=>materialParts.has(n));
          return ids.length?`<li><strong>${h(assemblyGroupName(group))}</strong> ${ids.map(assemblyPosition).join('、')}</li>`:'';
        }).join('')}</ul>
        ${invalid.length?`<p class="error">${invalid.map(assemblyPosition).join('、')} 当前不能批量补料。</p>`:''}
        ${conflicts.length?`<p id="assemblyMaterialConflicts" class="error">${conflicts.map(assemblyPosition).join('、')} 需要核对所填材料与原件依据。</p>`:''}
        ${invalid.length||conflicts.length?assemblyButton('移除这些位置','material-remove',ready?'':'disabled'):''}</div>
      <label class="field">材料名称<input id="assemblyMaterialName" list="ruleMaterials" maxlength="100" required value="${h(material)}" ${busy?'disabled':''}></label>
      <label class="field">材料依据<input id="assemblyMaterialEvidence" maxlength="400" required value="${h(evidence)}" placeholder="图号、工单或材料表" ${busy?'disabled':''}></label>
      <div class="actions"><button id="assemblyMaterialSubmit" class="btn primary" type="submit" ${ready&&count&&!invalid.length&&!conflicts.length?'':'disabled'}>${busy?'正在提交…':`确认补料 ${count} 个位置`}</button>
      ${assemblyButton('清空勾选','material-clear',busy?'disabled':'')}</div></form>`:''}
    ${error?`<p id="assemblyMaterialError" class="error" role="alert">${h(error)}</p>`:''}`;
  assemblySelectionNote();
}

function assemblySelectionNote(){
  const group=assemblyIndex().groups.get(assemblyState.group);
  const valid=[...assemblyState.materialParts].filter(n=>assemblyIndex().pending.has(n));
  $('#assemblySelection').textContent=assemblyState.preview?`补料范围高亮 · ${valid.length} 个位置`:
    assemblyState.reference?'当前选中非实体附属项':assemblyState.member!=null?`当前选中 ${assemblyPosition(assemblyState.member)}`:
    group?`当前高亮 ${assemblyGroupName(group)} · ${group.parts.length} 个位置`:'点击模型或分组，查看对应位置。';
}

function assemblyDraw(){
  const canvas=$('#assemblyCanvas');
  if(!canvas)return;
  const status=$('#assemblyModelStatus');
  const group=assemblyIndex().groups.get(assemblyState.group);
  const selected=assemblyState.preview?[...assemblyState.materialParts].filter(n=>assemblyIndex().pending.has(n)):
    assemblyState.reference?[]:assemblyState.member!=null?[assemblyState.member]:group?.parts||[];
  const thumbnails=[...$('#assemblyGroupList').querySelectorAll('[data-assembly-thumb]')].map(el=>({canvas:el,part:Number(el.dataset.assemblyThumb)}));
  mountAssemblyView({canvas,status,job:assemblyState.job,selected,focus:assemblyState.focus,dim:assemblyState.dim,thumbnails,onPick:n=>{
    if(canvas.isConnected)assemblySelectMember(n);
  }}).catch(err=>{if(status.isConnected)status.textContent=err.message;});
}

function assemblySelectMember(value,{focus=false}={}){
  const n=Number(value),group=assemblyIndex().byPart.get(n);
  if(!group)return;
  const groupChanged=assemblyState.group!==group.id||assemblyState.reference!==null;
  assemblyState.group=group.id;
  assemblyState.anchor=n;
  assemblyState.member=n;
  assemblyState.reference=null;
  if(focus)assemblyState.focus=n;
  const list=$('#assemblyGroupList'),selector=`[data-group="${group.id}"]`;
  const hiddenBySearch=assemblyState.search&&!list.querySelector(selector);
  if(hiddenBySearch){
    $('#assemblySearch').value='';
    assemblyState.search='';
  }
  if(groupChanged||hiddenBySearch){
    assemblyState.categories.add(group.category);
    assemblyGroupList();
  }
  const row=list.querySelector(selector);
  if(row){
    row.closest('details').open=true;
    assemblyScrollToRow(list,row);
  }
  assemblyMembers();
  if(groupChanged)assemblyQuestions();
  assemblySelectionNote();
  assemblyDraw();
}

function assemblyRenderDetails(){
  const details=$('#assemblyPartDetails');
  if(!details)return;
  assemblyState.detail=true;
  details.hidden=false;
}

function assemblyShowQuestion(q,n,{shared=false,completeUnit=false}={}){
  if(q.kind==='attachment')return intakeAction('intake-reference',{dataset:{reference:q.id}});
  if(!q.parts.includes(n))return;
  assemblySelectMember(n);
  assemblyState.kinds.add(q.kind);
  intakeSetPart(n);
  const group=shared?assemblyIndex().byPart.get(n):null;
  const parts=assemblyQuestionParts(q,group,n);
  const unit=completeUnit?assemblySupplyUnit(q,n):null;
  if(completeUnit&&!unit)return;
  const scope={parts:unit?.parts||parts,selected:n,name:parts.length>1?assemblyGroupName(group):'',
    groupId:parts.length>1?group.id:null,unit};
  return intakeAction('intake-question',{dataset:{question:q.id}},{groupQuestion:scope});
}

function assemblyTrackReference(id){
  if(!$('#assemblyWorkspace'))return;
  assemblyState.reference=id;
  assemblyState.member=null;
  assemblyState.categories.add('references');
  assemblyGroupList();
  assemblyMembers();
  assemblyQuestions();
  assemblySelectionNote();
  assemblyDraw();
  assemblyRenderDetails();
}

function wireAssemblyWorkspace(){
  const root=$('#assemblyWorkspace');
  const index=assemblyIndex();
  if(assemblyState.group&&!index.groups.has(assemblyState.group))assemblyState.group=index.byPart.get(assemblyState.anchor)?.id??null;
  if(!index.byPart.has(assemblyState.member))assemblyState.member=null;
  const group=index.groups.get(assemblyState.group);
  if(group)assemblyState.categories.add(group.category);
  assemblyGroupList();
  assemblyMembers();
  assemblyQuestions();
  assemblyMaterial();
  assemblyDraw();
  $('#assemblyCanvas').addEventListener('keydown',e=>{if(e.key.toLowerCase()==='f')restoreAssemblyView();});
  $('#assemblyGroupList').addEventListener('scroll',e=>{assemblyState.scroll=e.currentTarget.scrollTop;},{passive:true});
  $('#assemblySearch').oninput=e=>{
    assemblyState.search=e.target.value;
    assemblyState.scroll=0;
    assemblyGroupList();
    assemblyMembers();
    assemblyDraw();
  };
  root.onchange=e=>{
    const el=e.target;
    if(el.id==='assemblyDim'){assemblyState.dim=el.checked;assemblyDraw();return;}
    if(el.hasAttribute('data-assembly-material')){
      const n=Number(el.dataset.assemblyMaterial);
      if(el.checked)assemblyState.materialParts.add(n);else assemblyState.materialParts.delete(n);
      assemblyEndMaterialPreview();
    }
  };
  root.oninput=e=>{
    const el=e.target;
    if(el.id==='assemblyAlias')assemblyState.aliasEdit.value=el.value;
    if(el.id==='assemblyMaterialName'){
      assemblyState.material=el.value;
      if(assemblyState.conflicts.length){
        assemblyState.conflicts=[];
        assemblyState.error='';
        $('#assemblyMaterialConflicts')?.remove();
        $('#assemblyMaterialError')?.remove();
        const invalid=[...assemblyState.materialParts].some(n=>!assemblyIndex().pending.has(n));
        if(!invalid){
          $('[data-assembly-action="material-remove"]')?.remove();
          $('#assemblyMaterialSubmit').disabled=current.state!=='done';
        }
      }
    }
    if(el.id==='assemblyMaterialEvidence')assemblyState.evidence=el.value;
  };
  root.onclick=e=>{
    const el=e.target.closest('[data-assembly-action]');
    if(el)attempt(()=>assemblyAction(el));
  };
  root.onsubmit=e=>{
    if(e.target.id==='assemblyAliasForm'){e.preventDefault();attempt(saveAssemblyAlias);}
    if(e.target.id==='assemblyMaterialForm'){e.preventDefault();attempt(saveAssemblyMaterial);}
  };
}

function assemblyEndMaterialPreview(){
  assemblyState.preview=false;
  assemblyState.error='';
  assemblyState.conflicts=[];
  assemblyMaterial();
  assemblyDraw();
}

function restoreAssemblyView(){
  assemblyState.focus=null;
  resetAssemblyView(assemblyState.job.id);
}

async function assemblyAction(el){
  const action=el.dataset.assemblyAction;
  if(action==='reset-view'){restoreAssemblyView();return;}
  if(action==='group'){
    assemblyState.group=el.dataset.group;
    assemblyState.anchor=assemblyIndex().groups.get(assemblyState.group).parts[0];
    assemblyState.member=null;
    assemblyState.reference=null;
    assemblyState.focus=null;
    for(const button of $('#assemblyGroupList').querySelectorAll('.intake-part'))button.setAttribute('aria-pressed',String(button===el));
    assemblyMembers();assemblyQuestions();assemblySelectionNote();assemblyDraw();return;
  }
  if(action==='member'){
    assemblySelectMember(el.dataset.part,{focus:true});
    $('#assemblyCanvas').focus({preventScroll:true});
    $('#assemblyCanvas').scrollIntoView({block:'nearest'});
    return;
  }
  if(action==='member-details'){
    assemblyRenderDetails();
    await focusIntakePart(el.dataset.part,{scope:true});
    $('#assemblyPartTitle')?.focus({preventScroll:true});
    $('#assemblyPartDetails')?.scrollIntoView({block:'nearest'});return;
  }
  if(action==='reference'){
    if(current.state!=='done')return;
    await intakeAction('intake-reference',{dataset:{reference:el.dataset.ref}});
    $('#assemblyPartTitle')?.focus({preventScroll:true});
    $('#assemblyPartDetails')?.scrollIntoView({block:'nearest'});return;
  }
  if(action==='question'){
    const q=intakeQuestions().find(row=>row.id===el.dataset.question);
    if(q){
      await assemblyShowQuestion(q,Number(el.dataset.part),{
        shared:el.hasAttribute('data-shared'),completeUnit:el.hasAttribute('data-complete-unit')
      });
      if(q.kind==='attachment')$('#intakeForm')?.scrollIntoView({block:'nearest'});
    }
    return;
  }
  if(action==='close-details'){
    assemblyState.detail=false;$('#assemblyPartDetails').hidden=true;$('#assemblyCanvas').focus({preventScroll:true});return;
  }
  const group=assemblyIndex().groups.get(assemblyState.group);
  if(action==='alias-open'){
    const alias=group.alias||'';
    if(assemblyState.aliasEdit?.group!==group.id)assemblyState.aliasEdit={group:group.id,value:alias,expected:alias,reviewAlias:null,error:''};
    assemblyMembers();$('#assemblyAlias').focus();return;
  }
  if(action==='alias-review'){
    const draft=assemblyState.aliasEdit;
    draft.expected=draft.reviewAlias;
    draft.reviewAlias=null;
    draft.error='';
    assemblyMembers();$('#assemblyAlias').focus();return;
  }
  if(action==='alias-close'){assemblyState.aliasEdit=null;assemblyMembers();$('[data-assembly-action="alias-open"]')?.focus();return;}
  if(action==='material-group'){
    const all=group.material_parts.every(n=>assemblyState.materialParts.has(n));
    for(const n of group.material_parts)if(all)assemblyState.materialParts.delete(n);else assemblyState.materialParts.add(n);
    assemblyMembers();assemblyEndMaterialPreview();$('[data-assembly-action="material-group"]')?.focus();return;
  }
  if(action==='material-preview'){
    assemblyState.preview=true;assemblyMaterial();assemblyDraw();$('#assemblyMaterialName').focus({preventScroll:true});return;
  }
  if(action==='material-close'){assemblyEndMaterialPreview();$('[data-assembly-action="material-preview"]')?.focus();return;}
  if(action==='material-clear')assemblyState.materialParts.clear();
  if(action==='material-remove'){
    const {pending}=assemblyIndex();
    const conflicts=new Set(assemblyState.conflicts);
    assemblyState.materialParts=new Set([...assemblyState.materialParts].filter(n=>pending.has(n)&&!conflicts.has(n)));
  }
  assemblyMembers();assemblyEndMaterialPreview();
}

async function saveAssemblyAlias(){
  const draft=assemblyState.aliasEdit,job=current;
  if(!draft||draft.reviewAlias!==null||assemblyState.busy||job.state!=='done')return;
  assemblyState.busy=true;draft.error='';assemblyMembers();
  try{
    await post(jobUrl()+'/group-alias',{run:job.run,group:draft.group,alias:draft.value.trim(),expected_alias:draft.expected});
    if(current?.id!==job.id)return;
    assemblyState.aliasEdit=null;
    await refreshAssemblyAfterSave('已保存本单别名。');
  }catch(err){
    if(current?.id!==job.id)return;
    if(typeof err.alias==='string')draft.reviewAlias=err.alias;
    draft.error=err.message;
    if(err.status===409)try{await refresh();}catch{showToast('读取最新工单失败，可重试保存。');}
  }finally{
    if(assemblyState.id===job.id){
      assemblyState.busy=false;
      if($('#assemblyWorkspace')){assemblyMembers();assemblyMaterial();}
    }
  }
}

async function saveAssemblyMaterial(){
  const {materialParts,material,evidence}=assemblyState;
  const job=current;
  if(assemblyState.busy||job.state!=='done'||!materialParts.size)return;
  if(!material.trim()||!evidence.trim()){
    assemblyState.error='请填写材料名称和材料依据。';assemblyMaterial();return;
  }
  assemblyState.busy=true;assemblyState.error='';assemblyMembers();assemblyMaterial();
  try{
    await post(jobUrl()+'/group-material',{run:job.run,parts:[...materialParts],material:material.trim(),evidence:evidence.trim()});
    if(current?.id!==job.id)return;
    assemblyState.materialParts.clear();
    Object.assign(assemblyState,{material:'',evidence:'',preview:false});
    await refreshAssemblyAfterSave('材料已提交，正在更新工单。');
  }catch(err){
    if(current?.id!==job.id)return;
    const affected=err.conflicts?.length?` 涉及 ${err.conflicts.map(assemblyPosition).join('、')}。`:'';
    assemblyState.error=err.message+affected;
    if(err.reason==='material')assemblyState.conflicts=err.conflicts||[];
    if(err.reason==='run')assemblyState.preview=false;
    if(err.status===409)try{await refresh();}catch{assemblyState.error+=' 读取最新工单失败，可重试。';}
  }finally{
    if(assemblyState.id===job.id){
      assemblyState.busy=false;
      if($('#assemblyWorkspace')){assemblyMembers();assemblyMaterial();assemblyDraw();}
    }
  }
}

async function refreshAssemblyAfterSave(message){
  try{await refresh();showToast(message);}
  catch{showToast(`${message} 读取最新工单失败，请刷新。`);}
}
