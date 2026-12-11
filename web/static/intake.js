'use strict';

const intakeKinds={
  material:'材料',supply:'加工方式',operations:'后续工序',bend:'折弯扣除',recipe:'复单工艺',
  press:'压铆',punch:'数冲',punch_site:'数冲候选工位',mark:'打标',hardware:'五金型号',attachment:'非实体附属项'
};
const intakeSupply={make:'厂内自制',buy:'标准件采购',outsource:'按图外购'};
const intakeRefSupply={buy:intakeSupply.buy,outsource:intakeSupply.outsource,reference:'参考几何'};
const intakeOperations={press:'压铆',punch:'数冲',mark:'打标'};
const intakeState={};
const intakeModels=new Map();
function resetIntake(){
  Object.assign(intakeState,{legacy:false,classic:false,tab:'overview',part:null,reference:null,active:null,scope:new Set(),later:new Set(),
    collapsed:new Set(),treeFilter:'',partFilter:'all',questionFilter:'all',kindFilter:'all',view:null,featureZoom:false,
    formedBend:null,reviewFeature:'',unitMode:'component',sites:new Set(),editorPending:null,initialized:false,groupQuestion:null});
  intakeModels.clear();
}
resetIntake();

function intakeQuestions(job=current){
  if(job.state!=='done')return [];
  const references=(job.intake.reference_questions||[]).map(q=>({
    ...q,kind:'attachment',title:q.title||`${q.name}怎么交付？`,parts:[]
  }));
  return [...(job.intake.questions||[]),...references];
}
function intakePart(){
  if(intakeState.reference)return null;
  return current.parts.find(p=>p.n===intakeState.part);
}
function intakeRefId(ref){
  return ref.id.startsWith('ref:')?ref.id:'ref:'+ref.id;
}
function intakeRefDisposition(ref){
  return ref.supply||ref.disposition;
}
function intakeRef(){
  const id=intakeState.reference;
  if(!id)return null;
  return (current.references||[]).find(r=>intakeRefId(r)===id)||
    intakeQuestions().find(q=>q.kind==='attachment'&&q.id===id)||null;
}
function intakeDecision(n){
  return current.intake.decisions?.[n]||{};
}
function intakeNumbers(items){
  return [...new Set((items||[]).map(Number))];
}
function intakeEligible(question){
  return intakeNumbers([...question.parts,...(question.compatible_parts||[])]);
}
function intakeScopeOptions(question){
  const grouped=intakeState.groupQuestion;
  if(!grouped)return intakeEligible(question);
  const eligible=new Set(grouped.unit?intakeEligible(question):intakeNumbers(question.parts));
  return grouped.parts.filter(n=>eligible.has(n));
}
function intakeTitle(part){
  return part.part_name||`零件 ${number(part.n)}`;
}
function intakeDescription(part){
  const occurrence=part.occurrence_name||part.occurrence||part.instance;
  const pieces=[`#${number(part.n)}`];
  if(occurrence)pieces.push(`实例 ${occurrence}`);
  if(part.sub_solid)pieces.push(`实体 ${part.sub_solid}`);
  return pieces.join(' · ');
}
function intakeSource(source){
  if(Array.isArray(source))return source.map(intakeSource).filter(Boolean).join(' / ');
  if(source&&typeof source==='object')return [source.label||source.name,source.source||source.evidence].filter(Boolean).join(' · ');
  return source||'';
}
function intakeSetPart(n){
  n=Number(n);
  const index=current.parts.findIndex(p=>p.n===n);
  if(index<0)return false;
  if(n!==intakeState.part){intakeState.view=null;intakeState.featureZoom=false;intakeState.formedBend=null;intakeState.reviewFeature='';}
  intakeState.part=n;
  position=index;
  return true;
}
function intakeRelatedParts(question,n){
  if(question.kind!=='supply')return [n];
  const selected=current.parts.find(p=>p.n===n);
  const unit=selected?.supply_unit||selected?.occurrence_key;
  if(!unit||intakeState.unitMode==='separate'&&!selected.supply_candidate)return [n];
  const ids=new Set(intakeScopeOptions(question));
  return current.parts.filter(p=>(p.supply_unit||p.occurrence_key)===unit&&ids.has(p.n)).map(p=>p.n);
}
function intakeCanSelectUnit(question){
  return question.kind==='supply'&&current.parts.some(p=>
    intakeEligible(question).includes(p.n)&&p.solid_count>1&&!p.supply_candidate);
}
function intakeQuestionView(question){
  return question.view||(question.hole_ids||question.sites?.some(site=>site.flat)?'flat':null);
}
function intakeSelect(question){
  intakeState.active=question;
  intakeState.sites=new Set(question.site_ids||question.sites?.map(s=>s.id)||[]);
  intakeState.reference=question.kind==='attachment'?question.id:null;
  if(intakeState.reference){intakeState.scope.clear();return;}
  const primary=intakeNumbers(question.parts);
  const grouped=intakeState.groupQuestion;
  const n=grouped?.selected??(primary.includes(intakeState.part)?intakeState.part:primary[0]);
  intakeSetPart(n);
  intakeState.unitMode=!grouped?.unit&&intakeCanSelectUnit(question)?'separate':'component';
  intakeState.scope=new Set(grouped?intakeScopeOptions(question):n==null?[]:intakeRelatedParts(question,n));
  intakeState.view=intakeQuestionView(question);
  intakeState.featureZoom=false;
  intakeState.formedBend=null;
}
function intakeSync(job,initialize=true){
  const questions=intakeQuestions(job);
  const grouped=intakeState.groupQuestion;
  const group=grouped?.groupId&&job.assembly_groups?.find(row=>row.id===grouped.groupId);
  const active=grouped?.groupId&&questions.find(q=>q.id===intakeState.active?.id);
  const changedGroup=grouped?.groupId&&grouped.parts.some(n=>!group?.parts.includes(n)||!active?.parts.includes(n));
  if(grouped&&(grouped.run!==job.run||changedGroup)){
    intakeState.groupQuestion=null;
    intakeState.active=null;
    intakeState.scope.clear();
    showToast(changedGroup?'适用位置已变化，请重新打开问题并核对范围。':'工单计算版本已更新，请重新打开问题并核对适用位置。');
  }
  if(initialize&&!intakeState.initialized&&job.state==='done'){
    intakeState.initialized=true;
    const question=intakeState.reference?questions.find(q=>q.id===intakeState.reference):
      intakeState.part==null?questions[0]:questions.find(q=>intakeNumbers(q.parts).includes(intakeState.part));
    if(question)intakeSelect(question);
  }
  if(!intakeSetPart(intakeState.part))intakeSetPart(job.parts[position]?.n??job.parts[0]?.n);
  if(intakeState.active&&!intakeState.active.revision){
    const updated=questions.find(q=>q.id===intakeState.active.id);
    intakeState.active=updated||null;
    if(!updated)intakeState.groupQuestion=null;
    if(updated){
      const eligible=new Set(intakeScopeOptions(updated));
      intakeState.scope=new Set([...intakeState.scope].filter(n=>eligible.has(n)));
      if(!intakeState.scope.size&&!intakeState.groupQuestion&&updated.kind!=='attachment')intakeSelect(updated);
    }
  }
}
function renderIntake(job){
  const grouped=assemblyUsesGroups(job);
  if(!grouped||job.state==='done')intakeSync(job,!grouped);
  const title=pageHead(job.filename,[job.account,`${job.order_sets} 套`,`${job.parts.length} 个实体位置`,`测试规则 V${job.revision}`].filter(Boolean).join(' · '));
  const controls=`${job.state==='done'?btn('对照本单清单','intake-bom','','file'):''}${job.state==='processing'?btn('取消计算','job-cancel'):''}${btn('整单设置','settings')}${btn('拆图结果与签发','intake-results','','tool')}${job.production_ready?btn('签发并下载','issue','primary','download'):''}`;
  const notes=[...(job.state==='processing'?[progressText(job)]:[]),
    ...(job.intake.reuse_note?[job.intake.reuse_note]:[]),
    ...(job.stale?['测试规则已更新。可在拆图结果中重新计算。']:[]),...(job.warnings||[])];
  main.innerHTML=`<div class="intake-heading"><a class="link" href="#orders">${icon('back')}返回订单</a>
    ${title}<div class="actions">${btn('返回分步操作','guided-return')}${controls}</div></div>
    ${orderTabList()}
    <section id="order-panel-overview" role="tabpanel" aria-labelledby="order-tab-overview" tabindex="0">
    ${notes.length?`<details class="intake-notes" ${job.state==='processing'||job.stale||job.intake.reuse_note?'open':''}><summary>计算提示（${notes.length}）</summary>
      <ul>${notes.map(n=>`<li>${h(n)}</li>`).join('')}</ul></details>`:''}
    ${reviewSource(job)}
    ${grouped||job.assembly_groups?.length?`<div class="intake-view-switch"><span class="meta">${grouped?'按组浏览装配':'逐件视图'}</span>
      ${btn(grouped?'切换到逐件视图':'切换到装配分组','intake-switch-view','','list')}</div>`:''}
    ${grouped?assemblyWorkspace():`<nav class="intake-jumps" aria-label="逐件确认区域">${btn('装配树','intake-jump','','list')}${btn('零件预览','intake-jump','','box')}${btn('待确认问题','intake-jump','','check')}</nav>
    <div class="intake-layout">
      <section id="intakeAssembly" class="intake-pane" aria-labelledby="intakeAssemblyTitle">
        <header class="intake-pane-head"><h2 id="intakeAssemblyTitle">装配树</h2></header>
        <div class="intake-tree-tools"><input type="search" id="intakeTreeSearch" aria-label="查找零件" placeholder="按名称或编号查找" value="${h(intakeState.treeFilter)}">
          <select id="intakeTreeFilter" aria-label="筛选零件"><option value="all">全部项目</option><option value="pending">有待确认问题</option><option value="confirmed">暂无待确认</option>${options({...intakeSupply,reference:intakeRefSupply.reference},intakeState.partFilter)}</select>
        </div><div id="intakeTree" class="intake-tree-scroll"></div>
      </section>
      <section id="intakeViewer" class="intake-pane" aria-label="零件预览"></section>
      <section id="intakeAnswers" class="intake-pane" aria-label="待确认问题"></section>
    </div>`}</section>${orderTabPanels()}`;
  if(grouped)wireAssemblyWorkspace();
  else{
    $('#intakeTreeFilter').value=intakeState.partFilter;
    $('#intakeTreeFilter').onchange=e=>{intakeState.partFilter=e.target.value;renderIntakeTree();};
    $('#intakeTreeSearch').oninput=e=>{intakeState.treeFilter=e.target.value;renderIntakeTree();};
    renderIntakeTree();
  }
  if(!grouped||job.state==='done'&&assemblyState.detail){renderIntakePreview();renderIntakeQuestions();}
  else if(assemblyState.detail){$('#intakeViewer').innerHTML='<p class="intake-empty">重新计算完成后继续逐件处理。</p>';}
  wireOrderTabs(job);
}
function renderIntakeTree(){
  const container=$('#intakeTree');
  if(!container)return;
  const before=container.scrollTop;
  const questions=intakeQuestions();
  const pending=new Set(questions.flatMap(q=>intakeNumbers(q.parts)));
  const pendingRefs=new Set(questions.filter(q=>q.kind==='attachment').map(q=>q.id));
  const filter=intakeState.partFilter;
  const term=intakeState.treeFilter.trim().toLowerCase();
  const root={groups:new Map(),parts:[],references:[]};
  const supplies={...intakeSupply,reference:intakeRefSupply.reference};
  function matches(status,supply){
    return !(filter==='pending'&&!status||filter==='confirmed'&&status||supplies[filter]&&supply!==filter);
  }
  function addNode(group,key,name){
    if(!group.groups.has(key))group.groups.set(key,{name,groups:new Map(),parts:[],references:[]});
    return group.groups.get(key);
  }
  for(const p of current.parts){
    const supply=intakeDecision(p.n).supply;
    if(!matches(pending.has(p.n),supply))continue;
    const path=Array.isArray(p.assembly_path)?p.assembly_path:[];
    if(term&&![intakeTitle(p),intakeDescription(p),...path].join(' ').toLowerCase().includes(term))continue;
    let group=root;
    const nodes=p.assembly_nodes?.length?p.assembly_nodes:path.map(name=>({name}));
    const depth=Math.max(0,nodes.length-(p.solid_count>1?0:1));
    for(const {name,unit} of nodes.slice(0,depth)){
      group=addNode(group,unit||name,name);
    }
    group.parts.push(p);
  }
  for(const ref of current.references||[]){
    const id=intakeRefId(ref),path=ref.path||ref.paths?.[0]||[];
    if(!matches(pendingRefs.has(id),intakeRefDisposition(ref)))continue;
    if(term&&![ref.name,...path].join(' ').toLowerCase().includes(term))continue;
    let group=root;
    for(const name of path.slice(0,-1)){
      const matching=[...group.groups.values()].filter(node=>node.name===name);
      group=matching.length===1?matching[0]:addNode(group,name,name);
    }
    group.references.push(ref);
  }
  function branch(group,path){
    const groups=[...group.groups].map(([identity,child])=>{
      const {name}=child;
      const childPath=[...path,identity];
      const key=JSON.stringify(childPath);
      return `<li><details data-intake-branch="${h(key)}" ${!intakeState.collapsed.has(key)||term?'open':''}>
        <summary title="${h(name)}">${icon('box')}<span>${h(name)}</span></summary>${branch(child,childPath)}</details></li>`;
    }).join('');
    const parts=group.parts.map(p=>`<li><button class="intake-part" type="button" data-action="intake-part" data-part="${p.n}"
      aria-pressed="${!intakeState.reference&&intakeState.part===p.n}" title="${h(intakeTitle(p))}">
      <span><strong>${h(intakeTitle(p))}</strong><small>${h(intakeDescription(p))}</small>
      ${current.state==='done'?`<small>${h([p.recognition?.label,`${p.per_set||1} 件/套`,p.thickness!=null?`${p.thickness} mm`:null,
        p.size?`${p.bend_count??'—'} 道折弯`:null].filter(Boolean).join(' · '))}</small>
      <small>${h([p.size?'已展开':'待展开',reviewValidation(p),reviewDelivery(p)].join(' · '))}</small>`:''}</span>
      ${pending.has(p.n)?'<span class="intake-dot" aria-label="待确认"></span>':''}</button></li>`).join('');
    const refs=group.references.map(ref=>{
      const id=intakeRefId(ref);
      return `<li><button type="button" class="intake-part" data-action="intake-reference" data-reference="${h(id)}" aria-pressed="${intakeState.reference===id}">
        <span><strong>${h(ref.name)}</strong><small>非实体附属项 · ${h(ref.quantity)} 个/套</small></span>
        ${pendingRefs.has(id)?'<span class="intake-dot" aria-label="待确认"></span>':''}</button></li>`;
    }).join('');
    return `<ul>${groups}${parts}${refs}</ul>`;
  }
  container.innerHTML=root.groups.size||root.parts.length||root.references.length?branch(root,[]):'<p class="intake-empty">没有匹配的零件。</p>';
  for(const el of container.querySelectorAll('[data-intake-branch]')){
    el.ontoggle=()=>{
      if(term)return;
      if(el.open)intakeState.collapsed.delete(el.dataset.intakeBranch);
      else intakeState.collapsed.add(el.dataset.intakeBranch);
    };
  }
  container.scrollTop=before;
}
function showIntakeTreePart(){
  const tree=$('#intakeTree');
  const row=tree?.querySelector('.intake-part[aria-pressed="true"]');
  if(!row)return;
  for(let parent=row.parentElement;parent&&parent!==tree;parent=parent.parentElement){
    if(parent.matches('details'))parent.open=true;
  }
  const outer=tree.getBoundingClientRect(), inner=row.getBoundingClientRect();
  if(inner.top<outer.top)tree.scrollTop+=inner.top-outer.top;
  else if(inner.bottom>outer.bottom)tree.scrollTop+=inner.bottom-outer.bottom;
}

