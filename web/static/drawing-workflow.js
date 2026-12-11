'use strict';

function drawingWorkflowButton(part){
  return part && part.classification!=='buy' && current.state==='done'
    ?btn('图上确认工艺','intake-drawing-workflow','','tool'):'';
}

async function openDrawingWorkflow(part){
  if(!part || part.classification==='buy' || current.state!=='done')return;
  const dialog=$('#drawingWorkflow');
  if(dialog.open)return;
  const {id:jobId,run}=current;
  const url=`${jobUrl()}/parts/${part.n}/drawing-workflow`;
  const runQuery=`?run=${encodeURIComponent(run)}`;
  const q=selector=>dialog.querySelector(selector);
  const action=(name,label,style='')=>`<button type="button" class="btn ${style}" data-dw-action="${name}">${label}</button>`;
  const geometryId=id=>String(id);
  const byId=items=>new Map(items.map(item=>[geometryId(item.id),item]));
  const format=value=>Number.isFinite(Number(value))?String(Number(Number(value).toFixed(3))):'待确认';
  const scopeLabel=scope=>scope==='same_revision'?'同图号同版次复用':'仅本单';
  const documentLabel=doc=>`${doc.number} · ${doc.revision} · ${doc.name}`;
  const lineLength=line=>Math.hypot(line.x2-line.x,line.y2-line.y);
  const pointText=entry=>`(${format(entry.x)}, ${format(entry.y)})`;
  const sideLabels={drawing:'人工图纸',model:'本件展开图'};
  const hasPunchSite=current.intake&&intakeQuestions().some(item=>['punch','punch_site'].includes(item.kind)&&intakeEligible(item).includes(part.n));
  const canEdit=!current.stale&&!current.needs_upgrade;
  const stageLabels={anchors:'配准孔',circles:'下料孔',lines:'工艺标线'};
  const panels=Object.entries(sideLabels).map(([side,label])=>`<section class="dw-view" data-dw-side="${side}">
    <div class="dw-view-head"><h3>${label}</h3><div class="dw-view-tools" role="group" aria-label="${label}的视图控制">
      ${side==='drawing'?'<button type="button" class="text-btn" data-dw-labels aria-pressed="true" hidden>文字</button>':''}
      <button type="button" class="iconbtn" data-dw-zoom="out" aria-label="缩小${label}"><svg viewBox="0 0 24 24" class="icon" aria-hidden="true"><path d="M6 12h12"/></svg></button>
      <button type="button" class="iconbtn" data-dw-zoom="in" aria-label="放大${label}">${icon('plus')}</button>
      <button type="button" class="text-btn" data-dw-zoom="fit">全图</button>
    </div></div>
    <div class="dw-canvas"><svg aria-label="${label}" role="img"><g class="dw-drawing"></g><g class="dw-overlay"></g></svg><p class="dw-empty" hidden></p></div>
    <details class="dw-entity-picker"><summary>按坐标选取</summary><div class="dw-entity-options">
      <select class="dw-entity-filter" aria-label="${label}的图层和颜色筛选"></select>
      <select class="dw-entity-value" aria-label="${label}的可选图元"></select>${action('locate','定位')}${action('pick','选取')}</div></details>
  </section>`).join('');

  dialog.innerHTML=`<header class="dw-head dialog-head"><div><h2 id="drawingWorkflowTitle">图上确认工艺</h2>
    <p class="meta">${h(part.part_name)} · 实体 #${h(number(part.n))} · ${h(part.material||'材料待确认')} · ${h(part.per_set||1)} 件/套</p></div>
    <button type="button" class="iconbtn" data-dw-action="close" aria-label="关闭">${icon('close')}</button></header>
    <p class="error dw-error" role="alert" hidden></p>
    <p id="drawingWorkflowLoading" class="dw-message" role="status">正在读取本件展开与图纸记录…</p>
    <div id="drawingWorkflowBody" hidden>
      <div class="dw-source-bar">
        <label class="field dw-document">对照图纸<select id="drawingWorkflowDocument" aria-label="对照图纸与历史版次"></select></label>
        <button type="button" class="btn" data-dw-action="toggle-import" aria-expanded="false" aria-controls="drawingWorkflowImport">${icon('upload')}导入图纸</button>
        ${canEdit?action('edit','材料与数量'):''}
        ${canEdit&&(part.size||hasPunchSite)?action('punch','数冲工艺'):''}
        <button type="button" class="text-btn" data-dw-action="versions">展开版本对比</button>
      </div>
      <form class="dw-import dw-fields" id="drawingWorkflowImport" hidden>
        <label class="field">人工 DWG / DXF<input id="drawingWorkflowFile" name="file" type="file" accept=".dwg,.dxf" required></label>
        <label class="field">图号<input id="drawingWorkflowNumber" name="number" maxlength="100" required></label>
        <label class="field">图纸版次<input id="drawingWorkflowRevision" name="revision" maxlength="80" required></label>
        <button type="submit" class="btn primary" data-dw-action="import">导入并查看</button>
      </form>
      <div id="drawingWorkflowRecord" class="dw-record" hidden></div>
      <div class="dw-workbar" role="group" aria-label="图上选取方式">
        ${Object.entries(stageLabels).map(([mode,label])=>action(mode,label)).join('')}
        ${action('undo','撤回配准')}${action('clear','清空选取')}${action('group','选取可见同组')}
      </div>
      <p id="drawingWorkflowGuide" class="dw-guide" role="status"></p>
      <div class="dw-views">${panels}</div>
      <p class="dw-view-hint meta">滚轮缩放，按住拖动平移。也可用各图下方的坐标列表选取图元。</p>
      <div id="drawingWorkflowSelection" class="dw-selection" aria-label="已选图元"></div>
      <section class="dw-process" aria-labelledby="drawingWorkflowProcess">
        <h3 id="drawingWorkflowProcess">本件工艺依据</h3>
        <div class="dw-fields">
          <label class="field">线段用途<select id="drawingWorkflowLineKind"><option value="mark">打标</option><option value="punch">数冲</option></select></label>
          <label class="field" id="drawingWorkflowMarkFace">工艺面<select id="drawingWorkflowFace"><option value="">请选择</option><option>正面</option><option>反面</option><option>内侧</option><option>外侧</option></select></label>
          <label class="field" id="drawingWorkflowPunchTool" hidden>数冲模具<input id="drawingWorkflowTool" maxlength="100" placeholder="模具名称或编号"></label>
          <label class="field" id="drawingWorkflowPunchDirection" hidden>数冲方向<input id="drawingWorkflowDirection" maxlength="100" list="drawingWorkflowDirections" placeholder="例如内侧凸"></label>
          <datalist id="drawingWorkflowDirections"><option value="内侧凸"><option value="外侧凸"></datalist>
          <label class="field">依据说明<input id="drawingWorkflowSource" maxlength="210" placeholder="例如图纸注记、工艺表或师傅复核记录"></label>
          <label class="field">生效范围<select id="drawingWorkflowScope"><option value="order">仅本单</option><option value="same_revision">同图号同版次复用</option></select></label>
        </div>
        <p class="meta" id="drawingWorkflowScopeNote" hidden>复用时需要重新导入内容完全一致的同图号、同版次文件，并人工确认。</p>
        <section id="drawingWorkflowPreview" class="dw-preview" aria-live="polite" hidden></section>
        <div class="dw-commit">
          <label class="check" id="drawingWorkflowConfirmLabel" hidden><input id="drawingWorkflowConfirmed" type="checkbox"><span id="drawingWorkflowConfirmText">已核对孔径、标线、工艺面和本次生效范围</span></label>
          ${action('preview','预览变更','primary')}${action('apply','确认并应用','primary')}
        </div>
      </section>
      <details class="dw-more" id="drawingWorkflowReuse" hidden><summary>复用同版已确认工艺</summary><div id="drawingWorkflowReuseOptions"></div></details>
      <details class="dw-more" id="drawingWorkflowAttachments"><summary>补充工艺附件</summary>
        <p class="meta">新增附件或上传新版附件后，请重新预览并确认工艺依据。</p>
        <p id="drawingWorkflowAttachmentStatus" class="meta" role="status" hidden></p>
        <ul id="drawingWorkflowAttachmentList"></ul>
        <form class="dw-fields" id="drawingWorkflowAttachment">
          <label class="field">附件<input id="drawingWorkflowAttachmentFile" type="file" name="file" accept=".pdf,.png,.jpg,.jpeg,.csv,.xlsx,.xls,.docx,.txt" required></label>
          <label class="field">附件用途<input name="role" maxlength="80" required placeholder="例如打标位置说明"></label>
          <label class="field">附件版次<input name="revision" maxlength="80" required></label>
          <button type="submit" class="btn">保存附件</button>
        </form>
      </details>
    </div>`;

  const body=q('#drawingWorkflowBody');
  const loading=q('#drawingWorkflowLoading');
  const error=q('.dw-error');
  const importForm=q('#drawingWorkflowImport');
  const attachmentForm=q('#drawingWorkflowAttachment');
  const documentSelect=q('#drawingWorkflowDocument');
  const previewPanel=q('#drawingWorkflowPreview');
  const confirm=q('#drawingWorkflowConfirmed');
  const lineKind=q('#drawingWorkflowLineKind');
  const face=q('#drawingWorkflowFace');
  const tool=q('#drawingWorkflowTool');
  const direction=q('#drawingWorkflowDirection');
  const source=q('#drawingWorkflowSource');
  const scope=q('#drawingWorkflowScope');
  const buttons=new Map([...dialog.querySelectorAll('[data-dw-action]')].map(button=>[button.dataset.dwAction,button]));
  const views=Object.fromEntries([...dialog.querySelectorAll('[data-dw-side]')].map(panel=>[panel.dataset.dwSide,{
    panel,svg:panel.querySelector('svg[role="img"]'),picker:panel.querySelector('.dw-entity-picker'),circles:new Map(),lines:new Map(),box:null,fit:null
  }]));
  let meta,activeDoc,mode='anchors',pending=null,anchors=[],circles=new Set(),lines=new Set(),lastPick=null,preview=null,busy=false,changedEvidence=false;

  const sessionCurrent=()=>current?.id===jobId && current.run===run;
  function requireCurrent(){
    if(!sessionCurrent())throw new Error('本件展开版本已更新。请关闭窗口，从当前版本重新进入。');
  }
  function report(message){
    error.textContent=message;
    error.hidden=!message;
    if(message)error.scrollIntoView({block:'nearest'});
  }
  async function progress(label,task){
    if(busy)return;
    busy=true;
    body.inert=true;
    loading.hidden=false;
    loading.textContent=label;
    report('');
    try{requireCurrent();await task();}catch(e){report(e.message);}finally{
      busy=false;
      body.inert=false;
      loading.hidden=true;
      if(dialog.open && meta)renderState();
    }
  }
  function openImport(open){
    importForm.hidden=!open;
    buttons.get('toggle-import').setAttribute('aria-expanded',String(open));
  }
  async function loadMeta(){
    const data=await api(url+runQuery);
    requireCurrent();
    if(data.run!==run)throw new Error('本件展开版本已更新。请关闭窗口，从当前版本重新进入。');
    meta=data;
  }
  function refreshDocuments(){
    const docs=meta.documents||[];
    documentSelect.innerHTML=docs.length?docs.map(doc=>`<option value="${h(doc.id)}">${h(documentLabel(doc))}${doc.active?'（当前）':'（历史）'}</option>`).join(''):'<option value="">尚未导入</option>';
    documentSelect.value=activeDoc?.id??'';
    documentSelect.disabled=!docs.length;
    const record=q('#drawingWorkflowRecord');
    const rule=meta.rule, currentDocument=docs.find(doc=>doc.active);
    const pendingRule=currentDocument&&currentDocument.id!==rule?.document;
    const problem=meta.problem??(pendingRule?'请核实当前图纸的孔位和工艺线。':part.drawing_workflow_problem);
    record.hidden=!rule&&!problem;
    const savedProcess=rule?.selection?.line_kind==='punch'
      ?[rule.selection.tool,rule.selection.direction].filter(Boolean).join(' · '):rule?.face;
    record.innerHTML=`${rule?`<p><b>${problem?'上次确认工艺':'已确认工艺'}</b>　${h(rule.number)} · ${h(rule.revision)} · ${h(savedProcess)} · ${scopeLabel(rule.scope)}</p><p class="meta">${h(rule.source)}</p>`:''}
      ${problem?`<p class="error">${h(problem)}</p>`:''}`;
    q('#drawingWorkflowAttachmentList').innerHTML=(meta.attachments||[]).map(row=>{
      const path=`${url}/attachment/${encodeURIComponent(row.id)}`;
      const inline=/\.(pdf|png|jpe?g)$/i.test(row.name)?`<a class="link" href="${path}${runQuery}&inline=1" target="_blank" rel="noopener">预览</a>`:'';
      return `<li><span>${h(row.name)} · ${h(row.revision)} · ${h(row.role)}</span>${inline}<a class="link" href="${path}${runQuery}">下载原件</a></li>`;
    }).join('');
    renderReusable();
  }
  function renderReusable(){
    const reusable=(meta.reusable||[]).filter(row=>!activeDoc||row.number===activeDoc.number&&row.revision===activeDoc.revision);
    q('#drawingWorkflowReuse').hidden=!reusable.length;
    q('#drawingWorkflowReuseOptions').innerHTML=reusable.length?`
      <p class="meta">核对当前导入图纸与原工艺所用的文件。应用时将校验文件内容、图号、版次和本件孔位。</p>
      <div class="dw-fields">
        <label class="field">可复用工艺<select id="drawingWorkflowReuseId">${reusable.map(row=>`<option value="${h(row.id)}">${h(row.number)} · ${h(row.revision)}${row.source?` · ${h(row.source)}`:''}</option>`).join('')}</select></label>
        <label class="check"><input type="checkbox" id="drawingWorkflowReuseConfirmed"${activeDoc?.active?'':' disabled'}>已核对本件与该版工艺</label>
        <button type="button" class="btn" data-dw-action="reuse" disabled>复用并应用</button>
      </div><p class="meta" id="drawingWorkflowReuseRule"></p>`:'';
    const select=q('#drawingWorkflowReuseId');
    if(!select)return;
    function renderRule(){
      const rule=reusable.find(row=>row.id===select.value);
      const setup=rule?.selection;
      const process=setup?.line_kind==='punch'?`数冲 · ${setup.tool} · ${setup.direction}`:rule?.face&&`打标 · ${rule.face}`;
      q('#drawingWorkflowReuseRule').textContent=[setup?.circles&&`${setup.circles.length} 个孔`,setup?.lines&&`${setup.lines.length} 条工艺线`,process].filter(Boolean).join(' · ');
      q('#drawingWorkflowReuseConfirmed').checked=false;
    }
    select.onchange=()=>{renderRule();renderState();};
    renderRule();
  }
  function invalidate(){
    preview=null;
    confirm.checked=false;
    previewPanel.hidden=true;
    previewPanel.replaceChildren();
    renderOverlay(views.model);
  }
  function clearSelection(){
    mode='anchors';pending=null;anchors=[];circles.clear();lines.clear();lastPick=null;invalidate();
  }
  function renderDocument(result){
    activeDoc=result?.document??null;
    if(activeDoc){
      activeDoc={...activeDoc,...(meta.documents||[]).find(doc=>doc.id===activeDoc.id)};
    }
    clearSelection();
    const drawing=result?.drawing;
    renderGeometry(views.drawing,drawing?.circles,drawing?.lines,drawing?.paths,drawing?.bounds,drawing?.texts);
    refreshDocuments();
    renderState();
  }
  function boundsFor(contours,features,lines=[]){
    let minX=Infinity,minY=Infinity,maxX=-Infinity,maxY=-Infinity;
    function add(x,y){minX=Math.min(minX,x);minY=Math.min(minY,y);maxX=Math.max(maxX,x);maxY=Math.max(maxY,y);}
    for(const path of contours)for(const [x,y] of path.points)add(x,y);
    for(const c of features){const r=c.diameter/2;add(c.x-r,c.y-r);add(c.x+r,c.y+r);}
    for(const l of lines){add(l.x,l.y);add(l.x2,l.y2);}
    return Number.isFinite(minX)?[minX,minY,maxX,maxY]:null;
  }
  const shapeColor=entry=>/^#[\da-f]{6}$/i.test(entry.color||'')?entry.color.toLowerCase():'';
  const groupKey=entry=>[entry.layer||'',shapeColor(entry)].join(' · ');
  function colorStyle(entry){
    const color=shapeColor(entry);
    if(!color)return '';
    const rgb=color.slice(1).match(/../g).map(value=>parseInt(value,16));
    const lighten=.2126*rgb[0]+.7152*rgb[1]+.0722*rgb[2]<89;
    return ` style="--dw-cad-color:${lighten?`color-mix(in srgb,${color},white 52%)`:color}"`;
  }
  function renderGeometry(view,features=[],segments=[],paths=[],bounds,texts=[]){
    view.circles=byId(features);
    view.lines=byId(segments);
    const shape=(items,kind)=>items.map(entry=>{
      const attr=`class="dw-pick" data-dw-kind="${kind}" data-dw-id="${h(entry.id)}"${colorStyle(entry)}`;
      const title=kind==='circle'?`Ø${format(entry.diameter)} mm · ${pointText(entry)}`:`${format(lineLength(entry))} mm · ${pointText(entry)}`;
      const label=`<title>${h(entry.layer?`${entry.layer} · ${title}`:title)}</title>`;
      const coordinates=`x1="${Number(entry.x)}" y1="${-entry.y}" x2="${Number(entry.x2)}" y2="${-entry.y2}"`;
      return kind==='circle'?`<circle ${attr} cx="${Number(entry.x)}" cy="${-entry.y}" r="${entry.diameter/2}">${label}</circle>`
        :`<g ${attr}><line ${coordinates}/><line class="dw-line-hit" ${coordinates}/>${label}</g>`;
    }).join('');
    const labels=texts.map(row=>{
      const x=Number(row.x), y=-row.y, size=Math.max(Number(row.height)||2.5,.1);
      const spans=String(row.text||'').split(/\r?\n/).map((line,i)=>`<tspan x="${x}" dy="${i?size*1.15:0}">${h(line)}</tspan>`).join('');
      return `<text class="dw-annotation" x="${x}" y="${y}" font-size="${size}" transform="rotate(${-Number(row.rotation||0)} ${x} ${y})"${colorStyle(row)}>${spans}</text>`;
    }).join('');
    view.svg.querySelector('.dw-drawing').innerHTML=paths.map(path=>`<polyline class="dw-edge" points="${path.points.map(([x,y])=>`${Number(x)},${-y}`).join(' ')}"${colorStyle(path)}/>`).join('')
      +shape(segments,'line')+shape(features,'circle')+labels;
    const labelsButton=view.panel.querySelector('[data-dw-labels]');
    if(labelsButton)labelsButton.hidden=!texts.length;
    const extent=bounds??boundsFor(paths,features,segments);
    const empty=view.panel.querySelector('.dw-empty');
    empty.hidden=!!extent;
    empty.textContent=view===views.drawing?'导入人工 DWG / DXF 后在此查看图纸。':'此版本缺少可供配准的展开几何。';
    view.svg.hidden=!extent;
    view.box=view.fit=null;
    if(extent){
      const [minX,minY,maxX,maxY]=extent;
      const margin=Math.max((maxX-minX)*.055,(maxY-minY)*.055,1);
      view.fit=[minX-margin,-maxY-margin,maxX-minX+margin*2,maxY-minY+margin*2];
      setView(view,view.fit);
    }
    for(const control of view.panel.querySelectorAll('[data-dw-zoom]'))control.disabled=!extent;
  }
  function renderOverlay(view){
    const rows=anchors.map((pair,index)=>[view===views.drawing?pair.drawing:pair.model,index+1]);
    if(view===views.drawing && pending!==null)rows.push([pending,anchors.length+1]);
    const tags=view.box?rows.map(([id,index])=>{
      const c=view.circles.get(id);
      if(!c)return '';
      const scale=view.svg.getScreenCTM()?.a||1;
      return `<text class="dw-anchor-label" x="${Number(c.x)+6/scale}" y="${-c.y-6/scale}" font-size="${14/scale}">${index}</text>`;
    }).join(''):'';
    function changeCircles(diameters,style){
      return Object.entries(diameters||{}).map(([id,diameter])=>{
        const c=view.circles.get(id);
        return c?`<circle class="${style}" cx="${Number(c.x)}" cy="${-c.y}" r="${diameter/2}"/>`:'';
      }).join('');
    }
    function changeLines(processes,style){
      return (processes||[]).filter(row=>[row.x,row.y,row.x2,row.y2].every(Number.isFinite)).map(row=>
        `<line class="${style}" x1="${row.x}" y1="${-row.y}" x2="${row.x2}" y2="${-row.y2}"/>`).join('');
    }
    const changes=view===views.model&&preview?changeCircles(preview.restored_holes,'dw-withdrawn')+changeLines(preview.removed_processes,'dw-withdrawn')
      +changeCircles(preview.hole_diameters,'dw-proposed')+changeLines(preview.processes,'dw-proposed'):'';
    view.svg.querySelector('.dw-overlay').innerHTML=changes+tags;
  }
  function setView(view,box){
    view.box=box;
    view.svg.setAttribute('viewBox',box.join(' '));
    renderOverlay(view);
  }
  function zoom(view,factor,client){
    if(!view.box)return;
    const [x,y,width,height]=view.box;
    const matrix=view.svg.getScreenCTM();
    if(!matrix)return;
    const focus=client?new DOMPoint(client[0],client[1]).matrixTransform(matrix.inverse()):{x:x+width/2,y:y+height/2};
    const next=Math.max(view.fit[2]/300,Math.min(view.fit[2]*8,width*factor))/width;
    setView(view,[focus.x+(x-focus.x)*next,focus.y+(y-focus.y)*next,width*next,height*next]);
  }
  function candidates(view){
    if(!activeDoc||views.model.circles.size<3)return [];
    if(mode==='anchors'&&anchors.length===3)return [];
    if(mode==='anchors')return view===views.drawing?[...view.circles.values()].filter(row=>!anchors.some(a=>a.drawing===geometryId(row.id)))
      :pending!==null?[...view.circles.values()].filter(row=>!anchors.some(a=>a.model===geometryId(row.id))):[];
    if(view===views.model)return [];
    return [...(mode==='lines'?view.lines:view.circles).values()];
  }
  function renderPicker(view){
    if(!view.picker.open)return;
    const select=view.picker.querySelector('.dw-entity-value');
    const filter=view.picker.querySelector('.dw-entity-filter');
    const previous=select.value;
    const previousGroup=filter.value;
    const options=candidates(view);
    const groups=[...new Map(options.filter(row=>row.layer||row.color).map(row=>[groupKey(row),`${row.layer||'默认图层'} · ${shapeColor(row)||'默认颜色'}`]))];
    filter.innerHTML='<option value="">全部图层与颜色</option>'+groups.map(([key,label])=>`<option value="${h(key)}">${h(label)}</option>`).join('');
    if(groups.some(([key])=>key===previousGroup))filter.value=previousGroup;
    filter.hidden=groups.length<2;
    const rows=options.filter(row=>!filter.value||groupKey(row)===filter.value);
    select.innerHTML=rows.length?rows.map(row=>`<option value="${h(row.id)}">${h(row.id)} · ${mode==='lines'?format(lineLength(row)):`Ø${format(row.diameter)}`} mm · ${pointText(row)}</option>`).join(''):'<option value="">这一步没有可选图元</option>';
    if([...select.options].some(option=>option.value===previous))select.value=previous;
    select.disabled=!rows.length;
    for(const button of view.picker.querySelectorAll('button'))button.disabled=!rows.length;
  }
  function syncGeometry(view){
    const selected=view===views.drawing?new Set([...circles,...anchors.map(a=>a.drawing),pending]):new Set(anchors.map(a=>a.model));
    const canPickDrawing=view===views.drawing&&!!activeDoc&&views.model.circles.size>=3;
    for(const el of view.svg.querySelectorAll('.dw-pick')){
      const {dwId:id,dwKind:kind}=el.dataset;
      const used=kind==='circle'&&anchors.some(pair=>(view===views.drawing?pair.drawing:pair.model)===id);
      const selectable=mode==='anchors'?kind==='circle'&&!used&&anchors.length<3&&(canPickDrawing||pending!==null&&view===views.model)
        :canPickDrawing&&kind===(mode==='lines'?'line':'circle');
      el.classList.toggle('dw-selectable',selectable);
      el.classList.toggle('dw-selected',kind==='line'?lines.has(id):selected.has(id));
      el.classList.toggle('dw-anchored',used||mode==='anchors'&&view===views.drawing&&pending===id);
    }
    renderPicker(view);
    renderOverlay(view);
  }
  function renderState(){
    const editable=!!activeDoc?.active;
    const complete=anchors.length===3;
    const hasItems=circles.size+lines.size>0;
    const hasModelHoles=views.model.circles.size>=3;
    const punching=lineKind.value==='punch';
    const readyDetails=punching?lines.size>0&&tool.value.trim()&&direction.value.trim():face.value;
    const guide=!hasModelHoles?'本件展开图暂未提供三个可配准圆孔。可先导入图纸、查看来源并核对材料和数量。'
      :!activeDoc?'先导入一张包含本件的人工图纸。'
      :!editable?'正在查看历史图纸。切换到当前图纸后可以预览并应用工艺。'
      :mode==='anchors'?(complete?'三组配准孔已选好。请选下料孔或工艺标线。'
        :pending!==null?`第 ${anchors.length+1} 组 · 在右图选对应孔。`:`第 ${anchors.length+1} 组 · 先在左图选一个圆孔，再选右图中的对应孔。三个孔的位置须不共线。`)
      :mode==='circles'?'在左图选择要采用人工孔径的圆。缩放到本件区域后，可组选画面中同层、同色、同孔径的圆。'
      :`在左图选择${punching?'数冲':'打标'}线段。缩放到本件区域后，可组选画面中同层、同色的线段。`;
    q('#drawingWorkflowGuide').textContent=guide;
    for(const key of Object.keys(stageLabels)){
      const button=buttons.get(key);
      button.setAttribute('aria-pressed',String(key===mode));
      button.disabled=!activeDoc||!hasModelHoles||key!=='anchors'&&!complete;
    }
    buttons.get('undo').disabled=!anchors.length&&pending===null;
    buttons.get('clear').disabled=!anchors.length&&pending===null&&!hasItems;
    buttons.get('group').hidden=mode==='anchors';
    buttons.get('group').disabled=!lastPick;
    buttons.get('preview').disabled=!editable||!complete||!hasItems||!readyDetails||!source.value.trim();
    buttons.get('apply').hidden=!preview;
    buttons.get('apply').disabled=!preview||!confirm.checked;
    q('#drawingWorkflowConfirmLabel').hidden=!preview;
    q('#drawingWorkflowConfirmText').textContent=punching?'已核对孔径、数冲线、模具、方向和本次生效范围':'已核对孔径、标线、工艺面和本次生效范围';
    q('#drawingWorkflowMarkFace').hidden=punching;
    q('#drawingWorkflowPunchTool').hidden=!punching;
    q('#drawingWorkflowPunchDirection').hidden=!punching;
    q('#drawingWorkflowScopeNote').hidden=scope.value!=='same_revision';
    const reuseConfirm=q('#drawingWorkflowReuseConfirmed');
    const reuseButton=q('[data-dw-action="reuse"]');
    if(reuseButton)reuseButton.disabled=!editable||!reuseConfirm?.checked;
    const pairList=anchors.map((pair,index)=>`<li><strong>${index+1}</strong> ${pointText(views.drawing.circles.get(pair.drawing))} ↔ ${pointText(views.model.circles.get(pair.model))}</li>`).join('');
    const diameters=new Map();
    for(const id of circles){
      const diameter=format(views.drawing.circles.get(id).diameter);
      diameters.set(diameter,(diameters.get(diameter)||0)+1);
    }
    q('#drawingWorkflowSelection').innerHTML=`<div><b>配准 ${anchors.length} / 3</b>${pairList?`<ol>${pairList}</ol>`:''}</div>
      <div><b>下料孔 ${circles.size} 个</b>${diameters.size?`<p>${[...diameters].map(([d,count])=>`Ø${d} × ${count}`).join(' · ')}</p>`:''}</div>
      <div><b>${punching?'数冲':'打标'}线 ${lines.size} 条</b></div>`;
    for(const view of Object.values(views))syncGeometry(view);
  }
  function noncollinear(a,b,c){
    const ax=b.x-a.x,ay=b.y-a.y,bx=c.x-a.x,by=c.y-a.y;
    return Math.abs(ax*by-ay*bx)>1e-8*Math.max(ax*ax+ay*ay,bx*bx+by*by);
  }
  function pick(view,id,kind){
    if(!activeDoc)return;
    report('');
    if(mode==='anchors'){
      if(kind!=='circle'||anchors.length===3)return;
      const side=view===views.drawing?'drawing':'model';
      const point=view.circles.get(id);
      if(!point||anchors.some(pair=>pair[side]===id))return;
      if(anchors.length===2&&!noncollinear(...anchors.map(pair=>view.circles.get(pair[side])),point)){
        report('三个配准孔的位置共线。请选择离前两孔连线更远的孔。');
        return;
      }
      if(side==='drawing')pending=id;
      else if(pending!==null){
        anchors.push({drawing:pending,model:id});
        pending=null;
        if(anchors.length===3)mode='circles';
      }
    } else {
      if(view!==views.drawing)return;
      const chosen=mode==='lines'?lines:circles;
      if(chosen.has(id))chosen.delete(id);else chosen.add(id);
      lastPick=id;
    }
    invalidate();
    renderState();
  }
  function selectGroup(){
    const view=views.drawing;
    const items=mode==='lines'?view.lines:view.circles;
    const seed=items.get(lastPick),matrix=view.svg.getScreenCTM();
    if(!seed||!matrix)return;
    const rect=view.svg.getBoundingClientRect();
    const inView=(x,y)=>{
      const p=new DOMPoint(x,-y).matrixTransform(matrix);
      return p.x>=rect.left&&p.x<=rect.right&&p.y>=rect.top&&p.y<=rect.bottom;
    };
    const chosen=mode==='lines'?lines:circles;
    for(const [id,row] of items){
      if(groupKey(row)===groupKey(seed)&&inView(row.x,row.y)&&(mode==='lines'?inView(row.x2,row.y2):Math.abs(row.diameter-seed.diameter)<.001))chosen.add(id);
    }
    invalidate();renderState();
  }

  function payload(){
    const punching=lineKind.value==='punch';
    const data={run,document:activeDoc?.id,anchors,circles:[...circles],lines:[...lines],face:punching?direction.value.trim():face.value,source:source.value.trim(),scope:scope.value};
    return punching?{...data,line_kind:'punch',tool:tool.value.trim(),direction:direction.value.trim()}:data;
  }
  function showPreview(result){
    preview=result;
    const holeRows=Object.entries(result.hole_diameters||{}).map(([id,diameter])=>{
      const hole=views.model.circles.get(id);
      const before=result.before?.[id]??hole?.diameter;
      return `<tr><td>${h(id)}${hole?` · ${pointText(hole)}`:''}</td><td>Ø${format(before)} mm</td><td>Ø${format(diameter)} mm</td></tr>`;
    });
    const processes=result.processes||[];
    const punching=lineKind.value==='punch';
    const setup=punching?`数冲（PUNCH） · ${tool.value.trim()} · ${direction.value.trim()}`:face.value;
    const operations=processes.map(row=>`<li>${h(row.label||(punching?'数冲线':'打标线'))}${Number.isFinite(row.x)&&Number.isFinite(row.x2)?` · ${pointText(row)} → ${pointText({x:row.x2,y:row.y2})} · ${format(lineLength(row))} mm`:''}</li>`).join('');
    const restored=Object.entries(result.restored_holes||{}).map(([id,diameter])=>{
      const hole=views.model.circles.get(id);
      return `<li>${h(id)}${hole?` · Ø${format(hole.diameter)} mm →`:' ·'} 恢复到 Ø${format(diameter)} mm</li>`;
    });
    const removed=result.removed_processes||[];
    const withdrawals=restored.length||removed.length?`<div class="dw-withdrawal"><h4>撤回上次工艺</h4>
      ${restored.length?`<ul>${restored.join('')}</ul>`:''}${removed.length?`<p>移除上次确认的 ${removed.length} 条工艺线。</p>`:''}</div>`:'';
    previewPanel.innerHTML=`<div class="dw-preview-head"><h3>变更预览</h3><span>配准误差 ${format(result.align_error)} mm</span></div>
      <p>${h(setup)} · ${scopeLabel(scope.value)} · ${h(source.value.trim())}</p>
      ${holeRows.length?`<table><thead><tr><th scope="col">孔位 (mm)</th><th scope="col">当前孔径</th><th scope="col">应用后孔径</th></tr></thead><tbody>${holeRows.join('')}</tbody></table>`:''}
      ${operations?`<p><b>待写入工艺（${processes.length} 项）</b></p><ul>${operations}</ul>`:''}
      ${withdrawals}
      <p class="meta">右图的青色虚线标出本次确认的孔径和标线。${withdrawals?'黄色点线标出恢复的孔径和将被移除的工艺线。':''}应用后可从展开版本对比查看旧版。</p>`;
    previewPanel.hidden=false;
    renderState();
    previewPanel.scrollIntoView({block:'nearest'});
  }
  async function applied(){
    changedEvidence=false;
    dialog.close();
    showToast('图纸工艺已应用，正在更新展开版本。');
    await attempt(refresh);
  }

  dialog.oncancel=event=>{if(busy)event.preventDefault();};
  dialog.onclose=()=>{if(changedEvidence&&sessionCurrent())attempt(refresh);};
  for(const view of Object.values(views)){
    const {svg,panel,picker}=view;
    let drag=null;
    svg.onpointerdown=event=>{
      if(!event.isPrimary||event.button!==0||!view.box)return;
      const matrix=svg.getScreenCTM();
      if(!matrix)return;
      drag={id:event.pointerId,x:event.clientX,y:event.clientY,initial:view.box,scale:matrix.a,moved:false};
    };
    svg.onpointermove=event=>{
      if(!drag||event.pointerId!==drag.id)return;
      const dx=event.clientX-drag.x, dy=event.clientY-drag.y;
      if(!drag.moved&&Math.hypot(dx,dy)<5)return;
      if(!drag.moved){drag.moved=true;svg.setPointerCapture(event.pointerId);svg.classList.add('dw-dragging');}
      const [x,y,w,height]=drag.initial;
      setView(view,[x-dx/drag.scale,y-dy/drag.scale,w,height]);
    };
    const endDrag=()=>{drag=null;svg.classList.remove('dw-dragging');};
    let moved=false;
    svg.onpointerup=()=>{moved=!!drag?.moved;endDrag();};
    svg.onpointercancel=endDrag;
    svg.addEventListener('wheel',event=>{
      event.preventDefault();
      zoom(view,event.deltaY>0?1.22:1/1.22,[event.clientX,event.clientY]);
    },{passive:false});
    svg.onclick=event=>{
      if(moved){moved=false;return;}
      const el=event.target.closest('.dw-selectable');
      if(el)pick(view,el.dataset.dwId,el.dataset.dwKind);
    };
    picker.ontoggle=()=>renderPicker(view);
    picker.querySelector('.dw-entity-filter').onchange=()=>renderPicker(view);
    const labelsButton=panel.querySelector('[data-dw-labels]');
    if(labelsButton)labelsButton.onclick=()=>labelsButton.setAttribute('aria-pressed',String(!svg.classList.toggle('dw-no-labels')));
    panel.querySelector('[data-dw-action="locate"]').onclick=()=>{
      const id=picker.querySelector('.dw-entity-value').value;
      const row=(mode==='lines'?view.lines:view.circles).get(id);
      if(!row||!view.box)return;
      const [, ,width,height]=view.box;
      const length=mode==='lines'?lineLength(row):row.diameter;
      const x=mode==='lines'?(row.x+row.x2)/2:row.x;
      const y=mode==='lines'?(row.y+row.y2)/2:row.y;
      const visibleWidth=Math.max(view.fit[2]/300,Math.min(width,length*13));
      const visibleHeight=height*visibleWidth/width;
      setView(view,[x-visibleWidth/2,-y-visibleHeight/2,visibleWidth,visibleHeight]);
      const element=[...svg.querySelectorAll('.dw-selectable')].find(el=>el.dataset.dwId===id&&el.dataset.dwKind===(mode==='lines'?'line':'circle'));
      svg.querySelector('.dw-located')?.classList.remove('dw-located');
      element?.classList.add('dw-located');
    };
    panel.querySelector('[data-dw-action="pick"]').onclick=()=>{
      const id=picker.querySelector('.dw-entity-value').value;
      if(id)pick(view,id,mode==='lines'?'line':'circle');
    };
    for(const control of panel.querySelectorAll('[data-dw-zoom]'))control.onclick=()=>{
      const direction=control.dataset.dwZoom;
      if(direction==='fit'&&view.fit)setView(view,view.fit);
      else zoom(view,direction==='in'?1/1.35:1.35);
    };
  }

  dialog.oninput=event=>{
    if([lineKind,face,tool,direction,source,scope].includes(event.target))invalidate();
    if(meta)renderState();
  };
  documentSelect.onchange=()=>{
    const id=documentSelect.value;
    if(id)progress('正在读取所选图纸…',async()=>{
      try{renderDocument(await api(`${url}/document/${encodeURIComponent(id)}${runQuery}`));}
      catch(e){documentSelect.value=activeDoc?.id??'';throw e;}
    });
  };
  importForm.onsubmit=event=>{
    event.preventDefault();
    progress('正在解析人工 DWG / DXF…',async()=>{
      const form=new FormData(importForm);
      form.set('run',run);
      const result=await api(url+'/document',{method:'POST',body:form});
      changedEvidence=true;
      await loadMeta();
      renderDocument(result);
      importForm.reset();
      openImport(false);
    });
  };
  attachmentForm.onsubmit=event=>{
    event.preventDefault();
    progress('正在保存工艺附件…',async()=>{
      const form=new FormData(attachmentForm);
      form.set('run',run);
      await api(url+'/attachment',{method:'POST',body:form});
      changedEvidence=true;
      invalidate();
      await loadMeta();refreshDocuments();attachmentForm.reset();
      const status=q('#drawingWorkflowAttachmentStatus');
      status.textContent='附件已保存。请按本次资料重新预览并确认工艺。';
      status.hidden=false;
    });
  };
  dialog.onclick=event=>{
    const button=event.target.closest('[data-dw-action]');
    if(!button||button.disabled||busy)return;
    const type=button.dataset.dwAction;
    if(type==='close'){dialog.close();return;}
    if(type==='toggle-import'){
      openImport(importForm.hidden);
      if(!importForm.hidden)q('#drawingWorkflowFile').focus();
      return;
    }
    if(['versions','edit','punch'].includes(type)){
      const shouldRefresh=changedEvidence;
      changedEvidence=false;
      dialog.close();
      attempt(async()=>{
        if(shouldRefresh)await refresh();
        requireCurrent();
        const index=current.parts.findIndex(row=>row.n===part.n);
        await loadPart(current,index);
        requireCurrent();
        const selected=current.parts[index];
        if(type==='versions')await openReviewVersions(selected);
        else if(type==='punch'){
          const question=current.intake&&intakeQuestions().find(row=>['punch','punch_site'].includes(row.kind)&&intakeEligible(row).includes(part.n));
          if(question&&!intakeState.legacy)await intakeAction('intake-question',{dataset:{question:question.id}});
          else openEditor(selected,false,{kind:'punch',view:'flat'});
        } else openEditor(selected);
      });
      return;
    }
    if(type in stageLabels){mode=type;lastPick=null;renderState();return;}
    if(type==='undo'){
      if(pending!==null)pending=null;else anchors.pop();
      mode='anchors';lastPick=null;invalidate();renderState();return;
    }
    if(type==='clear'){clearSelection();renderState();return;}
    if(type==='group'){selectGroup();return;}
    if(type==='preview'){
      progress('正在校验配准与工艺…',async()=>showPreview(await post(url+'/preview',payload())));
      return;
    }
    if(type==='apply'&&preview&&confirm.checked){
      progress('正在应用并重算本件…',async()=>{await post(url+'/apply',{...payload(),confirmed:true});await applied();});
      return;
    }
    if(type==='reuse'&&q('#drawingWorkflowReuseConfirmed')?.checked){
      progress('正在校验并复用同版工艺…',async()=>{
        await post(url+'/reuse',{run,id:q('#drawingWorkflowReuseId').value,document:activeDoc.id,confirmed:true});
        await applied();
      });
    }
  };

  dialog.showModal();
  await progress('正在读取本件展开与图纸记录…',async()=>{
    await loadMeta();
    const outline=(meta.model?.outline||[]).map(ring=>({points:ring}));
    renderGeometry(views.model,meta.model?.holes||[],[],outline);
    body.hidden=false;
    const doc=meta.documents?.find(row=>row.active);
    renderDocument(null);
    openImport(!doc);
    if(doc){
      documentSelect.value=doc.id;
      renderDocument(await api(`${url}/document/${encodeURIComponent(doc.id)}${runQuery}`));
    }
  });
}
