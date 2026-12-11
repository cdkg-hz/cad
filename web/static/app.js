'use strict';
const $ = s => document.querySelector(s);
const main = $('#main');
const h = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const icons = {
  desk:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  orders:'M4 7h6l2 2h8v10H4z M6 7V4h11l2 3',sliders:'M4 6h6m4 0h6M4 12h11m4 0h1M4 18h2m4 0h10 M10 4v4m5 2v4M6 16v4',
  calendar:'M4 5h16v15H4z M8 3v4m8-4v4M4 10h16',
  upload:'M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5', box:'m3 7 9-5 9 5-9 5z M3 7v10l9 5 9-5V7m-9 5v10',
  arrow:'M4 12h15m-6-6 6 6-6 6',check:'m4 12 5 5L20 6',clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v6l3 2',
  file:'M5 3h9l5 5v13H5z M14 3v6h5M8 13h7m-7 4h5',download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
  close:'m6 6 12 12m0-12L6 18',plus:'M12 4v16M4 12h16',back:'M20 12H5m6-6-6 6 6 6',
  tool:'m4 20 8-8a6 6 0 0 1 7-8l-4 4 2 2 4-4a6 6 0 0 1-8 7l-8 8z',list:'M8 6h13M8 12h13M8 18h13M3 6h1m-1 6h1m-1 6h1',
  refresh:'M20 8a8 8 0 1 0 .2 8M20 3v5h-5',info:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 11v6m0-10v1'
};
const icon = k => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${icons[k] || icons.file}"/></svg>`;
document.querySelectorAll('[data-icon]').forEach(el=>el.outerHTML=icon(el.dataset.icon));
const labels = {ready:'已校核',expert:'交给师傅',review:'待师傅核图',material:'待补材料',stale:'规则已更新',processing:'正在拆图',failed:'读取失败',cancelled:'已取消'};
const chip = key => `<span class="chip ${h(key)}">${h(labels[key] || key)}</span>`;
const btn = (text,action,style='',glyph='')=>`<button type="button" class="btn ${style}" data-action="${action}">${glyph?icon(glyph):''}${text}</button>`;
let ruleSet={rules:[],guides:[]}, jobs=[], current=null, position=0, poll=0, renderSeq=0, toastTimer=0;
let filter='', search='', expert=false, dialogSubmit=null;
async function workbenchFetch(url,opts={}) {
  const response=await fetch(url,opts);
  if(response.status===401)window.location.replace('/login');
  return response;
}
async function api(url,opts={}) {
  const response=await workbenchFetch(url,opts);
  const json=await response.json();
  if(!response.ok)throw Object.assign(new Error(json.error || '操作失败，请重试。'),{
    status:response.status,reason:json.reason,conflicts:json.conflicts,alias:json.alias
  });
  return json;
}
const post=(url,value={})=>api(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value)});
const jobUrl=()=>`/api/jobs/${current.id}`;
function showToast(text){$('#notice').textContent=text;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#notice').textContent='',4200);}
function materialNames(){
  return [...new Set([...ruleSet.rules,...ruleSet.guides].map(row=>row.material).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
}
function materialPicker(id, label, value='', required=false){
  const names=new Set(materialNames());
  if(value)names.add(value);
  const items=[...names].map(name=>`<option value="${h(name)}" ${name===value?'selected':''}>${h(name)}</option>`).join('');
  return `<div class="material-picker"><label class="field">${label}<select id="${id}" data-material-select ${required?'required':''}>
    <option value="">${required?'请选择材料':'暂不指定'}</option>${items}<option data-manual value="manual">填写其他材料…</option>
    </select></label><div data-material-entry hidden><label class="field">材料名称<input maxlength="100" disabled required></label></div></div>`;
}
function materialValue(id){
  const select=document.getElementById(id);
  return select.selectedOptions[0]?.hasAttribute('data-manual')
    ?select.closest('.material-picker').querySelector('input').value.trim():select.value;
}
function pageHead(title,sub,action=''){
  return `<div class="page-head"><div><h1 class="name">${h(title)}</h1><p>${h(sub)}</p></div>${action}</div>`;
}
function dateLabel(date){return date.replace('T',' ').slice(5,16);}
function table(list,emptyText='还没有拆图订单',emptySub='导入第一个 STP 后，拆图结果会出现在这里。',manage=false){
  return `<div class="tablewrap"><table><thead><tr><th>文件名称</th><th>零件数</th><th>订单进度</th><th>导入时间</th>${manage?'<th>操作</th>':''}</tr></thead><tbody>${list.map(j=>{
    const c=j.counts;
    return `<tr><td><a class="rowlink" href="#job/${j.id}">${h(j.filename)}</a></td><td>${j.state==='done'?j.total:'—'}</td><td>${j.state!=='done'?chip(j.state):Object.keys(c).map(k=>`<span class="chip ${k}">${c[k]} ${labels[k]}</span>`).join(' ')}</td><td>${h(dateLabel(j.created))}</td>
      ${manage?`<td><button class="text-btn" type="button" data-action="trash-order" data-job="${h(j.id)}">删除</button></td>`:''}</tr>`;
  }).join('')}</tbody></table></div>${list.length?'':`<div class="empty"><div class="tile-icon">${icon('orders')}</div><div><h3>${h(emptyText)}</h3><p>${h(emptySub)}</p></div></div>`}`;
}
function home(){
  const count=matches=>jobs.filter(matches).length;
  const date=new Date().toLocaleDateString('zh-CN',{month:'long',day:'numeric',weekday:'long'});
  main.innerHTML=pageHead('拆图工作台','导入三维文件，跟进每个零件的加工图。',`<span class="date">${icon('calendar')}${h(date)}</span>`)+`
  <section class="hero" id="dropzone" aria-label="拖放 STP 文件">
    <div class="hero-copy"><h2>开始一次新的拆图</h2><p>把 STP 文件拖到这里，或从电脑中选择。</p>
    <div class="actions">${btn('选择 STP 文件','choose','orange','upload')}</div>
    <small>.STP / .STEP &nbsp; · &nbsp; 单文件最大 160 MB</small></div>
    <div class="hero-visual" aria-hidden="true"></div></section>
    <div class="metrics review-task-metrics">${[
      ['clock','',count(j=>j.state==='processing'),'处理中订单'],
      ['tool','amber',count(j=>j.state==='done'&&!j.production_ready),'待确认订单'],
      ['check','green',count(j=>j.state==='done'&&j.production_ready),'已完成订单'],
      ['info','amber',count(j=>j.state==='failed'),'失败订单']
    ].map(([ic,cl,n,t])=>`<div class="metric"><div class="tile-icon ${cl}">${icon(ic)}</div><div><span>${t}</span><strong>${n}</strong></div></div>`).join('')}</div>
    <section class="panel"><div class="section-head"><h2>最近订单</h2><a class="link" href="#orders">查看全部 ${icon('arrow')}</a></div>${table(jobs.slice(0,5))}</section>`;
  const drop=$('#dropzone');
  for(const event of ['dragenter','dragover'])drop.addEventListener(event,e=>{e.preventDefault();drop.classList.add('drag');});
  drop.ondragleave=()=>drop.classList.remove('drag');
  drop.ondrop=e=>{e.preventDefault();drop.classList.remove('drag');if(e.dataTransfer.files.length) uploadDialog([...e.dataTransfer.files]);};
}
function filtered(list){
  const text=search.trim().toLowerCase();
  return list.filter(j=>(!text || j.filename.toLowerCase().includes(text))&&(!filter || j.counts[filter] || j.state===filter));
}
function orders(pending=false){
  const list=pending?jobs.filter(j=>j.state==='failed'||j.state==='done'&&!j.production_ready):jobs;
  main.innerHTML=pageHead(pending?'待处理问题':'全部订单',`共 ${list.length} 单。`,
    `<div class="actions">${pending?'':'<a class="btn" href="#trash">回收站</a>'}${btn('新增订单','choose','primary','upload')}</div>`)+`
    <section class="panel"><div class="section-head"><div class="toolbar"><input id="search" aria-label="搜索订单" placeholder="搜索文件名" value="${h(search)}">
    <select id="filter" aria-label="筛选进度"><option value="">全部进度</option>${Object.entries(labels).map(([k,v])=>`<option value="${k}" ${k===filter?'selected':''}>${v}</option>`).join('')}</select></div></div><div id="orderTable"></div></section>`;
  const update=()=>$('#orderTable').innerHTML=table(filtered(list),'没有匹配的订单',pending?'可调整筛选条件，或从全部订单查看历史记录。':'可调整筛选条件，或新增订单。',!pending);
  $('#search').oninput=e=>{search=e.target.value;update();};$('#filter').onchange=e=>{filter=e.target.value;update();};update();
}
function orderTrash(list){
  main.innerHTML=pageHead('订单回收站',`共 ${list.length} 单。`,'<a class="btn" href="#orders">返回全部订单</a>')+
    (list.length?`<section class="panel tablewrap"><table><thead><tr><th>订单</th><th>删除时间</th><th>操作</th></tr></thead>
    <tbody>${list.map(j=>`<tr><td>${h(j.filename)}</td><td>${h(dateLabel(j.removed_at))}</td>
    <td><button class="text-btn" type="button" data-action="restore-order" data-job="${h(j.id)}" data-run="${h(j.run)}">恢复订单</button></td></tr>`).join('')}</tbody></table></section>`
    :'<section class="panel">回收站为空。</section>');
}
function ruleRow(r={}){
  const legacyAngle=!!r.material && r.angle==null;
  r={angle:90,...r};
  const cols=[['material','材料名称','text'],['thickness','板厚 mm','number'],['radius','内半径 mm','number'],['angle','折弯角度 °','number'],['deduction','每道扣除 mm','number']];
  return `<div class="rule-row"><div class="rule-fields">${cols.map(([k,t,type])=>`<label class="field">${t}<input data-field="${k}" type="${type}" ${k==='angle'&&legacyAngle?'data-legacy-angle':''} ${type==='number'?'step="any" min="0"':'list="ruleMaterials"'} ${['material','thickness'].includes(k)?'required':''} maxlength="100" value="${h(r[k])}"></label>`).join('')}</div>
    <div class="meta-row"><div><label class="check"><input type="checkbox" data-field="flat" ${r.flat?'checked':''}>已验证单件平板可按模型原尺寸直接切割</label><label class="check"><input type="checkbox" data-field="single_bend" ${r.single_bend?'checked':''}>已验证单折 90° 等宽 L 形件（无孔）可按此参数直接出图</label>
      <label class="check"><input type="checkbox" data-field="approved" ${r.approved?'checked':''}>已核正式工艺表</label></div><button type="button" class="text-btn" data-action="remove-rule">移除</button></div>
    <div class="studio-fields"><label class="field">工艺表或试折记录<input data-field="source" maxlength="400" value="${h(r.source)}" ${r.approved?'required':''}></label>
      <label class="field">适用客户（选填）<input data-field="account" maxlength="100" value="${h(r.account)}"></label>
      <label class="field">限定原 STEP（选填，SHA-256）<input data-field="step_sha256" list="recipeSources" maxlength="64" value="${h(r.step_sha256)}"></label></div></div>`;
}
function rules(){
  const s=ruleSet;
  const saved=s.recipe_bindings||[], catalog=s.recipe_catalog||[];
  const editions=[...catalog,...saved.filter(x=>!catalog.some(y=>x.id===y.id&&x.version===y.version))];
  const bindings=()=>Array.from(document.querySelectorAll('[data-recipe-index]:checked'),
    el=>({id:editions[el.dataset.recipeIndex].id,version:editions[el.dataset.recipeIndex].version}));
  main.innerHTML=pageHead('测试规则','所有工单和示例共用，按材料、板厚、内半径和角度匹配。')+
    `<section class="panel"><div class="section-head"><h2>折弯扣除表</h2><span class="meta">第 ${s.revision} 版 · ${s.rules.length} 条</span></div>
    <p class="hint">角度填从平板折过的角度。录入扣除值、勾选「已核正式工艺表」并填写来源后，后续工单会自动匹配。平板的内半径和扣除值可留空。</p>
    <form id="rulesForm"><datalist id="recipeSources">${catalog.map(r=>`<option value="${h(r.digest)}">${h(r.label)}</option>`).join('')}</datalist>
    <div id="rulesList">${s.rules.map(ruleRow).join('')}</div>
    ${!s.rules.length?'<p class="hint gap" id="noRules">还没有折弯规则。</p>':''}
    <div class="actions gap">${btn('添加折弯规则','add-rule','','plus')}</div>
    ${guideTable(s.guides)}
    <details class="studio-section"><summary>首传时应用的图纸工艺（${saved.length} 项已启用）</summary>
    <p class="hint">选择本工单已核实的配准版次。程序核对原 STEP、依据文件、装配位置和孔位后应用。</p>
    ${editions.map((r,i)=>`<label class="check"><input type="checkbox" data-recipe-index="${i}"
      ${saved.some(x=>x.id===r.id&&x.version===r.version)?'checked':''}>${h(r.label)} · ${h(r.version.slice(0,12))}</label>
      <p class="hint">${h(r.source)} · ${h(r.source_documents.map(d=>d.file+' ('+d.sha256.slice(0,12)+')').join('、'))}</p>`).join('')}</details>
    <div class="actions gap"><button class="btn primary" type="submit">${icon('check')}保存规则</button></div></form></section>`;
  mountProcessCatalog();
  bindExperiencePicker($('#rulesExperiences'),s.guides);
  for(const row of document.querySelectorAll('.guide-row'))syncGuideRow(row);
  $('#guideRows').onchange=e=>{
    if(['kind','auto_match','tool_shape'].includes(e.target.dataset.guide))syncGuideRow(e.target.closest('.guide-row'));
  };
  $('#rulesList').onchange=e=>{
    if(e.target.dataset.field==='approved')e.target.closest('.rule-row').querySelector('[data-field="source"]').required=e.target.checked;
  };
  const readRows=()=>[...document.querySelectorAll('.rule-row')].map(row=>Object.fromEntries(
    [...row.querySelectorAll('[data-field]')].filter(i=>!i.hasAttribute('data-legacy-angle')||i.valueAsNumber!==90)
      .map(i=>[i.dataset.field,i.type==='checkbox'?i.checked:i.value.trim()])));
  const initialRows=JSON.stringify([readRows(),readGuides(),bindings()]);
  $('#rulesForm').onsubmit=async e=>{
    e.preventDefault();
    const entries=readRows(), guides=readGuides();
    const selected=bindings();
    if(JSON.stringify([entries,guides,selected])===initialRows){showToast('当前规则没有改动。');return;}
    await attempt(async()=>{await api('/api/rules',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({rules:entries,guides,recipe_bindings:selected,revision:s.revision})});await refresh();showToast('规则已保存，已有订单可重新计算。');});
  };
}
function drawing(part){
  if(!part.preview)return `<div class="drawing"><span class="meta">此零件暂未生成展开图</span></div>`;
  const [w,height]=part.size;
  const margin=Math.max(w,height)*.04;
  const paths=part.preview.map(r=>'M'+r.map(([x,y])=>`${x} ${height-y}`).join('L')+'Z').join('');
  const lines=part.bends.map(b=>{const a=b.points[0],z=b.points[b.points.length-1];return `<line x1="${a[0]}" y1="${height-a[1]}" x2="${z[0]}" y2="${height-z[1]}" stroke="#be632c" stroke-width="1.5" stroke-dasharray="5 3"/>`;}).join('');
  return `<div class="drawing"><svg role="img" aria-label="零件的实际展开轮廓和折弯线" viewBox="${-margin} ${-margin} ${w+2*margin} ${height+2*margin}"><path d="${paths}" fill="#d7e6e5" fill-rule="evenodd" stroke="#2d5961" stroke-width="1.5"/>${lines}</svg></div>`;
}
const number=n=>String(n).padStart(2,'0');
function partDetail(p){
  const t=p.status;
  let controls='';
  if(t==='material')controls=btn('选择材料','material','primary');
  if(t==='expert')controls=`<a class="btn" href="${jobUrl()}/handoff">${icon('download')}下载给师傅的资料</a><a class="link" href="#rules">查看测试规则 ${icon('arrow')}</a>`;
  if(t==='review' && !p.check_blockers)controls=expert?btn('核准这份初稿','approve','primary','check'):`<a class="btn" href="${jobUrl()}/handoff">${icon('download')}下载给师傅的资料</a>`;
  if(expert && p.detailLoaded && !current.stale && !current.needs_upgrade){
    controls=btn('编辑零件与工序','studio','primary','tool')+btn('本件工艺要求','requirements');
    if(p.classification==='make' && p.size)controls+=btn('比对人工 DXF','reference-dxf');
    if(p.reviewable && !p.signed)controls+=btn('核准此版','approve','','check');
    controls+=btn('退回复核','return-review');
    if(p.n<1000000)controls+=btn('从此实体拆出板坯','add-blank');
    else controls+=btn('移除新增板坯','remove-blank');
  }
  if(p.material && !current.stale && t!=='material')controls+=btn('更正材料','material');
  if(p.quality_level==='A') controls+=`<a class="btn primary" href="${jobUrl()}/parts/${p.n}/qualified-dxf?run=${encodeURIComponent(current.run)}">${icon('download')}下载本件合格 DXF</a>`;
  const gradeLabel={A:'A · 加工图验收通过',B:'B · 待核',C:'C · 禁止加工交付'}[p.quality_level];
  return `<div class="section-head"><h2>零件 ${number(p.n)} · ${h(p.part_name || p.kind)}</h2>${p.classification==='make' && gradeLabel ? `<span class="chip ${p.quality_level==='A'?'ready':p.quality_level==='C'?'expert':'review'}">${gradeLabel}</span>` : chip(t)}</div>
  ${drawing(p)}${partDetails(p)}<div class="stats-line"><span>材料 <b>${h(p.material || '待补充')}</b></span><span>板厚 <b>${h(p.thickness??'—')} mm</b></span>${p.size?`<span>展开 <b>${p.size.join(' × ')} mm</b></span>`:''}</div>
  <p class="instruction">${h(current.stale?'测试规则已变更，请按最新规则重新计算。':p.reason)}</p>
  ${checkResults(p)}${reviewDiagnostics(p,false)}${p.note?`<p class="hint">工艺备注　${h(p.note)}</p>`:''}<div class="actions">${controls}${btn('展开版本对比','intake-version')}</div>`;
}
function progressText(job){
  const progress=job.progress||{};
  const title={PARSING:'正在读取 STEP',SPLITTING:'正在解析装配',RECOGNIZING:'正在识别板件',UNFOLDING:'正在计算展开',VALIDATING:'正在复读切割 DXF'}[progress.stage];
  return (title||'等待计算')+(progress.part&&progress.total?` · 第 ${progress.part} / ${progress.total} 件`:'');
}
function detail(){
  const j=current;
  if(j.intake && !intakeState.classic && !intakeState.legacy && ['done','processing'].includes(j.state)){
    renderGuidedOrder(j);return;
  }
  if(j.intake && !intakeState.legacy && (j.state==='done'||j.parts.length||j.references?.length||assemblyUsesGroups(j))){
    renderIntake(j);
    return;
  }
  const count=j.parts.filter(p=>p.signed).length;
  const head=pageHead(j.filename,`测试规则 V${j.revision}`);
  const back='<a class="link" href="#orders">'+icon('back')+'返回订单</a>';
  let body='';
  if(j.state==='processing')body=`<section class="panel empty"><div class="spinner"></div><div><h3>${h(progressText(j))}</h3><p>可以离开此页，订单会在本机继续处理。</p>${btn('取消计算','job-cancel')}</div></section>`;
  else if(j.state==='failed'||j.state==='cancelled')body=`<section class="panel"><h2>${j.state==='cancelled'?'已取消计算':'文件未能完成拆图'}</h2><p class="instruction">${h(j.error)}</p>${btn('按本版条件重试','job-retry','','refresh')} <a class="btn" href="${jobUrl()}/handoff">下载原文件和问题说明</a></section>`;
  else{
    position=Math.min(position,Math.max(j.parts.length-1,0));
    const alerts=[...(j.demo?['示例使用演示板材，按本版测试规则展开。']:[]),...j.warnings];
    if(j.check_blockers)alerts.unshift(`有 ${j.check_blockers} 项工艺要求与图纸不符。请在零件清单查看差异后再签发。`);
    if(j.needs_upgrade)alerts.push('这是此前计算的订单，重新计算后可使用网页改图和整单签发。');
    if(j.stale) alerts.push('测试规则已更新。请重新计算，再下载加工包。');
    body=`<div class="stack">${alerts.map(s=>`<div class="callout">${h(s)}</div>`).join('')}
      <section class="panel section-head"><div><h2>拆图结果</h2><p class="sub">${j.order_sets} 套 · ${j.parts.length} 个实体位置 · ${count} 件已核准</p></div><div class="actions">${btn('重新计算','recalc','','refresh')}
      ${btn('整单设置','settings')}${btn(expert?'退出核图':'师傅核图','expert','','tool')}${j.intake?btn('返回逐件确认','intake-return')+btn('返回分步操作','guided-return'):btn('重算并进入分步操作','guided-upgrade')}${j.production_ready?btn('签发并下载整单','issue','primary','download'):''}</div></section>
      ${issueHistory(j)}<div class="stage"><section class="panel"><h2>零件清单</h2><div class="part-menu gap">${j.parts.map((p,i)=>`<button class="part-button" data-index="${i}" aria-pressed="${i===position}"><span>${h(p.part_name || '零件 '+number(p.n))}<small>#${number(p.n)} · ${p.classification==='buy'?'外购':h(p.kind)} · ${p.per_set || 1} 件/套</small></span>${p.check_blockers?`<span class="chip expert">${p.check_blockers} 项差异</span>`:p.signed?'<span class="chip ready">已核准</span>':chip(p.status)}</button>`).join('')}</div></section>
      <section class="panel" id="part">${j.parts.length?partDetail(j.parts[position]):'没有可读取的实体。'}</section></div></div>`;
  }
  main.innerHTML=`<div style="margin-bottom:12px">${back}</div>${head}${body}`;
}
async function loadPart(job,index){
  const part=job.parts[index];
  if(!part||part.detailLoaded||job.state!=='done')return;
  const data=await api('/api/jobs/'+job.id+'/parts/'+part.n+'?run='+job.run);
  if(current!==job)return;
  Object.assign(part,data,{detailLoaded:true});
  if(position===index){
    if(job.intake&&!intakeState.legacy)renderIntakePreview();
    else detail();
  }
}
function active(nav,title){
  $('#crumb').textContent=title;
  document.title=title+' · 折序';
  document.querySelectorAll('[data-nav]').forEach(a=>{
    a.classList.toggle('active',a.dataset.nav===nav);
    if(a.dataset.nav===nav)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');
  });
}
async function refresh(){
  const seq=++renderSeq;
  clearTimeout(poll);
  const [route='home',id]=location.hash.slice(1).split('/');
  const settings=await api('/api/rules');
  if(seq!==renderSeq)return;
  ruleSet=settings;
  $('#ruleMaterials').innerHTML=materialNames().map(name=>`<option value="${h(name)}"></option>`).join('');
  if(route==='job'&&id){
    let job;
    try{job=await api('/api/jobs/'+encodeURIComponent(id)+'?brief=1');}
    catch(error){
      if(error.status===410 && seq===renderSeq){showToast(error.message);location.hash='trash';return;}
      throw error;
    }
    if(seq!==renderSeq)return;
    if(job.state==='processing'&&current?.state==='processing'&&current.id===job.id&&current.run===job.run&&
       current.intake?.stage===job.intake?.stage&&current.parts.length===job.parts.length){
      poll=setTimeout(()=>attempt(refresh),1000);
      return;
    }
    current=job;active('orders','订单详情');detail();
    if(job.state==='done'&&job.parts[position]&&!$('.guided-order')&&(!$('#assemblyWorkspace')||assemblyState.detail))await loadPart(job,position);
    if(current===job&&job.intake)openPendingIntakeEditor();
    if(job.state==='processing')poll=setTimeout(()=>attempt(refresh),1000);
    return;
  }
  current=null;expert=false;
  if(route==='rules'){active('rules','测试规则');rules();return;}
  if(route==='trash'){
    const removed=await api('/api/jobs/trash');
    if(seq===renderSeq){active('orders','订单回收站');orderTrash(removed);}
    return;
  }
  const list=await api('/api/jobs');
  if(seq!==renderSeq)return;
  jobs=list;
  if(route==='pending'){active('pending','待处理问题');orders(true);}
  else if(route==='orders'){active('orders','全部订单');orders();}
  else{active('home','拆图工作台');home();}
  if(jobs.some(j=>j.state==='processing'))poll=setTimeout(()=>attempt(refresh),2000);
}
const dialog=$('#dialog');
function modal(title,body,submitLabel,onSubmit){
  $('#dialogBody').innerHTML=`<div class="dialog-head"><h2>${h(title)}</h2><button type="button" class="iconbtn" data-action="cancel" aria-label="关闭">${icon('close')}</button></div>${body}
  <p class="error" id="dialogError" role="alert"></p><div class="actions">${btn('取消','cancel')}<button class="btn primary" type="submit">${submitLabel}</button></div>`;
  dialog.classList.toggle('wide-dialog',!!$('#studioEditor'));dialogSubmit=onSubmit;dialog.showModal();
}
$('#dialogForm').onsubmit=async e=>{
  e.preventDefault();
  const button=dialog.querySelector('[type=submit]');
  button.disabled=true;$('#dialogError').textContent='';
  try{if(await dialogSubmit()!==false)dialog.close();}catch(e){$('#dialogError').textContent=e.message;}finally{button.disabled=false;}
};
function goJob(j){position=0;expert=false;location.hash='job/'+j.id;}
async function uploadDialog(files){
  const single=files.length===1, file=files[0];
  if(single && (!/\.(stp|step)$/i.test(file.name)||!file.size||file.size>160*1024*1024)){showToast('请选择有效的 STP / STEP 文件，最大 160 MB。');return;}
  let templates;
  try { templates=(await api('/api/process-templates')).templates.filter(t=>t.active); }
  catch(e){ showToast(e.message); return; }
  const templateField=templates.length?`<label class="field">本单工艺模板<select id="uploadTemplate">
    <option value="">按本单规则逐件确认</option>${templates.map(t=>`<option value="${h(t.id)}">${h(t.name)} · V${h(t.revision)} · ${h(t.material.grade)}</option>`).join('')}</select></label>`:'';
  const fileSummary=single?h(file.name):`${files.length} 个文件`;
  let previewDigest='';
  modal('导入 STP 文件',`<div class="file-block">${icon('box')}<div><strong>${fileSummary}</strong><div class="meta">${(files.reduce((sum,f)=>sum+f.size,0)/1048576).toFixed(2)} MB</div></div></div>
    ${single?'<div id="uploadPreview" aria-live="polite">正在读取原件单位、包围盒和装配数量…</div>':''}
    <label class="field">订单套数<input id="setsInput" type="number" min="1" max="100000" value="1"></label>
    <label class="field">客户（选填）<input id="accountInput" maxlength="100"></label>${templateField}
    <details><summary>预填已知材料（选填）</summary>${materialPicker('uploadMaterial','工单材料')}</details>
    <label class="check"><input type="checkbox" id="reuseInput" checked>完全相同的复单查找上次签发的工艺</label>`,single?'确认并创建工单':'读取 STEP',async()=>{
    const form=new FormData();
    for(const entry of files)form.append(single?'file':'files',entry);
    if(previewDigest)form.append('preview_sha256',previewDigest);
    form.append('intake','1');
    const material=materialValue('uploadMaterial');
    if(material)form.append('material',material);
    form.append('order_sets',$('#setsInput').value||'1');form.append('reuse',$('#reuseInput').checked?'yes':'no');
    const account=$('#accountInput').value.trim();
    if(account)form.append('account',account);
    if($('#uploadTemplate')?.value)form.append('process_template_id',$('#uploadTemplate').value);
    if(single){goJob(await api('/api/jobs',{method:'POST',body:form}));return;}
    const response=await workbenchFetch('/api/jobs/batch',{method:'POST',body:form});
    const result=await response.json();
    if(!Array.isArray(result.results))throw new Error(result.error||'批量导入失败');
    const rows=result.results.map(r=>`<li>${r.id?`<a href="#job/${encodeURIComponent(r.id)}">${h(r.filename)}</a>`:`${h(r.filename)} · ${h(r.error)}`}</li>`);
    modal('批量导入结果',`<ul id="batchResults">${rows.join('')}</ul>`,'完成',refresh);
    $('#batchResults').onclick=e=>{if(e.target.closest('a'))dialog.close();};
    return false;
  });
  if(single){
    const preview=$('#uploadPreview'), submit=dialog.querySelector('[type=submit]');
    submit.disabled=true;
    const form=new FormData();
    form.append('file',file);
    try{
      const info=await api('/api/step-preview',{method:'POST',body:form});
      if(!preview.isConnected||!dialog.open)return;
      previewDigest=info.sha256;
      preview.innerHTML=reviewSource(info);
      preview.querySelector('details').open=true;
    }catch(error){
      if(!preview.isConnected||!dialog.open)return;
      preview.textContent=error.message;
      submit.textContent='创建工单并记录解析结果';
    }finally{
      submit.disabled=false;
    }
  }
}
async function attempt(fn){try{await fn();}catch(e){showToast(e.message || '操作失败，请重试。');}}
async function dispatch(action,el){
  if(action==='trash-order'){
    const job=jobs.find(j=>j.id===el.dataset.job);
    if(!job)return;
    modal('删除订单',`<p>将「${h(job.filename)}」移到回收站？${job.state==='processing'?'正在运行的计算会停止。':''}可在回收站恢复原文件和工单记录。</p>`,'移到回收站',async()=>{
      await api('/api/jobs/'+encodeURIComponent(job.id),{method:'DELETE',headers:{'Content-Type':'application/json'},body:JSON.stringify({run:job.run})});
      await refresh();showToast('订单已移到回收站。');
    });return;
  }
  if(action==='restore-order'){
    await post('/api/jobs/'+encodeURIComponent(el.dataset.job)+'/restore',{run:el.dataset.run});
    await refresh();showToast('订单已恢复，可在全部订单中打开。');return;
  }
  if(action==='guided-return'){guidedEnter(current);guidedGo(guidedOrder.step);return;}
  if(action.startsWith('intake-')){await intakeAction(action,el);return;}
  if(await studioAction(action,el))return;
  if(action==='choose'){$('#file').click();return;}
  if(action==='job-cancel'||action==='job-retry'){
    await post(jobUrl()+(action==='job-cancel'?'/cancel':'/retry'),{run:current.run});await refresh();return;
  }
  if(action==='cancel'){dialog.close();return;}
  if(action==='demo'){
    el.disabled=true;
    try{
      const form=new FormData();form.set('intake','1');
      goJob(await api('/api/example',{method:'POST',body:form}));
    }finally{el.disabled=false;}
    return;
  }
  if(action==='add-rule'){$('#noRules')?.remove();$('#rulesList').insertAdjacentHTML('beforeend',ruleRow());$('#rulesList').lastElementChild.querySelector('input').focus();return;}
  if(action==='remove-rule'){el.closest('.rule-row').remove();return;}
  if(action==='recalc'||action==='guided-upgrade'){
    await post(jobUrl()+'/recalculate',{run:current.run,guided:action==='guided-upgrade'});
    expert=false;await refresh();return;
  }
  if(action==='expert'){expert=!expert;detail();return;}
  const p=current?.parts[position];
  if(action==='requirements'){openCheckEditor(p);return;}
  if(action==='reference-dxf'){openReferenceDxf(p);return;}
  if(action==='material'){modal('指定零件材料',`<p class="sub">零件 ${number(p.n)} 将按所选材料重新匹配规则。</p>${materialPicker('answer','材料',p.material,true)}`,'保存并重新计算',async()=>{
    await post(jobUrl()+'/material',{part:p.n,material:materialValue('answer'),run:current.run});await refresh();
  });return;}
  if(action==='return-review'){modal('退回复核',`<label class="field">审核人<input id="reviewer" required maxlength="100"></label>
    <label class="field">审核依据<input id="basis" required maxlength="400"></label>
    <label class="field">退回原因<textarea id="note" required maxlength="400"></textarea></label>`,'保存退回记录',async()=>{
      await post(jobUrl()+'/return-review',{part:p.n,run:current.run,reviewer:$('#reviewer').value,basis:$('#basis').value,note:$('#note').value});await refresh();
    });}
  if(action==='approve'){modal('师傅核准初稿',`<p class="sub">核准记录对应当前零件的图形、材料、工艺及测试规则版本。整单所有零件和外购明细核准后可签发。</p>
    <p class="gap"><a class="link" href="${jobUrl()}/handoff">${icon('download')}下载核对初稿和原文件</a></p>
    <label class="field">审核人<input id="reviewer" required maxlength="100"></label>
    <label class="field">审核依据<input id="basis" required maxlength="400" value="${h(p.acceptance?.drawing||'')}"></label>
    <label class="field">工艺备注（随加工单导出）<textarea id="note" maxlength="400" rows="2"></textarea></label>
    ${confirmationFields(p)}<label class="check"><input id="checked" type="checkbox" required>我已核对本版切割轮廓、材料、折弯方向及后续工序，确认本版可用。</label>`,'核准此零件',async()=>{
      const confirmed=[...dialog.querySelectorAll('[data-confirm]:checked')].map(el=>el.dataset.confirm);
      await post(jobUrl()+'/approve',{part:p.n,run:current.run,confirmed,checked:$('#checked').checked,
        reviewer:$('#reviewer').value,basis:$('#basis').value,note:$('#note').value});await refresh();
    });}
}
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-action],[data-index]');
  if(!el)return;
  if(el.hasAttribute('data-index')){position=Number(el.dataset.index);detail();attempt(()=>loadPart(current,position));return;}
  attempt(()=>dispatch(el.dataset.action,el));
});
$('#file').onchange=e=>{const files=[...e.target.files];e.target.value='';if(files.length)uploadDialog(files);};
document.addEventListener('change',e=>{
  const select=e.target.closest('[data-material-select]');
  if(!select)return;
  const entry=select.closest('.material-picker').querySelector('[data-material-entry]');
  const manual=select.selectedOptions[0].hasAttribute('data-manual');
  entry.hidden=!manual;
  const input=entry.querySelector('input');
  input.disabled=!manual;
  if(manual)input.focus();
});
window.addEventListener('hashchange',()=>{position=0;expert=false;resetIntake();attempt(refresh);});
attempt(async()=>{
  const health=await api('/api/health');
  $('#logoutForm').hidden=!health.login_required;
});
attempt(refresh);