function intakeViews(part){
  const views={model:'三维原件',assembly:'三维装配'};
  if(part.preview?.length&&part.size)Object.assign(views,{flat:'展开图',paired:'原件与展开对照'});
  for(const v of part.views||[])if(v.segments?.length)views[v.name]=viewLabels[v.name]||v.name;
  return views;
}
function intakeHoleIds(question,part){
  const raw=question?.hole_ids;
  return new Set(Array.isArray(raw)?raw:raw?.[part.n]||[]);
}
const intakeProjectionAxes={top:[0,1],front:[0,2],right:[1,2]};
function intakeBends(part,question){
  const formed=part.formed_bends||[];
  if(intakeState.formedBend!=null)return formed.slice(intakeState.formedBend,intakeState.formedBend+1);
  if(question?.kind==='bend'&&question.radius!=null)return formed.filter(b=>Math.abs(b.radius-question.radius)<.001);
  return [];
}
function intakeBendView(part,bends){
  if(!bends.length)return null;
  const views=Object.keys(intakeViews(part)).filter(name=>Object.hasOwn(intakeProjectionAxes,name));
  function span(name){
    const [a,b]=intakeProjectionAxes[name];
    return bends.reduce((n,{points:[start,end]})=>n+Math.hypot(end[a]-start[a],end[b]-start[b]),0);
  }
  return views.sort((a,b)=>span(b)-span(a))[0]||null;
}
function intakeSiteMarks(question,view,span){
  const axes=intakeProjectionAxes[view];
  const sites=question?.sites||[];
  const step=Math.max(1,span*.014);
  const points=[];
  let paths='';
  for(const site of sites){
    if(!intakeState.sites.has(site.id))continue;
    const values=view==='flat'?site.flat:axes&&site.world?axes.map(i=>site.world[i]):null;
    if(!values||values.length<2||!values.slice(0,2).every(Number.isFinite))continue;
    const [x,y]=[values[0],-values[1]];
    points.push([x,y]);
    paths+=`<path class="intake-site" d="M${x-step} ${y}h${step*2}M${x} ${y-step}v${step*2}"><title>数冲工位 ${h(site.id)}</title></path>`;
  }
  return {points,paths};
}
function intakeFlat(part,view,question){
  let origin=[0,0],size=part.size,paths='';
  const path=pts=>pts.map(([x,y])=>`${x} ${-y}`).join('L');
  let shown=0;
  let focusBox;
  if(view==='flat'){
    paths=part.preview.map(r=>`<path class="intake-edge" d="M${path(r)}Z"/>`).join('');
    paths+=(part.bends||[]).filter(b=>b.points?.length).map(b=>`<path class="intake-bend" d="M${path(b.points)}"/>`).join('');
    const holes=intakeHoleIds(question,part);
    const marks=(part.hole_features||[]).filter(f=>holes.has(f.id));
    shown=marks.length;
    paths+=marks.map(f=>`<circle class="intake-hole" cx="${f.x}" cy="${-f.y}" r="${f.diameter/2}"><title>${h(f.id)} · Ø${h(f.diameter)} mm</title></circle>`).join('');
    if(shown)focusBox=intakeFocusBox(marks.map(f=>[f.x,-f.y]),Math.max(10,...marks.map(f=>f.diameter))*1.4);
  }else{
    const projection=part.views.find(v=>v.name===view);
    ({origin,size}=projection);
    paths=projection.segments.map(pts=>`M${path(pts)}`).join('');
    paths=`<path class="intake-edge" d="${paths}"/>`;
    const axes=intakeProjectionAxes[view];
    if(axes){
      for(const bend of intakeBends(part,question)){
        const line=path(bend.points.map(point=>axes.map(axis=>point[axis])));
        paths+=`<path class="intake-bend-focus" d="M${line}"><title>成形折位 · ${h(bend.angle)}° · R${h(bend.radius)}</title></path>`;
      }
    }
  }
  const sites=intakeSiteMarks(question,view,Math.max(...size,1));
  paths+=sites.paths;
  if(sites.points.length)focusBox=intakeFocusBox(sites.points,Math.max(12,Math.max(...size)*.032));
  for(const operation of (part.processes||[]).filter(p=>p.view===view&&Number.isFinite(p.x))){
    const arc=operation.geometry==='arc'&&processArcPath(operation);
    if(arc)paths+=`<path class="intake-operation" d="${arc}"/>`;
    else if(Number.isFinite(operation.x2))paths+=`<path class="intake-operation" d="M${operation.x} ${-operation.y}L${operation.x2} ${-operation.y2}"/>`;
    else if(Number.isFinite(operation.y))paths+=`<circle class="intake-operation" cx="${operation.x}" cy="${-operation.y}" r="${Math.max(...size,1)*.007}"/>`;
  }
  const pad=Math.max(...size,1)*.065;
  const box=intakeState.featureZoom&&focusBox?focusBox:[origin[0]-pad,-origin[1]-size[1]-pad,size[0]+2*pad,size[1]+2*pad];
  return {image:`<svg role="img" aria-label="${h(intakeTitle(part))} · ${h(viewLabels[view])}" viewBox="${box.join(' ')}">${paths}</svg>`,
    shown,sites:sites.points.length};
}
function intakeFocusBox(points,margin){
  const xs=points.map(p=>p[0]),ys=points.map(p=>p[1]);
  const lo=[Math.min(...xs),Math.min(...ys)],hi=[Math.max(...xs),Math.max(...ys)];
  return [lo[0]-margin,lo[1]-margin,hi[0]-lo[0]+2*margin,hi[1]-lo[1]+2*margin];
}
function renderIntakePreview(){
  const viewer=$('#intakeViewer');
  if(!viewer)return;
  const ref=intakeRef();
  if(ref){
    const disposition=intakeRefSupply[intakeRefDisposition(ref)];
    const paths=ref.paths?.length?ref.paths:ref.path?.length?[ref.path]:[];
    viewer.innerHTML=`<header class="intake-pane-head"><div><h2>${h(ref.name)}</h2><p class="meta">非实体附属项</p></div></header>
        <p class="intake-ref-preview">STEP 中没有可用于预览的实体。可按装配位置和采购资料核对。</p>
        <div class="intake-view-spec"><span>每套 <b>${h(ref.quantity)} 个</b></span><span>本单 <b>${h(ref.quantity*current.order_sets)} 个</b></span>
        ${disposition?`<span>交付 <b>${h(disposition)}</b></span>`:''}</div>
        ${paths.map(path=>`<p class="intake-path">${h(path.join(' / '))}</p>`).join('')}
        ${ref.reference_name||ref.model?`<p class="intake-path">型号 ${h(ref.reference_name||ref.model)}</p>`:''}
        ${ref.drawing_reference?`<p class="intake-path">图纸 ${h(ref.drawing_reference)}</p>`:''}`;
    return;
  }
  const part=intakePart();
  if(!part){
    viewer.innerHTML='<p class="intake-empty">未识别到可预览的实体。</p>';
    return;
  }
  const question=intakeState.active;
  const views=intakeViews(part);
  const allowed=question&&intakeEligible(question).includes(part.n);
  const relevant=allowed?question:null;
  const view=views[intakeState.view]?intakeState.view:views.flat?'flat':intakeBendView(part,intakeBends(part,relevant))||'model';
  const paired=view==='paired';
  const assembly=view==='assembly';
  const model=view==='model'||assembly||paired;
  const linked=paired?reviewFeatures(part):[];
  const flat=model?null:intakeFlat(part,view,relevant);
  const statusText=flat?.sites?`高亮 ${flat.sites} 个数冲工位`:flat?.shown?`高亮 ${flat.shown} 处相关孔位`:view==='flat'?'实测展开轮廓':view!=='model'?'原件正交投影':'';
  const decision=intakeDecision(part.n);
  viewer.innerHTML=`<header class="intake-pane-head intake-view-head"><div>
    <h2>${h(intakeTitle(part))}</h2><p class="meta">${h(intakeDescription(part))}</p></div>
    <label class="intake-view-select">视图 <select id="intakeView">${options(views,view)}</select></label></header>
    <div class="${paired?'intake-review-grid':''}">
      <div>${paired?'<p class="review-board-title">三维原件</p>':''}
        <div class="intake-board">${flat?flat.image:`<canvas id="intakeSolid" aria-label="${assembly?'STEP 装配，可点击选择零件':'所选零件的 STEP 实体'}"></canvas>`}</div></div>
      ${paired?`<div><p class="review-board-title">展开图</p><div class="intake-board">${reviewFlat(part,linked)}</div></div>`:''}
    </div>
    <div class="intake-preview-meta"><p class="intake-preview-status" id="intakePreviewStatus" role="status">${statusText}</p>
    ${flat?.shown||flat?.sites?btn(intakeState.featureZoom?'查看全图':flat?.sites?'放大工位':'放大孔位','intake-zoom'):''}</div>
    ${paired?reviewFeaturePicker(linked,intakeState.reviewFeature):''}
    <div class="intake-view-spec">${part.recognition?`<span title="${h(part.recognition.basis)}">类型 <b>${h(part.recognition.label)}</b></span>`:''}<span>材料 <b>${h(decision.material||part.material||'待确认')}</b></span>
      <span>板厚 <b>${part.thickness==null?'—':h(part.thickness)+' mm'}</b></span>
      <span>折弯 <b>${part.size?h(part.bend_count??part.bends?.length??'—'):h(part.formed_bends?.length||'—')} 道</b></span>
      ${part.size?`<span>展开 <b>${h(part.size.join(' × '))} mm</b></span>`:''}
      ${current.state==='done'?`<span>验证 <b>${reviewValidation(part)}</b></span>`:''}</div>
    ${part.assembly_path?.length?`<p class="intake-path">${h(part.assembly_path.join(' / '))}</p>`:''}
    ${part.reason?`<p class="intake-path">${h(part.reason)}</p>`:''}
    ${current.state==='done'?`${reviewDiagnostics(part)}<div class="review-part-actions actions">${drawingWorkflowButton(part)}${shopPlanButton(part,decision.supply)}${formingPlanButton(part,decision.supply)}${btn('展开版本对比','intake-version')}</div>`:''}`;
  $('#intakeView').onchange=e=>{intakeState.view=e.target.value;intakeState.featureZoom=false;renderIntakePreview();$('#intakeView')?.focus();};
  if(model){
    const canvas=$('#intakeSolid'),status=$('#intakePreviewStatus');
    const key=`${current.run}/${assembly?'assembly':part.n}`;
    if(!intakeModels.has(key)){
      if(intakeModels.size>=24)intakeModels.delete(intakeModels.keys().next().value);
      const path=assembly?'/assembly-mesh':`/parts/${part.n}/mesh`;
      const mesh=api(`${jobUrl()}${path}?run=${encodeURIComponent(current.run)}`)
        .catch(err=>{intakeModels.delete(key);throw err;});
      intakeModels.set(key,mesh);
    }
    const review=assembly?{
      feature:{face:part.source_n??part.n},
      pickLabel:'，点击模型选择零件',
      pick:n=>{if(n!==part.n)attempt(()=>focusIntakePart(n,{keepAssembly:true}));}
    }:paired?wireReviewFeatures(canvas,linked):null;
    renderSolid(canvas,part,status,null,intakeModels.get(key),review).then(result=>{
      if(result&&canvas.isConnected)review?.ready?.(result);
    }).catch(err=>{
      if(!canvas.isConnected)return;
      status.textContent=err.message;
      const fallback=Object.keys(views).find(name=>!['model','paired','assembly'].includes(name));
      if(fallback){
        intakeState.view=fallback;
        renderIntakePreview();
        $('#intakePreviewStatus').textContent='三维原件暂不可用，已切换到二维视图。';
      }
    });
  }
}

