const processLabels={mark:'激光打标',punch:'数冲工位',cut_open:'独立激光割线',bend:'折弯',hem:'压死边',press:'压铆',weld:'焊接',assembly:'装配',note:'工艺备注'};
const viewLabels={flat:'展开图',top:'俯视 · XY',front:'正视 · XZ',right:'侧视 · YZ'};
const guideFields={name:'工艺或型号',material:'材料',condition:'适用条件',value:'参数与单位',source:'来源（图号、工艺表或试折记录）'};
const bendExtentLabels={centerline:'圆柱轴向范围',flange:'翻边连接范围'};
function bendLength(points){
  const [x,y]=points[0], [endX,endY]=points.at(-1);
  return Math.hypot(endX-x,endY-y).toFixed(3);
}
function guideRow(row={}) {
  return `<div class="guide-row"><label class="field">参数类别<select data-guide="kind">${options(guideKinds,row.kind||'general')}</select></label>${Object.entries(guideFields).map(([k,label])=>`<label class="field">${label}<input data-guide="${k}" ${k==='material'?'list="ruleMaterials"':''} maxlength="400" value="${h(row[k])}" ${['name','value','source'].includes(k)?'required':''}></label>`).join('')}
    <div class="guide-auto" data-guide-auto ${row.kind==='press_hole'?'':'hidden'}>
      <label class="check"><input type="checkbox" data-guide="auto_match" ${row.auto_match?'checked':''}>按型号、板厚及唯一装配孔自动应用</label>
      <div class="studio-fields" data-guide-scope ${row.auto_match?'':'hidden'}>
        <label class="field">适用板厚 mm<input type="number" min="0.001" step="any" data-guide="thickness" value="${h(row.thickness)}"></label>
        <label class="field">压铆面<input maxlength="60" data-guide="face" value="${h(row.face)}"></label>
      </div>
      <p class="hint" data-guide-auto-help ${row.auto_match?'':'hidden'}>请填写适用材料、板厚、压铆面和来源。</p>
      <label class="field">适用客户（留空为工厂通用）<input maxlength="100" data-guide="account" value="${h(row.account)}"></label>
    </div>
    <div class="guide-auto" data-guide-punch ${row.kind==='punch'?'':'hidden'}>
      <label class="field">模具输出轮廓<select data-guide="tool_shape">${options({'':'仅登记说明',line:'直线',rectangle:'矩形'},row.tool_shape||'')}</select></label>
      <div class="studio-fields" data-guide-tool-size ${row.tool_shape?'':'hidden'}>
        <label class="field">模具长度 mm<input type="number" min="0.001" step="any" data-guide="length" value="${h(row.length)}"></label>
        <label class="field" data-guide-width>模具宽度 mm<input type="number" min="0.001" step="any" data-guide="width" value="${h(row.width)}"></label>
      </div>
    </div><button type="button" class="text-btn" data-action="remove-guide">移除</button></div>`;
}
function guideTable(rows) {
  return `<details class="studio-section" open><summary>五金、模具和其他工艺参数（${experienceLibrary.entries.length + rows.length} 项）</summary>
    ${experiencePicker('rulesExperiences')}
    <details class="studio-section"><summary>维护自定义参数（${rows.length} 条）</summary><div id="guideRows">${rows.map(guideRow).join('')}</div>${btn('登记新参数','add-guide','','plus')}</details></details>`;
}
function readGuides() {
  return [...document.querySelectorAll('.guide-row')].map(row=>{
    const inputs=[...row.querySelectorAll('[data-guide]')].filter(el=>!el.closest('[hidden]')&&(el.type!=='checkbox'||el.checked));
    return Object.fromEntries(inputs.map(el=>[el.dataset.guide,el.type==='checkbox'?el.checked:el.type==='number'?Number(el.value):el.value.trim()]));
  });
}
function syncGuideRow(row){
  const auto=row.querySelector('[data-guide-auto]');
  const press=row.querySelector('[data-guide="kind"]').value==='press_hole';
  const enabled=press&&row.querySelector('[data-guide="auto_match"]').checked;
  auto.hidden=!press;
  row.querySelector('[data-guide-scope]').hidden=!enabled;
  row.querySelector('[data-guide-auto-help]').hidden=!enabled;
  for(const key of ['thickness','face']){
    const input=row.querySelector(`[data-guide="${key}"]`);
    input.disabled=!enabled;
    input.required=enabled;
  }
  row.querySelector('[data-guide="material"]').required=enabled;
  const tool=row.querySelector('[data-guide-punch]');
  tool.hidden=row.querySelector('[data-guide="kind"]').value!=='punch';
  const shape=tool.querySelector('[data-guide="tool_shape"]').value;
  tool.querySelector('[data-guide-tool-size]').hidden=!shape;
  tool.querySelector('[data-guide-width]').hidden=shape!=='rectangle';
  for(const key of ['length','width']){
    const input=tool.querySelector(`[data-guide="${key}"]`);
    input.disabled=!!input.closest('[hidden]');
    input.required=!input.disabled;
  }
}
function partDetails(p){
  const path=Array.isArray(p.assembly_path)?p.assembly_path.join(' / '):p.assembly_path;
  const supply=current.intake?.decisions?.[p.n]?.supply;
  return `<div class="meta">${h(path || '')}</div><div class="stats-line"><span>${p.classification==='buy'?'外购明细':'自制板件'}</span><span>本位置 <b>${p.per_set||1} 件/套</b></span><span>订单 <b>${(p.per_set||1)*current.order_sets} 件</b></span>${drawingWorkflowButton(p)}${shopPlanButton(p,supply)}${formingPlanButton(p,supply)}</div>`;
}
function issueHistory(j){
  const records=j.issues||[];
  return `<section class="panel issue-summary"><div><h2>整单交付</h2><p class="sub">${j.review_count?`尚有 ${j.review_count} 个位置需要师傅核准。`:'本版实体已核准。'} ${j.pending_references?`另有 ${j.pending_references} 组非实体附属项，请在整单设置中核对。`:''} ${j.parts.length>1&&!j.assembly_note?'请填写整单装配或独立交付要求。':h(j.assembly_note)}</p></div><a class="link" href="${jobUrl()}/quality-report?run=${encodeURIComponent(j.run)}">下载数字检查报告</a><a class="link" href="${jobUrl()}/handoff">${icon('download')}下载核对稿</a>${records.length?`<details><summary>已签发版本（${records.length}）</summary>${records.map(r=>`<p><a class="link" href="${jobUrl()}/issues/${h(r.id)}">${h(r.filename)}</a>　${h(r.created)}</p>`).join('')}</details>`:''}</section>`;
}
function options(values,currentValue) {
  return Object.entries(values).map(([key,label])=>`<option value="${key}" ${currentValue===key?'selected':''}>${h(label)}</option>`).join('');
}
function field(id,title,value='',attrs=''){
  return `<label class="field">${title}<input id="${id}" value="${h(value)}" ${attrs}></label>`;
}
function textBox(id,title,value='',attrs=''){
  return `<label class="field">${title}<textarea id="${id}" rows="3" ${attrs}>${h(value)}</textarea></label>`;
}
const processSetup={
  mark:[['face','加工面']],
  punch:[['tool','模具'],['direction','凸起方向']],
  press:[['model','五金型号'],['face','压铆面']]
};
function processRow(p={kind:'mark',view:'flat'},intake=false,features=[],sites=[]){
  const fields={x:'起点 X',y:'起点 Y',x2:'终点 X',y2:'终点 Y',radius:'半径 mm',start_angle:'起角 °',end_angle:'终角 °'};
  const inputs=Object.entries(fields).map(([key,label])=>`<label class="field"><span>${label}</span><input data-p="${key}" value="${h(p[key])}" type="number" step="any"></label>`).join('');
  const hole=features.length?`<label class="field">对应孔号（选填）<select data-p="hole_id">
    ${options({'':'请选择孔号',...Object.fromEntries(features.map(f=>[f.id,`${f.id} · Ø${f.diameter} mm`]))},p.hole_id||'')}</select></label>`:'';
  const punchSite=sites.length||p.site_id?`<label class="field">对应数冲工位<select data-p="site_id">
    ${options({'':'独立工位',...Object.fromEntries(sites.map((s,i)=>[s.id,`工位 ${i+1} · (${(s.flat_center||s.world_center||[]).join(', ')}) mm`])),
      ...(p.site_id&&!sites.some(s=>s.id===p.site_id)?{[p.site_id]:'原工位待重新核对'}:{})},p.site_id||'')}</select></label>`:'';
  const setup=intake?Object.entries(processSetup).map(([kind,values])=>`<div class="studio-fields" data-process-setup="${kind}" hidden>
    ${values.map(([key,label])=>`<label class="field">${label}<input data-p="${key}" value="${h(p[key])}" maxlength="140"></label>`).join('')}${kind==='press'?hole:kind==='punch'?punchSite:''}</div>`).join(''):'';
  return `<div class="process-row"><div class="process-top"><label class="field">工序<select data-p="kind">${options(processLabels,p.kind)}</select></label><label class="field">坐标视图<select data-p="view">${options(viewLabels,p.view||'flat')}</select></label><label class="field">几何<select data-p="geometry">${options({line:'直线',arc:'圆弧'},p.geometry||'line')}</select></label><label class="field process-note">要求、安装面或方向<input data-p="label" value="${h(p.label)}" maxlength="400" required></label></div>${setup}<div class="process-xy">${inputs}<button type="button" class="text-btn" data-editor="locate">图上取点</button><button type="button" class="text-btn" data-editor="remove-process">移除</button></div><small data-arc-help>按展开图的 X 轴为 0°，从起角逆时针画到终角。</small><small data-cut-open-help>按展开图的毫米坐标填写两个端点。线段保存在 CUT_OPEN 层。</small></div>`;
}
function syncProcessShape(row){
  const lookup=key=>row.querySelector(`[data-p="${key}"]`);
  const planar=['mark','punch'].includes(lookup('kind').value);
  const arc=planar&&lookup('geometry').value==='arc';
  lookup('geometry').closest('label').hidden=!planar;
  for(const key of ['x2','y2'])lookup(key).closest('label').hidden=arc;
  for(const key of ['radius','start_angle','end_angle'])lookup(key).closest('label').hidden=!arc;
  for(const key of ['x','y'])lookup(key).previousElementSibling.textContent=`${arc?'圆心':'起点'} ${key.toUpperCase()}`;
  row.querySelector('[data-arc-help]').hidden=!arc;
  row.querySelector('[data-cut-open-help]').hidden=lookup('kind').value!=='cut_open';
  for(const section of row.querySelectorAll('[data-process-setup]')){
    section.hidden=section.dataset.processSetup!==lookup('kind').value;
  }
}
function processArcPath(p){
  if(p.radius==null||p.radius<=0||p.start_angle==null||p.end_angle==null||p.y==null)return '';
  const sweep=((p.end_angle-p.start_angle)%360+360)%360;
  if(!sweep)return '';
  const point=deg=>{
    const angle=deg*Math.PI/180;
    return `${p.x+p.radius*Math.cos(angle)} ${-p.y-p.radius*Math.sin(angle)}`;
  };
  return `M${point(p.start_angle)} A${p.radius} ${p.radius} 0 ${sweep>180?1:0} 0 ${point(p.end_angle)}`;
}
function readProcesses(){
  return [...document.querySelectorAll('.process-row')].map(row=>{
    const item={};
    for(const el of row.querySelectorAll('[data-p]')){
      if(el.closest('[hidden]'))continue;
      if(el.type==='number'){if(el.value!=='')item[el.dataset.p]=Number(el.value);}
      else item[el.dataset.p]=el.value.trim();
    }
    return item;
  });
}
function parseContours(text){
  if(!text.trim())return [];
  return text.trim().split(/\n\s*\n/).map(ring=>ring.trim().split('\n').map(line=>{
    const xy=line.trim().split(/[\s,，]+/).map(Number);
    if(xy.length!==2||!xy.every(Number.isFinite))throw Error('每行填写一个 X,Y 坐标；空行分隔每个环。');
    return xy;
  }));
}
function readVector(id){
  const values=$(id).value.trim().split(/[\s,，]+/).map(Number);
  if(values.length!==3||!values.every(Number.isFinite))throw Error('坐标系每行需要三个数值。');
  return values;
}
function openEditor(part,extra=false,focus=null){
  const {run}=current, endpoint=jobUrl()+(extra?'/add-blank':'/edit');
  const isIntake=!!current.intake;
  const edit=extra?{}:structuredClone(part.edit||{});
  const features=extra?[]:(part.hole_features||[]);
  const innerCuts=extra?[]:(part.inner_cut_contours||[]);
  const excluded=new Set(edit.excluded_inner_contours||[]);
  const missingCuts=[...excluded].filter(id=>!innerCuts.some(r=>r.id===id));
  const contourOptions=innerCuts.map((r,i)=>`<option value="${h(r.id)}" ${excluded.has(r.id)?'selected':''}>内轮廓 ${i+1} · 中心 (${r.center.map(v=>v.toFixed(3)).join(', ')}) mm · ${(r.bounds[2]-r.bounds[0]).toFixed(3)} × ${(r.bounds[3]-r.bounds[1]).toFixed(3)}</option>`)
    .concat(missingCuts.map(id=>`<option value="${h(id)}" selected>当前展开无法定位 · ${h(id.slice(0,9))}</option>`)).join('');
  const bends=part.bends||[];
  const extentChoices={...edit.bend_extents};
  const extentCounts=new Map();
  if(!extra)for(const bend of bends){
    if(!bend.extent_key||!bend.extent_choices||!bendExtentLabels[bend.extent_default])continue;
    extentCounts.set(bend.extent_key,(extentCounts.get(bend.extent_key)||0)+1);
  }
  const witnessed=new Set([...extentCounts].filter(([,count])=>count===1).map(([key])=>key));
  const extentRows=bends.map((bend,i)=>{
    const key=bend.extent_key, choices=bend.extent_choices, fallback=bend.extent_default;
    if(!witnessed.has(key))return '';
    const saved=extentChoices[key]||'';
    const labels=Object.fromEntries(Object.entries(bendExtentLabels).map(([value,label])=>
      [value,`${label} ${bendLength(choices[value])} mm`]));
    const midpoint=bend.points[0].map((v,k)=>((v+bend.points.at(-1)[k])/2).toFixed(3)).join(', ');
    return `<label class="field">折位 ${i+1} · 中点 (${midpoint}) mm<select data-bend-extent="${h(key)}">${options({'':`自动 · ${labels[fallback]}`,...labels},saved)}</select><small>本版采用 ${h(bendExtentLabels[saved||fallback])} · ${bendLength(bend.points)} mm</small></label>`;
  }).join('');
  const missingExtents=Object.entries(extentChoices).filter(([key])=>!witnessed.has(key));
  const staleExtentRows=missingExtents.map(([key,value])=>
    `<label class="field">折位端点已无法定位 · ${h(key.slice(0,8))}<select data-bend-extent="${h(key)}">${options({[value]:`保留待核对 · ${bendExtentLabels[value]}`,'':'恢复自动'},value)}</select></label>`).join('');
  let activeExtent=null, initialEdit;
  const views=part.views||[];
  const selected=new Set(features.filter(f=>focus?.holeIds?.has(f.id)).map(f=>f.id)), changes={...(edit.hole_diameters||{})};
  const base=edit.basis||{origin:[0,0,0],x_axis:[1,0,0],y_axis:[0,1,0]};
  const manuals=edit.contours||[];
  const viewChoices=Object.fromEntries(Object.entries(viewLabels).filter(([name])=>name==='flat'||views.some(v=>v.name===name)));
  const initialView=focus?.view&&viewChoices[focus.view]?focus.view:part.preview?'flat':views[0]?.name||'flat';
  const sites=part.punch_sites||[];
  const opRows=(edit.processes||[]).map(op=>processRow(op,isIntake,features,sites)).join('');
  const textRings=manuals.map(r=>r.map(p=>p.join(', ')).join('\n')).join('\n\n');
  const body=`<div id="studioEditor"><div class="studio-summary">${h(current.filename)}　/　${h(part.part_name)}　/　规则 V${current.revision}</div>
  <div class="studio-grid"><section class="studio-board"><div class="view-bar"><label>视图 <select id="editView">${options({...viewChoices,model:'三维原件 · 选面'},initialView)}</select></label><button data-editor="fit" type="button" class="text-btn">适合窗口</button></div>
  <svg id="editorDrawing" role="img" aria-label="工件视图，可点击选孔或定位工序" tabindex="0"></svg><canvas id="solidCanvas" hidden aria-label="可旋转的源模型及固定面选择"></canvas><div id="cursorMm" class="hint">坐标单位 mm · 滚轮缩放</div></section>
  <section class="studio-tools"><div class="studio-fields">${field('editName','图号、零件名或采购型号',extra?'':part.part_name,'maxlength="140"')}<label class="field">类型<select id="editClass">${options({make:'自制板件',buy:'外购件'},edit.classification||'make')}</select></label>${materialPicker('editMaterial','材料',part.material)}${field('editQty','本位置每套数量',edit.per_set||1,'type="number" min="1" max="100000" required')}</div>
  ${textBox('editEvidence','工艺依据（图号、工艺表或试折记录）',edit.evidence||'','maxlength="600"')}
  ${edit.local_edges?`<details open><summary>本件局部割边修订</summary><p>${h(edit.local_edges.evidence)} · ${h(edit.local_edges.reference_file)}</p><p>人工图范围（mm）：${h(edit.local_edges.reference_windows.map(r=>r.join(', ')).join(' / '))}</p><label class="check"><input type="checkbox" id="clearLocalEdges">撤销修边，恢复原展开外形</label></details>`:''}
  <details><summary>选择工艺经验</summary>${experiencePicker('partExperiences')}</details>
  <div id="makeTools"><details ${features.length?'open':''}><summary>修改圆孔 · ${features.length} 处</summary><div class="studio-fields"><label class="field">按原孔径选取<select id="holeGroup"><option value="">点击图上圆孔</option>${[...new Set(features.map(f=>Number(f.original_diameter??f.diameter).toFixed(3)))].map(d=>`<option value="${d}">Ø ${Number(d)} mm</option>`).join('')}</select></label>${field('targetDiameter','目标孔径 mm','','type="number" min="0.001" step="any"')}</div><label class="field">按本件孔组或压铆件规格填孔径<select id="holeSpec"></select></label><div class="actions"><button type="button" data-editor="set-holes" class="btn">应用选中孔</button><button type="button" data-editor="reset-holes" class="text-btn">恢复选中孔</button></div><small id="holeStatus"></small></details>
  ${contourOptions?`<details ${excluded.size?'open':''}><summary>从切割图排除内轮廓</summary><p class="hint">按中心和尺寸选择已确认应移出的内圈。数冲线在工序中独立填写。</p><label class="field">排除的内轮廓<select id="excludedContours" multiple size="7">${contourOptions}</select></label></details>`:''}
  ${extentRows||staleExtentRows?`<details id="bendExtents" open><summary>折位端点</summary><p class="hint">按本单人工图或工艺依据逐条选择。选择自动可恢复程序取值。</p>${extentRows}${staleExtentRows}</details>`:''}
  <details open><summary>工序与图上标注</summary><div id="processRows">${opRows}</div><button type="button" class="btn" data-editor="add-process">添加工序</button></details>
  <details ${edit.native_unfold?'open':''}><summary>FreeCAD 钣金展开</summary><label class="check"><input type="checkbox" id="nativeOn" ${edit.native_unfold?'checked':''}>使用已确认的固定面与补偿重新展开</label><div class="studio-fields">${field('nativeFace','固定面序号（0 为最大平面）',edit.native_unfold?.face??0,'type="number" min="0"')}${field('nativeCount','预期折弯道数',edit.native_unfold?.expected_bends??'','type="number" min="1"')}${field('nativeThick','工艺板厚 mm',edit.native_unfold?.thickness??part.thickness??'','type="number" min="0.01" step="any"')}${field('nativeK','ANSI K（留空按该角度的扣除表）',edit.native_unfold?.k??'','type="number" min="0" max="1" step="any"')}</div></details><details id="manualPanel" ${extra||manuals.length?'open':''}><summary>手工板坯与拆缝</summary><p class="hint">按下料基准填写顶点，首环为外形，其余为内孔，首尾坐标须相同。每行 X,Y，空行分环。也可在图上逐点拾取并精确修改。</p>${textBox('editRings','板坯顶点 mm',textRings)}<div class="actions"><button type="button" class="btn" data-editor="trace">图上采点</button><button type="button" class="text-btn" data-editor="close-ring">闭合当前环</button><button type="button" class="text-btn" data-editor="new-ring">另起一环</button><button type="button" class="text-btn" data-editor="undo-point">撤回末点</button></div>
  ${field('editThickness','人工板坯厚度 mm',edit.thickness??part.thickness??'','type="number" step="any" min="0.001"')}<label class="field">参考平面<select id="basisPlane">${options({custom:'手填坐标系',top:'XY',front:'XZ',right:'YZ'},'custom')}</select></label>
  ${field('basisO','原点 X,Y,Z',base.origin.join(', '))}${field('basisX','横轴方向',base.x_axis.join(', '))}${field('basisY','纵轴方向',base.y_axis.join(', '))}</details></div></section></div></div>`;
  function readEdit(){
    const form={classification:$('#editClass').value,part_name:$('#editName').value.trim(),per_set:Number($('#editQty').value),evidence:$('#editEvidence').value.trim()};
    if($('#clearLocalEdges')?.checked)form.clear_local_edges=true;
    if(form.classification==='make'){
      if($('#nativeOn').checked)form.native_unfold={face:Number($('#nativeFace').value),expected_bends:Number($('#nativeCount').value),thickness:Number($('#nativeThick').value),k:$('#nativeK').value===''?null:Number($('#nativeK').value)};
      form.hole_diameters=changes;form.processes=readProcesses();form.contours=parseContours($('#editRings').value);
      if($('#excludedContours'))form.excluded_inner_contours=[...$('#excludedContours').selectedOptions].map(option=>option.value);
      if($('#bendExtents'))form.bend_extents=extentChoices;
      if(form.contours.length){
        form.thickness=Number($('#editThickness').value);
        form.basis={origin:readVector('#basisO'),x_axis:readVector('#basisX'),y_axis:readVector('#basisY')};
      }
    }
    return form;
  }
  const readForm=()=>({material:materialValue('editMaterial'),edit:readEdit()});
  modal(extra?'新增拆分板坯':'网页改图与工艺复核',body,'保存并重新计算',async()=>{
    const values=readForm();
    if(!extra&&JSON.stringify(values)===initialEdit){showToast('本次没有修改。');return;}
    const result=await post(endpoint,{run,part:part.n,...values});
    if(extra)position=current.parts.length;
    await refresh();
    showToast(result.unchanged?'本次没有修改。':'已保存修改，正在校验本版图形。');
  });
  const board=$('#editorDrawing');
  let pick=null,trace=false,bounds=[0,0,100,100];
  const ringPath=points=>points.length?'M'+points.map(([x,y])=>`${x} ${-y}`).join('L')+'Z':'';
  function render(fit=false){
    const view=$('#editView').value;
    const canvas=$('#solidCanvas');canvas.hidden=view!=='model';board.style.display=view==='model'?'none':'';
    if(view==='model'){
      if(!canvas.dataset.loaded){canvas.dataset.loaded='1';renderSolid(canvas,part,$('#cursorMm'),n=>$('#nativeFace').value=n).catch(e=>{canvas.dataset.loaded='';$('#cursorMm').textContent=e.message;});}return;
    }
    let content='',origin=[0,0],size=part.size||[100,100];
    if(view==='flat'){
      content=(part.preview||[]).map(r=>`<path d="${ringPath(r)}" class="edge"/>`).join('');
      for(const [i,bend] of bends.entries()){
        const key=bend.extent_key, choice=extentChoices[key]||bend.extent_default;
        const points=witnessed.has(key)?bend.extent_choices[choice]||bend.points:bend.points;
        content+=`<polyline points="${points.map(([x,y])=>`${x},${-y}`).join(' ')}" class="${activeExtent===key?'edited':'fold'}"><title>折位 ${i+1} · ${bendLength(points)} mm</title></polyline>`;
      }
      const selectedCuts=new Set([...($('#excludedContours')?.selectedOptions||[])].map(option=>option.value));
      for(const ring of innerCuts.filter(r=>selectedCuts.has(r.id))){
        content+=`<circle class="pin" cx="${ring.center[0]}" cy="${-ring.center[1]}" r="${Math.max(...size,1)*.006}"><title>待排除的切割内轮廓</title></circle>`;
      }
      for(const f of features){
        const radius=(changes[f.id]??f.diameter)/2;
        content+=`<circle data-hole="${h(f.id)}" cx="${f.x}" cy="${-f.y}" r="${radius}" class="hole ${selected.has(f.id)?'selected':''} ${changes[f.id]?'changed':''}"><title>${h(f.id)} · Ø${f.diameter} · ${f.x}, ${f.y}</title></circle>`;
      }
      try{const rings=parseContours($('#editRings').value);for(const r of rings)content+=`<path d="${ringPath(r)}" class="edited"/>`;if(!part.size&&rings[0]){const xs=rings[0].map(p=>p[0]),ys=rings[0].map(p=>p[1]);origin=[Math.min(...xs),Math.min(...ys)];size=[Math.max(...xs)-origin[0],Math.max(...ys)-origin[1]];}}catch{}
    } else {
      const projection=views.find(v=>v.name===view);
      if(projection){origin=projection.origin;size=projection.size;content=`<path class="edge" d="${projection.segments.map(([a,b])=>`M${a[0]} ${-a[1]}L${b[0]} ${-b[1]}`).join('')}"/>`;}
    }
    for(const p of readProcesses().filter(p=>p.view===view&&p.x!=null)){
      if(p.geometry==='arc'){
        const path=processArcPath(p);
        if(path)content+=`<path class="edited" d="${path}"/>`;
      }else content+=p.x2!=null?`<line class="edited" x1="${p.x}" y1="${-p.y}" x2="${p.x2}" y2="${-p.y2}"/>`:`<circle class="pin" cx="${p.x}" cy="${-p.y}" r="${Math.max(...size,1)*.006}"/>`;
    }
    const pad=Math.max(...size,1)*.06;
    if(fit)bounds=[origin[0]-pad,-origin[1]-size[1]-pad,size[0]+2*pad,size[1]+2*pad];
    board.setAttribute('viewBox',bounds.join(' '));board.innerHTML=content;
    $('#holeStatus').textContent=`已选 ${selected.size} 处 · 已修改 ${Object.keys(changes).length} 处${selected.size?` · ${[...selected].slice(0,24).join(" ")}${selected.size>24?" …":""}`:""}`;
  }
  function cursor(e){
    const p=board.createSVGPoint();p.x=e.clientX;p.y=e.clientY;
    const v=p.matrixTransform(board.getScreenCTM().inverse());return [v.x,-v.y].map(n=>Number(n.toFixed(3)));
  }
  function resetPicking(){pick=null;trace=false;$('#cursorMm').textContent='单位 mm · 滚轮缩放';}
  board.onmousemove=e=>{if(!pick&&!trace)$('#cursorMm').textContent=cursor(e).join(', ')+' mm · 滚轮缩放';};
  board.onwheel=e=>{
    e.preventDefault();const [x,y]=cursor(e),k=e.deltaY>0?1.25:.8;
    if(bounds[2]*k<.02||bounds[2]*k>1e7)return;
    bounds=[x+(bounds[0]-x)*k,-y+(bounds[1]+y)*k,bounds[2]*k,bounds[3]*k];board.setAttribute('viewBox',bounds.join(' '));
  };
  board.onclick=e=>{
    const xy=cursor(e);
    if(pick){
      const [a,b]=pick.second?['x2','y2']:['x','y'];
      pick.row.querySelector(`[data-p="${a}"]`).value=xy[0];pick.row.querySelector(`[data-p="${b}"]`).value=xy[1];
      if(!pick.second&&['mark','punch','cut_open'].includes(pick.row.querySelector('[data-p=kind]').value)&&
         pick.row.querySelector('[data-p=geometry]').value!=='arc'){
        pick.second=true;$('#cursorMm').textContent='点击终点';}else resetPicking();
    }else if(trace){
      const input=$('#editRings');input.value+=(input.value&&!input.value.endsWith('\n')?'\n':'')+xy.join(', ');
    }else if(e.target.hasAttribute('data-hole')){
      if($('#holeSpec').value.startsWith('part:'))$('#holeSpec').value='';
      const id=e.target.getAttribute('data-hole');if(selected.has(id))selected.delete(id);else selected.add(id);
    }
    render();
  };
  $('#editView').onchange=()=>{resetPicking();render(true);};
  if($('#excludedContours'))$('#excludedContours').onchange=()=>render();
  if($('#bendExtents'))$('#bendExtents').onchange=e=>{
    const key=e.target.dataset.bendExtent;
    if(e.target.value)extentChoices[key]=e.target.value;
    else delete extentChoices[key];
    if(witnessed.has(key)){
      activeExtent=key;
      const fit=$('#editView').value!=='flat';
      $('#editView').value='flat';resetPicking();render(fit);
    }
  };
  function showMaterialGuides(){
    const material=materialValue('editMaterial');
    const matching=(current.guides||[]).map((guide,index)=>({guide,index}))
      .filter(({guide})=>!guide.material||guide.material===material);
    bindExperiencePicker($('#partExperiences'),matching.map(item=>item.guide),citation=>{
      const evidence=$('#editEvidence');
      if(evidence.value.split('\n').includes(citation)){showToast('本件已引用这条经验。');return;}
      const next=[evidence.value.trimEnd(),citation].filter(Boolean).join('\n');
      if(next.length>evidence.maxLength){showToast(`工艺依据限 ${evidence.maxLength} 字，请先精简已有内容。`);return;}
      evidence.value=next;
      showToast('已填入本件工艺依据，保存零件后生效。');
    });
    const select=$('#holeSpec');
    if(select.value){
      $('#targetDiameter').value='';
      if(select.value.startsWith('part:')){selected.clear();render();}
    }
    select.replaceChildren(new Option('请选择孔组或规格',''));
    const partGroups=new Map();
    if(!extra && material===part.material){
      for(const feature of features){
        const diameter=edit.hole_diameters?.[feature.id];
        if(!(diameter>0) || diameter!==feature.diameter)continue;
        if(!partGroups.has(diameter))partGroups.set(diameter,[]);
        partGroups.get(diameter).push(feature.id);
      }
      for(const [diameter,ids] of partGroups){
        select.add(new Option(`本件已保存 · Ø${diameter} mm · ${ids.length} 个指定孔`,`part:${diameter}`));
      }
    }
    for(const {guide:g,index} of matching){
      if(g.kind==='press_hole')select.add(new Option(`${g.name} · Ø${g.diameter} mm · ${g.condition}`,String(index)));
    }
    select.onchange=()=>{
      if(!select.value)return;
      if(select.value.startsWith('part:')){
        const diameter=Number(select.value.slice(5));
        resetPicking();
        selected.clear();
        for(const id of partGroups.get(diameter))selected.add(id);
        $('#holeGroup').value='';
        $('#targetDiameter').value=diameter;
        $('#editView').value='flat';
        render(true);
        return;
      }
      const g=current.guides[Number(select.value)];
      $('#targetDiameter').value=g.diameter;
      const source=`${g.name} · ${g.condition} · ${g.source}`;
      if(!$('#editEvidence').value.includes(source))$('#editEvidence').value=[$('#editEvidence').value,source].filter(Boolean).join('\n');
    };
  }
  showMaterialGuides();
  $('#editMaterial').closest('.material-picker').addEventListener('input',showMaterialGuides);
  $('#holeGroup').onchange=e=>{if($('#holeSpec').value.startsWith('part:'))$('#holeSpec').value='';selected.clear();if(e.target.value)for(const f of features)if(Number(f.original_diameter??f.diameter).toFixed(3)===e.target.value)selected.add(f.id);$('#editView').value='flat';render(true);};
  $('#targetDiameter').oninput=()=>{$('#holeSpec').value='';};
  $('#editClass').onchange=()=>{$('#makeTools').hidden=$('#editClass').value==='buy';$('#makeTools').querySelectorAll('input,textarea,select').forEach(el=>el.disabled=$('#makeTools').hidden);};
  $('#editClass').onchange();
  $('#basisPlane').onchange=e=>{const pairs={top:[[1,0,0],[0,1,0]],front:[[1,0,0],[0,0,1]],right:[[0,1,0],[0,0,1]]};const axes=pairs[e.target.value];if(axes){$('#basisX').value=axes[0].join(', ');$('#basisY').value=axes[1].join(', ');}};
  $('#processRows').querySelectorAll('.process-row').forEach(syncProcessShape);
  $('#processRows').onchange=e=>{
    const row=e.target.closest('.process-row');
    if(e.target.dataset.p==='kind'){
      const k=e.target.value;row.querySelector('[data-p=view]').value=['weld','assembly','press'].includes(k)?views[0]?.name||'top':'flat';
      if(k==='cut_open')row.querySelector('[data-p=geometry]').value='line';
    }
    if(['kind','geometry'].includes(e.target.dataset.p)){resetPicking();syncProcessShape(row);}
    render();
  };
  $('#editRings').oninput=()=>render();
  $('#studioEditor').onclick=e=>{
    const control=e.target.closest('[data-editor]');if(!control)return;
    const action=control.dataset.editor;const msg=$('#dialogError');msg.textContent='';
    if(action==='fit'){resetPicking();render(true);return;}
    if(action==='set-holes'||action==='reset-holes'){
      const d=Number($('#targetDiameter').value);if(!selected.size||action==='set-holes'&&!(d>0)){msg.textContent='请先选中要修改的孔，并填写有效的目标孔径。';return;}
      for(const id of selected){if(action==='set-holes')changes[id]=d;else delete changes[id];}
    }
    if(action==='add-process'){
      $('#processRows').insertAdjacentHTML('beforeend',processRow(undefined,isIntake,features,sites));
      syncProcessShape($('#processRows').lastElementChild);
    }
    if(action==='remove-process'){resetPicking();control.closest('.process-row').remove();}
    if(action==='locate'){
      const row=control.closest('.process-row'),v=row.querySelector('[data-p=view]').value;
      if(!viewChoices[v]){msg.textContent='此零件尚无所选投影视图。';return;}
      $('#editView').value=v;trace=false;pick={row,second:false};$('#cursorMm').textContent='在图上点击工序位置';render(true);return;
    }
    if(action==='trace'){pick=null;trace=!trace;$('#cursorMm').textContent=trace?'按下料尺寸拾取顶点，完成后再次点击图上采点。':'采点已结束';}
    if(action==='close-ring'){const input=$('#editRings'),rings=input.value.trim().split(/\n\s*\n/),lines=rings.at(-1).split('\n');if(lines.length>=3&&lines[0]!==lines.at(-1))input.value=input.value.trimEnd()+'\n'+lines[0];}
    if(action==='new-ring')$('#editRings').value=$('#editRings').value.trimEnd()+'\n\n';
    if(action==='undo-point')$('#editRings').value=$('#editRings').value.trimEnd().split('\n').slice(0,-1).join('\n');
    render();
  };
  render(true);
  initialEdit=JSON.stringify(readForm());
  if(focus&&['press','punch','mark'].includes(focus.kind)){
    if(selected.size&&focus.kind==='press')$('#targetDiameter').focus();
    else{
      const holder=$('#processRows');
      let row=[...holder.children].find(el=>el.querySelector('[data-p="kind"]').value===focus.kind &&
        (!focus.siteId || el.querySelector('[data-p="site_id"]')?.value===focus.siteId));
      if(!row){
        const view=focus.view&&viewChoices[focus.view]?focus.view:focus.kind==='press'?views[0]?.name||'flat':'flat';
        holder.insertAdjacentHTML('beforeend',processRow({kind:focus.kind,view,site_id:focus.siteId},isIntake,features,sites));
        row=holder.lastElementChild;
        syncProcessShape(row);
      }
      row.querySelector('[data-p="label"]').focus();
    }
  }
}
async function studioAction(action,el){
  if(action==='forming-plan'){
    await openFormingPlan(current.parts.find(part=>part.n===Number(el.dataset.part)));
    return true;
  }
  if(action==='shop-plan'){
    await openShopPlan(current.parts.find(part=>part.n===Number(el.dataset.part)));
    return true;
  }
  if(action==='add-guide'){
    const holder=$('#guideRows');
    holder.insertAdjacentHTML('beforeend',guideRow());
    syncGuideRow(holder.lastElementChild);
    return true;
  }
  if(action==='remove-guide'){el.closest('.guide-row').remove();return true;}
  if(action==='studio'||action==='add-blank'){openEditor(current.parts[position],action==='add-blank');return true;}
  if(action==='remove-blank'){
    const part=current.parts[position];modal('移除本单新增板坯',`<p>从本版清单移除 ${h(part.part_name)}。此前已签发的包仍可下载。</p>`,'移除并重算',async()=>{await post(jobUrl()+'/remove-blank',{part:part.n,run:current.run});position=0;await refresh();});return true;
  }
  if(action==='settings'){
    const refs=current.references||[];
    const refsForm=refs.length?`<details class="studio-section"><summary>非实体附属项（${refs.length} 组）</summary>${refs.map((r,i)=>`<div data-ref="${i}" class="ref-row"><strong>${h(r.name)} · ${r.quantity} 个/套</strong><label class="field">处理方式<select class="ref-kind">${options({'':'待确认',reference:'参考几何',buy:'外购件'},r.disposition||'')}</select></label><label class="field">采购型号<input class="ref-name" value="${h(r.reference_name||'')}"></label><label class="field">工单或图纸依据<input class="ref-source" value="${h(r.evidence||'')}"></label></div>`).join('')}</details>`:'';
    const profile=current.output_profile||{}, layerLabels={CUT:'切割轮廓层',MARK:'打标层',PUNCH:'冲压层',CUT_OPEN:'独立割线层'};
    const optionalLayers={INNER:'孔和闭合槽层（留空沿用切割轮廓层）',BEND:'工艺图折弯层（默认 BEND）'};
    const outputFields=`<details class="studio-section"><summary>图纸单位、精度和图层</summary><div class="studio-fields">
      <label class="field">坐标单位<select id="cutUnits">${options({mm:'毫米',inch:'英寸'},profile.units||'mm')}</select></label>
      ${field('cutPrecision','坐标小数位（留空保留原精度）',profile.decimal_places??'','type="number" min="0" max="12" step="1"')}
      ${Object.entries(layerLabels).map(([key,label])=>field('layer'+key,label,profile.layers?.[key]||key,'required maxlength="255"')).join('')}
      ${Object.entries(optionalLayers).map(([key,label])=>field('layer'+key,label,profile.layers?.[key]||'','maxlength="255"')).join('')}</div></details>`;
    modal('整单设置',field('orderSets','本次生产套数',current.order_sets,'type="number" required min="1" max="100000"')+textBox('assemblyNote','装配、检验或独立交付要求',current.assembly_note,'maxlength="1500"')+refsForm+outputFields,'保存',async()=>{
      const reference_decisions={};for(const row of document.querySelectorAll('[data-ref]')){const disposition=row.querySelector('.ref-kind').value;if(disposition)reference_decisions[refs[Number(row.dataset.ref)].id]={disposition,reference_name:row.querySelector('.ref-name').value,evidence:row.querySelector('.ref-source').value};}
      const output_profile={units:$('#cutUnits').value, decimal_places:$('#cutPrecision').value===''?null:$('#cutPrecision').valueAsNumber,
        layers:Object.fromEntries([...Object.keys(layerLabels),...Object.keys(optionalLayers)].map(
          key=>[key,$('#layer'+key).value.trim()]).filter(([,name])=>name))};
      await post(jobUrl()+'/settings',{run:current.run,order_sets:Number($('#orderSets').value),assembly_note:$('#assemblyNote').value,reference_decisions,output_profile});await refresh();
    });return true;
  }
  if(action==='issue'){
    const job=current,url=jobUrl();
    const issue=async checked=>{const r=await post(url+'/release',{run:job.run,checked});const a=document.createElement('a');a.href=url+'/issues/'+r.id;a.download='';document.body.append(a);a.click();a.remove();await refresh();};
    if(job.repeat_verified){el.disabled=true;try{await issue(false);}finally{el.disabled=false;}}
    else modal('签发整单生产包',`<p class="sub">${h(job.filename)} · ${job.order_sets} 套 · ${job.parts.length} 个位置。签发后保留本版 ZIP。</p><label class="check"><input id="issueChecked" type="checkbox" required>已核对采购件、装配要求、各工序定位和本单总数量。</label>`,'签发并下载',()=>issue($('#issueChecked').checked));
    return true;
  }
  return false;
}