function intakeDecisionSummary(part){
  if(!part||current.state!=='done')return '';
  const answer=intakeDecision(part.n);
  const rows=[
    ['supply',Object.hasOwn(intakeSupply,answer.supply)?[intakeSupply[answer.supply],answer.model||answer.drawing_reference].filter(Boolean).join(' · '):null,answer.supply_source],
    ['material',answer.material||part.material,answer.material_source||(part.source_materials?.includes(part.material)?'STEP 原件材料记录':'')],
    ['operations',Array.isArray(answer.operations)?answer.operations.map(k=>intakeOperations[k]||k).join('、')||'无后续工序':null,answer.operation_source],
  ].filter(([,value])=>value);
  return rows.length?`<details class="intake-decisions"><summary>本件已确认的参数</summary>
    <dl>${rows.map(([kind,value,source])=>`<div><dt>${h(intakeKinds[kind])}</dt>
      <dd><strong>${h(value)}</strong>${source?`<small>${h(intakeSource(source))}</small>`:''}
      <button type="button" class="text-btn" data-action="intake-revise" data-kind="${kind}">修改</button></dd></div>`).join('')}</dl></details>`:'';
}
function intakeProcessSummary(part){
  const processes=part?.processes||part?.edit?.processes||[];
  return processes.length?`<details class="intake-decisions intake-parameters"><summary>本件已登记工序（${processes.length} 项）</summary>
    <ul>${processes.map(p=>`<li><strong>${h(processLabels[p.kind]||p.kind)} · ${h(p.label)}</strong>
      <small>${h([p.model,p.face,p.hole_id,p.tool,p.direction].filter(Boolean).join(' · '))}</small></li>`).join('')}</ul></details>`:'';
}
function intakeAdditional(job,part){
  const notes=(job.intake.notes||[]).filter(note=>Number(note.part)===part?.n);
  const purchases=job.intake.purchases||[];
  const bends=!part?.preview?.length?(part?.formed_bends||[]):[];
  return `${bends.length?`<details class="intake-decisions intake-parameters" ${intakeState.active?.kind==='bend'?'open':''}><summary>本件成形折位（${bends.length} 道）</summary>
    <ul>${bends.map((bend,i)=>`<li><button type="button" class="text-btn" data-action="intake-fold" data-bend="${i}">折位 ${i+1} · ${h(bend.angle)}° · 内 R${h(bend.radius)} mm</button></li>`).join('')}</ul></details>`:''}
    ${notes.length?`<details class="intake-decisions intake-parameters"><summary>本件工艺匹配说明（${notes.length}）</summary>
    <ul>${notes.map(note=>`<li><strong>${h(note.label)}</strong><small>${h(note.reason)}</small></li>`).join('')}</ul></details>`:''}
    ${purchases.length?`<details class="intake-decisions intake-parameters"><summary>整单采购与外协（${purchases.length} 项）</summary>
      <ul>${purchases.map(row=>`<li><strong>${h(row.model)} · ${h(row.per_set)} 件/套 · 共 ${h(row.quantity)} 件</strong>
      <small>${h([intakeSupply[row.supply],row.drawing_reference,row.source].filter(Boolean).join(' · '))}</small>
      ${row.parts?.length?`<small>实体位置 ${row.parts.map(n=>'#'+h(number(n))).join('、')}</small>`:''}</li>`).join('')}</ul></details>`:''}`;
}
function intakeParameters(job){
  if(!job.guides?.length)return '<a class="link intake-rules-link" href="#rules">查看测试规则 '+icon('arrow')+'</a>';
  return `<details class="intake-decisions intake-parameters"><summary>客户与工厂工艺参数</summary>
    <ul>${job.guides.map(g=>`<li><strong>${h(g.name)}</strong>
      <span>${h([g.material,g.condition,g.value].filter(Boolean).join(' · '))}</span>
      <small>${h(g.source)}</small></li>`).join('')}</ul>
    <a class="link" href="#rules">查看完整测试规则 ${icon('arrow')}</a></details>`;
}
function renderIntakeQuestions(){
  const panel=$('#intakeAnswers');
  if(!panel)return;
  const part=intakePart();
  const grouped=!!$('#assemblyWorkspace');
  const questions=intakeQuestions().filter(q=>!grouped||q.id===intakeState.reference||intakeNumbers(q.parts).includes(part?.n));
  const later=intakeState.later;
  const kinds=[...new Set(questions.map(q=>q.kind))];
  if(intakeState.kindFilter!=='all'&&!kinds.includes(intakeState.kindFilter))intakeState.kindFilter='all';
  const visible=questions.filter(q=>{
    if(intakeState.kindFilter!=='all'&&q.kind!==intakeState.kindFilter)return false;
    if(intakeState.questionFilter==='later')return later.has(q.id);
    return !later.has(q.id)&&(intakeState.questionFilter!=='selected'||q.id===intakeState.reference||intakeEligible(q).includes(part?.n));
  });
  const active=intakeState.active;
  const previousScroll=$('#intakeQuestionList')?.scrollTop||0;
  panel.innerHTML=`<header class="intake-pane-head intake-question-head"><h2>${grouped?'所选位置的确认与工艺':'待确认问题'}</h2><span class="intake-count">${questions.length} 项</span></header>
    ${questions.length?`<div class="intake-question-filter"><label>显示 <select id="intakeQuestionFilter">
      <option value="all">全部待确认</option><option value="selected">仅当前选择</option><option value="later">本次暂缓</option></select></label>
      <label>类型 <select id="intakeKindFilter"><option value="all">全部类型</option>
        ${options(Object.fromEntries(kinds.map(kind=>[kind,intakeKinds[kind]||kind])),intakeState.kindFilter)}</select></label></div>` : ''}
    ${visible.length?`<ul id="intakeQuestionList" class="intake-question-list">${visible.map(q=>`<li>
      <button type="button" data-action="intake-question" data-question="${h(q.id)}" aria-pressed="${active?.id===q.id}">
        <strong>${h(q.title)}</strong><span>${h(intakeKinds[q.kind]||q.kind)} · ${q.kind==='attachment'?h(q.quantity)+' 个/套':q.parts.length+' 个位置'}</span></button></li>`).join('')}</ul>`:
      `<p class="intake-empty">${current.state==='processing'?'计算完成后显示待确认问题。':questions.length?'这个筛选范围内没有问题。':'当前没有待确认问题。'}</p>`}
    ${active?intakeForm(active):''}
    ${intakeDecisionSummary(part)}${intakeProcessSummary(part)}${intakeAdditional(current,part)}${intakeParameters(current)}`;
  if($('#intakeQuestionList'))$('#intakeQuestionList').scrollTop=previousScroll;
  const filter=$('#intakeQuestionFilter');
  if(filter){
    filter.value=intakeState.questionFilter;
    filter.onchange=e=>{intakeState.questionFilter=e.target.value;renderIntakeQuestions();$('#intakeQuestionFilter')?.focus();};
  }
  const kindFilter=$('#intakeKindFilter');
  if(kindFilter){
    kindFilter.value=intakeState.kindFilter;
    kindFilter.onchange=e=>{intakeState.kindFilter=e.target.value;renderIntakeQuestions();$('#intakeKindFilter')?.focus();};
  }
  wireIntakeForm();
}
function intakeScopeRows(ids,currentPart,locked=false){
  return ids.map(n=>{
    const part=current.parts.find(p=>p.n===n);
    if(!part)return '';
    return `<li><label class="check"><input type="checkbox" value="${n}" data-intake-scope ${intakeState.scope.has(n)?'checked':''} ${locked?'disabled':''}>
      <span>${h(intakeTitle(part))}<small>${h(intakeDescription(part))}</small></span></label>
      <button type="button" class="text-btn" data-action="intake-peek" data-part="${n}" aria-pressed="${currentPart===n}">预览</button></li>`;
  }).join('');
}
function intakeForm(question){
  const part=intakePart();
  const grouped=intakeState.groupQuestion;
  const ids=intakeScopeOptions(question);
  const primary=grouped?ids:intakeNumbers(question.parts);
  const others=ids.filter(n=>!primary.includes(n));
  const decision=question.revision?{material:part?.material,...intakeDecision(part?.n)}:{};
  const source=intakeSource(question.source);
  const manual=['press','punch','mark'].includes(question.kind)&&!question.options?.length;
  const unit=grouped?.unit;
  const complete=grouped&&!unit&&assemblySupplyUnit(question,grouped.selected);
  const scope=unit?`<details id="intakeScope" class="intake-scope" open><summary>完整采购件的位置</summary>
    <p>${unit.positions.map(assemblyPosition).join('、')} 按同一装配组件计数。</p>
    <p>本次登记以下待确认位置。其余位置沿用本单已有决定。</p><ul>${intakeScopeRows(ids,part?.n,true)}</ul></details>`:
    ids.length>1&&!manual?`<details id="intakeScope" class="intake-scope" ${grouped?'open':''}><summary>${grouped?'预览并选择组内位置':'选择适用零件'}</summary>
    ${grouped?`<p>工单分组 ${h(grouped.name)}。可预览每个位置，取消勾选可排除该位置。</p>`:''}
    <div class="actions"><button type="button" class="text-btn" data-action="intake-group">${grouped?'全选本组适用位置':'选中本问题全部'}</button>
      <button type="button" class="text-btn" data-action="intake-clear">清空</button></div>
    <ul>${intakeScopeRows(primary,part?.n)}</ul>
    ${others.length?`<p>同类可一起确认</p><ul>${intakeScopeRows(others,part?.n)}</ul>`:''}</details>`:'';
  return `<form id="intakeForm" class="intake-form" aria-labelledby="intakeFormHeading">
    <h3 id="intakeFormHeading">${h(question.title)}</h3>
    ${source?`<p class="intake-source">${h(source)}</p>`:''}
    <div class="intake-form-meta"><p id="intakeAffected" class="intake-affected"></p>
    <button type="button" class="text-btn" data-action="intake-show-preview">查看当前预览</button></div>${scope}
    ${complete?assemblySupplyButton(question,grouped.selected,complete):''}
    ${manual?`<p class="intake-source">请在工艺编辑器中定位本件的${h(intakeKinds[question.kind])}工序。</p>`:intakeFields(question,decision)}
    <p id="intakeError" class="error" role="alert"></p>
    <div class="actions">${manual?btn('打开工艺编辑器','intake-editor','primary','tool'):'<button id="intakeSave" type="submit" class="btn primary">保存确认</button>'}
    ${question.revision?btn('取消修改','intake-close'):btn('稍后确认','intake-later')}</div></form>`;
}
function intakeFields(question,decision){
  const kind=question.kind;
  const choices=question.options||[];
  const list=choices.map(o=>`<option value="${h(o.value)}" ${decision[kind]===o.value?'selected':''}>${h(o.label??o.value)}</option>`).join('');
  const requiredSource=!!intakeState.groupQuestion?.groupId||['hardware','bend'].includes(kind);
  const evidence=`<label class="field">依据<span id="intakeEvidenceOptional" ${requiredSource?'hidden':''}>（选填）</span><input name="evidence" maxlength="400" placeholder="图号、工单或工艺表" ${requiredSource?'required':''}></label>`;
  if(kind==='material'){
    const names=[...new Set([...choices.map(o=>o.value),...materialNames()])];
    return `<label class="field">材料名称<input name="value" list="intakeMaterials" maxlength="100" required value="${h(decision.material)}"></label>
      <datalist id="intakeMaterials">${names.map(n=>`<option value="${h(n)}"></option>`).join('')}</datalist>${evidence}`;
  }
  if(kind==='supply'||kind==='attachment'){
    const unit=intakeState.groupQuestion?.unit;
    const selectUnit=intakeCanSelectUnit(question);
    const supplyOptions=unit?options({buy:intakeSupply.buy,outsource:intakeSupply.outsource},decision.supply):list||options(kind==='attachment'?intakeRefSupply:intakeSupply,decision.supply);
    return `<label class="field">${kind==='attachment'?'交付方式':'加工方式'}<select name="value" required><option value="">请选择</option>${supplyOptions}</select></label>
      <label class="field" data-intake-supply="buy">采购型号<input name="model" maxlength="140" required value="${h(decision.model||question.model)}"></label>
      <label class="field" data-intake-supply="outsource">外协图号、版次或图纸依据<input name="drawing_reference" maxlength="200" required value="${h(decision.drawing_reference)}"></label>
      ${unit?'<input type="hidden" name="unit_mode" value="component">':selectUnit?`<label class="field" data-intake-purchase>多实体计数方式<select name="unit_mode">${options({component:'同一装配组件计一件',separate:'按所选实体分别计数'},intakeState.unitMode)}</select></label>`:''}${evidence}`;
  }
  if(kind==='operations'){
    return `<fieldset class="intake-operation-set"><legend>需要安排哪些工序？</legend>
      ${Object.entries(intakeOperations).map(([code,label])=>`<label class="check"><input type="checkbox" name="operation" value="${code}" ${decision.operations?.includes(code)?'checked':''}>${label}</label>`).join('')}
      <label class="check"><input type="checkbox" name="none" ${Array.isArray(decision.operations)&&!decision.operations.length?'checked':''}>无后续工序</label></fieldset>${evidence}`;
  }
  if(kind==='bend'){
    const radius=question.radius;
    return `${!question.source&&(question.thickness!=null||radius!=null)?`<p class="intake-source">${h([question.thickness!=null?`板厚 ${question.thickness} mm`:null,radius!=null?`内半径 ${radius} mm`:null].filter(Boolean).join(' · '))}</p>`:''}
      <label class="field">每道折弯扣除 mm<input name="value" type="number" step="any" required list="intakeBendValues"></label>
      <datalist id="intakeBendValues">${list}</datalist>
      ${radius==null?'<label class="field">折弯内半径 mm<input name="radius" type="number" min="0" step="any" required></label>':''}${evidence}`;
  }
  if(kind==='hardware'){
    return `<label class="field">处理压铆候选<select name="value" required>
      <option value="manual">输入实测或已确认的底孔孔径</option>${list}<option value="skip">这组压铆本单不适用</option></select></label>
      <label class="field" id="intakeDiameter">目标底孔孔径 mm<input name="diameter" type="number" min="0.001" step="any" required></label>
      <label class="field" id="intakePressFace">压铆面<select name="face" required><option value="">请选择</option><option>正面</option><option>反面</option></select></label>${evidence}`;
  }
  if(kind==='punch_site'){
    const labels=question.sites||[];
    const directions=['内侧凸','外侧凸'];
    const direction=labels[0]?.direction||'';
    return `${labels.length>1?`<details class="intake-scope"><summary>选择本次工位</summary><ul>
      ${labels.map((site,i)=>`<li><label class="check"><input type="checkbox" value="${h(site.id)}" name="site_id"
        ${intakeState.sites.has(site.id)?'checked':''}>工位 ${i+1}${site.offset!=null?` · 凸起 ${h(site.offset)} mm`:''}</label></li>`).join('')}</ul></details>`:''}
      <label class="field">处理工位<select name="value" required><option value="">请选择</option>${list}</select></label>
      <div id="intakePunchTool" hidden><label class="field">凸起方向<select name="direction" required><option value="">请选择</option>
        ${directions.map(d=>`<option ${direction===d?'selected':''}>${d}</option>`).join('')}</select></label>
        <label class="field">模具旋转角度 °<input name="rotation" type="number" step="any" value="0" required></label>
        ${labels.some(s=>s.contour_id)?'<label class="check" id="intakePunchExclude"><input type="checkbox" name="exclude_cut">从激光切割中排除已对应的成形内轮廓</label>':''}
      </div>${evidence}`;
  }
  const defaults=kind==='recipe'?options({apply:'采用已签发工艺',skip:'按本单重新确认'},''):'';
  return `<label class="field">确认选项<select name="value" required><option value="">请选择</option>${list||defaults}</select></label>${evidence}`;
}
function updateIntakeScope(){
  const form=$('#intakeForm');
  if(!form)return;
  if(intakeState.active.kind==='attachment'){
    $('#intakeAffected').textContent=`本次登记 ${intakeState.active.quantity} 个/套`;
    return;
  }
  for(const el of form.querySelectorAll('[data-intake-scope]'))el.checked=intakeState.scope.has(Number(el.value));
  const count=intakeState.scope.size;
  const site=intakeState.active.kind==='punch_site';
  const siteCount=intakeState.sites.size;
  const positions=intakeState.groupQuestion&&count===1?` ${assemblyPosition([...intakeState.scope][0])}`:'';
  $('#intakeAffected').textContent=`本次将应用到 ${count} 个实体位置${positions}${site?` · ${siteCount} 个工位`:''}`;
  if($('#intakeSave'))$('#intakeSave').disabled=!count||site&&!siteCount;
}
function wireIntakeForm(){
  const form=$('#intakeForm');
  if(!form)return;
  const question=intakeState.active;
  const sync=()=>{
    if(question.kind==='recipe'){
      const applying=form.elements.value.value==='apply';
      form.elements.evidence.required=applying;
      $('#intakeEvidenceOptional').hidden=applying;
    }
    for(const el of form.querySelectorAll('[data-intake-supply]')){
      el.hidden=form.elements.value.value!==el.dataset.intakeSupply;
      el.querySelector('input').disabled=el.hidden;
    }
    const purchase=form.querySelector('[data-intake-purchase]');
    if(purchase){
      purchase.hidden=!['buy','outsource'].includes(form.elements.value.value);
      purchase.querySelector('select').disabled=purchase.hidden;
    }
    if(question.kind==='punch_site'){
      const tool=$('#intakePunchTool');
      tool.hidden=!form.elements.value.value.startsWith('tool:');
      for(const input of tool.querySelectorAll('input,select'))input.disabled=tool.hidden;
      const exclude=$('#intakePunchExclude');
      if(exclude){
        const selected=(question.sites||[]).filter(site=>intakeState.sites.has(site.id));
        exclude.hidden=!selected.length||!selected.every(site=>site.contour_id);
        form.elements.exclude_cut.disabled=tool.hidden||exclude.hidden;
        if(exclude.hidden)form.elements.exclude_cut.checked=false;
      }
      form.elements.evidence.required=!tool.hidden||form.elements.value.value==='skip';
      $('#intakeEvidenceOptional').hidden=form.elements.evidence.required;
      $('#intakeSave').textContent=form.elements.value.value==='manual'?'打开工艺编辑器':'保存确认';
    }
    const diameter=$('#intakeDiameter');
    if(diameter){
      diameter.hidden=form.elements.value.value!=='manual';
      diameter.querySelector('input').disabled=diameter.hidden;
      const face=$('#intakePressFace');
      face.hidden=form.elements.value.value==='skip';
      form.elements.face.disabled=face.hidden;
    }
    updateIntakeScope();
  };
  form.onchange=e=>{
    const el=e.target;
    if(el.hasAttribute('data-intake-scope')){
      const parts=intakeState.groupQuestion?[Number(el.value)]:intakeRelatedParts(question,Number(el.value));
      for(const n of parts){
        if(el.checked)intakeState.scope.add(n);
        else intakeState.scope.delete(n);
      }
    }
    if(el.name==='site_id'){
      if(el.checked)intakeState.sites.add(el.value);
      else intakeState.sites.delete(el.value);
      renderIntakePreview();
    }
    if(el.name==='unit_mode'){
      intakeState.unitMode=el.value;
      if(el.value==='component'){
        intakeState.scope=new Set([...intakeState.scope].flatMap(n=>intakeRelatedParts(question,n)));
      }
    }
    if(el.name==='none'&&el.checked)for(const input of form.querySelectorAll('[name="operation"]'))input.checked=false;
    if(el.name==='operation'&&el.checked)form.elements.none.checked=false;
    sync();
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    const error=$('#intakeError'), button=$('#intakeSave'), data=new FormData(form),job=current;
    const attachment=question.kind==='attachment';
    if(!button||!attachment&&!intakeState.scope.size)return;
    error.textContent='';
    const payload={run:current.run,question:question.id,
      value:String(data.get('value')||'').trim(),evidence:String(data.get('evidence')||'').trim()};
    if(!attachment)payload.parts=[...intakeState.scope];
    if(intakeState.groupQuestion?.groupId)payload.assembly_group=intakeState.groupQuestion.groupId;
    if(form.elements.evidence?.required&&!payload.evidence){error.textContent='请填写本单工艺依据。';return;}
    if(question.kind==='material'&&!payload.value){error.textContent='请填写材料名称。';return;}
    if(question.kind==='supply'||attachment){
      for(const key of ['model','drawing_reference','unit_mode'])if(data.has(key))payload[key]=String(data.get(key)).trim();
    }
    if(question.kind==='operations'){
      payload.value=data.getAll('operation');
      if(!payload.value.length&&!data.has('none')){error.textContent='请选择所需工序，或选「无后续工序」。';return;}
    }
    if(question.kind==='bend'){
      payload.value=Number(payload.value);
      payload.radius=question.radius??Number(data.get('radius'));
    }
    if(question.kind==='hardware'){
      if(data.has('diameter'))payload.value=Number(data.get('diameter'));
      payload.face=data.get('face');
    }
    const openAfterAnswer=question.kind==='punch_site'&&payload.value==='manual';
    if(question.kind==='punch_site'){
      payload.site_ids=[...intakeState.sites];
      if(payload.value.startsWith('tool:')){
        payload.direction=data.get('direction');
        payload.rotation=Number(data.get('rotation'));
        payload.exclude_cut=data.has('exclude_cut');
      }
    }
    button.disabled=true;
    try{
      await post(jobUrl()+'/answers',payload);
      if(current?.id!==job.id)return;
      if(intakeState.active?.id===question.id){
        if(openAfterAnswer)intakeState.editorPending={part:intakeState.part,question:{...question,site_ids:payload.site_ids}};
        intakeState.active=null;
        intakeState.groupQuestion=null;
        intakeState.scope.clear();
      }
      await refresh();
      showToast('已保存确认。');
    }catch(err){
      error.textContent=err.message;
      if(err.reason==='group'&&current?.id===job.id)await attempt(refresh);
    }
    finally{button.disabled=false;}
  };
  sync();
}

async function focusIntakePart(n,{scope=false,keepQuestion=false,keepAssembly=false}={}){
  if(!intakeSetPart(n))return;
  if($('#assemblyWorkspace')){
    assemblyRenderDetails();
    assemblySelectMember(n);
    if(!keepQuestion){intakeState.active=null;intakeState.groupQuestion=null;intakeState.scope.clear();}
  }
  intakeState.reference=null;
  if(!keepQuestion){
    const question=intakeState.active;
    if(question&&!intakeEligible(question).includes(intakeState.part)){
      intakeState.active=null;
      intakeState.scope.clear();
    }else if(question&&scope){
      intakeState.scope=new Set(intakeRelatedParts(question,intakeState.part));
      intakeState.view=intakeQuestionView(question);
    }
  }
  if(keepAssembly)intakeState.view='assembly';
  renderIntakeTree();
  if(keepQuestion||keepAssembly)showIntakeTreePart();
  renderIntakePreview();
  if(keepQuestion){
    for(const el of $('#intakeForm')?.querySelectorAll('[data-action="intake-peek"]')||[])el.setAttribute('aria-pressed',Number(el.dataset.part)===intakeState.part);
  }else renderIntakeQuestions();
  await loadPart(current,position);
}
async function intakeAction(action,el,{groupQuestion=null}={}){
  if(action==='intake-switch-view'){
    const grouped=$('#assemblyWorkspace');
    assemblyState.mode=grouped?'individual':'groups';
    if(grouped){
      intakeState.groupQuestion=null;
      if(assemblyState.reference)intakeState.reference=assemblyState.reference;
      else{
        intakeState.reference=null;
        if(assemblyState.anchor!=null)intakeSetPart(assemblyState.anchor);
      }
    }else if(intakeState.part!=null&&!assemblyState.group&&assemblyState.job){
      const group=assemblyIndex().byPart.get(intakeState.part);
      if(group){assemblyState.group=group.id;assemblyState.anchor=assemblyState.member=intakeState.part;assemblyState.categories.add(group.category);}
    }
    detail();
    $('[data-action="intake-switch-view"]')?.focus({preventScroll:true});
    if(current.state==='done'&&(!$('#assemblyWorkspace')||assemblyState.detail))await loadPart(current,position);
    return;
  }
  if(action==='intake-drawing-workflow'){await openDrawingWorkflow(current.parts[position]);return;}
  if(action==='intake-results'){intakeState.legacy=true;detail();return;}
  if(action==='intake-version'){
    const job=current;
    await loadPart(job,position);
    const part=current?.parts[position];
    if(current===job&&part?.detailLoaded)await openReviewVersions(part);
    return;
  }
  if(action==='intake-bom'){openIntakeBom();return;}
  if(action==='intake-return'){
    intakeState.legacy=false;
    intakeState.classic=true;
    intakeState.tab='overview';
    intakeState.part=current.parts[position]?.n??null;
    detail();await loadPart(current,position);return;
  }
  if(action==='intake-jump'){
    const names={'装配树':'intakeAssembly','零件预览':'intakeViewer','待确认问题':'intakeAnswers'};
    document.getElementById(names[el.textContent.trim()])?.scrollIntoView({block:'start'});
    return;
  }
  if(action==='intake-show-preview'){$('#intakeViewer')?.scrollIntoView({block:'start'});return;}
  if(action==='intake-fold'){
    const part=intakePart(),index=Number(el.dataset.bend);
    const bend=part?.formed_bends?.[index];
    const view=bend&&intakeBendView(part,[bend]);
    if(view){intakeState.formedBend=index;intakeState.view=view;renderIntakePreview();}
    return;
  }
  if(action==='intake-zoom'){
    intakeState.featureZoom=!intakeState.featureZoom;
    renderIntakePreview();
    $('[data-action="intake-zoom"]')?.focus({preventScroll:true});
    return;
  }
  if(action==='intake-part'){await focusIntakePart(el.dataset.part,{scope:true,keepAssembly:intakeState.view==='assembly'});return;}
  if(action==='intake-reference'){
    intakeState.groupQuestion=null;
    intakeState.initialized=true;
    assemblyTrackReference(el.dataset.reference);
    const question=intakeQuestions().find(q=>q.id===el.dataset.reference);
    if(question){
      intakeState.later.delete(question.id);
      intakeSelect(question);
    }else{
      intakeState.active=null;
      intakeState.scope.clear();
      intakeState.reference=el.dataset.reference;
    }
    renderIntakeTree();renderIntakePreview();renderIntakeQuestions();return;
  }
  if(action==='intake-peek'){
    const question=intakeState.active;
    await focusIntakePart(el.dataset.part,{keepQuestion:true});
    if(question&&intakeQuestionView(question)){intakeState.view=intakeQuestionView(question);renderIntakePreview();}
    return;
  }
  if(action==='intake-question'||action==='intake-revise'){
    const kind=el.dataset.kind;
    const question=action==='intake-question'?intakeQuestions().find(q=>q.id===el.dataset.question):{
      id:'revise:'+kind,kind,title:'修改'+intakeKinds[kind],revision:true,parts:[intakeState.part],
      compatible_parts:current.parts.filter(p=>intakeDecision(p.n)[kind]!=null||
        kind==='material'&&p.classification!=='buy'&&p.material).map(p=>p.n)
    };
    if(!question)return;
    intakeState.initialized=true;
    if($('#assemblyWorkspace')){
      assemblyRenderDetails();
      if(!groupQuestion&&question.kind!=='attachment'){
        const n=question.parts.includes(intakeState.part)?intakeState.part:question.parts[0];
        groupQuestion={parts:[n],selected:n};
      }
    }
    intakeState.groupQuestion=groupQuestion?{...groupQuestion,run:current.run}:null;
    intakeState.later.delete(question.id);
    if(intakeState.questionFilter==='later')intakeState.questionFilter='all';
    intakeSelect(question);
    renderIntakeTree();
    showIntakeTreePart();
    renderIntakePreview();
    renderIntakeQuestions();
    $('#intakeForm')?.querySelector('input:not([disabled]),select,button')?.focus({preventScroll:true});
    $('#intakeForm')?.scrollIntoView({block:'nearest'});
    await loadPart(current,position);
    return;
  }
  if(action==='intake-later'||action==='intake-close'){
    if(action==='intake-later')intakeState.later.add(intakeState.active.id);
    intakeState.active=null;
    intakeState.groupQuestion=null;
    intakeState.formedBend=null;
    intakeState.scope.clear();
    renderIntakeQuestions();renderIntakePreview();
    $('#intakeQuestionFilter')?.focus({preventScroll:true});
    return;
  }
  if(action==='intake-group'||action==='intake-clear'){
    const question=intakeState.active;
    const shared=intakeState.groupQuestion;
    intakeState.scope=new Set(action==='intake-group'?shared?intakeScopeOptions(question):intakeNumbers(question.parts).flatMap(n=>intakeRelatedParts(question,n)):[]);
    updateIntakeScope();return;
  }
  if(action==='intake-editor')await openIntakeEditor();
}
async function openIntakeEditor(){
  const job=current,part=intakePart(),question=intakeState.active;
  if(!part||!question||!intakeEligible(question).includes(part.n))return;
  await loadPart(job,position);
  if(current!==job||intakePart()!==part||intakeState.active!==question)return;
  openEditor(part,false,{kind:question.kind==='punch_site'?'punch':question.kind,view:intakeQuestionView(question),
    holeIds:intakeHoleIds(question,part),siteId:intakeState.sites.size===1?[...intakeState.sites][0]:null});
}
function openPendingIntakeEditor(){
  const pending=intakeState.editorPending;
  if(!pending||current.state!=='done')return;
  intakeState.editorPending=null;
  const part=intakePart();
  if(part?.n!==pending.part||intakeState.legacy)return;
  openEditor(part,false,{kind:'punch',view:intakeQuestionView(pending.question),
    siteId:pending.question.site_ids?.length===1?pending.question.site_ids[0]:null});
}
function openIntakeBom(){
  const endpoint=jobUrl()+'/intake-bom',run=current.run;
  let staged=false,change=0;
  modal('对照本单清单',`<label class="field">零件清单文件<input id="intakeBomFile" type="file" accept=".xlsx,.xls,.csv" required></label>
    <label class="field">图号或清单版次<input id="intakeBomEdition" maxlength="100" required placeholder="确认与本次 STEP 对应的版次"></label>
    <div id="intakeBomResult" aria-live="polite"></div>`,'预览匹配',async()=>{
    const file=$('#intakeBomFile').files[0],edition=$('#intakeBomEdition').value.trim();
    if(!edition)throw Error('请填写图号或清单版次。');
    const generation=change, applying=staged;
    const data=new FormData();
    for(const [key,value] of Object.entries({file,run,edition,apply:applying?'1':'0'}))data.append(key,value);
    const result=await api(endpoint,{method:'POST',body:data});
    if(applying){
      intakeState.active=null;
      await refresh();showToast('已带入清单匹配项。');return;
    }
    if(generation!==change)return false;
    const matched=result.matched||[], unmatched=result.unmatched||[], conflicts=result.conflicts||[];
    const details=(label,rows)=>rows.length?`<details class="intake-bom-details"><summary>${label}（${rows.length} 项）</summary>
      <ul>${rows.map(row=>`<li><strong>${h(row.name)}</strong> ${h(row.reason||'')}</li>`).join('')}</ul></details>`:'';
    $('#intakeBomResult').innerHTML=`<p class="sub">可带入 ${matched.length} 项 · 未匹配 ${unmatched.length} 项 · 有冲突 ${conflicts.length} 项</p>
      ${matched.length?`<ul class="intake-bom-list">${matched.map(row=>`<li><strong>${h(row.name)}</strong>
      <small>${h([row.parts?.map(n=>'#'+number(n)).join('、'),row.material,intakeSupply[row.supply],row.model].filter(Boolean).join(' · '))}</small></li>`).join('')}</ul>`:''}
      ${details('未匹配',unmatched)}${details('有冲突',conflicts)}`;
    staged=!!matched.length;
    $('#dialogForm button[type="submit"]').textContent=staged?'确认带入匹配项':'预览匹配';
    return false;
  });
  for(const input of [$('#intakeBomFile'),$('#intakeBomEdition')]){
    input.oninput=()=>{
      staged=false;change++;
      $('#intakeBomResult').textContent='';
      $('#dialogForm button[type="submit"]').textContent='预览匹配';
    };
  }
}
