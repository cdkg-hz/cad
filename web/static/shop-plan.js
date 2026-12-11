'use strict';

const shopKinds={tap:'攻牙',countersink:'锥形沉孔',counterbore:'平底沉孔',weld:'焊接',finish:'去毛刺与表面处理',dimension:'尺寸与公差'};
const shopViewNames={flat:'展开图',top:'成形俯视',front:'成形主视',right:'成形右视'};
const shopResults={pending:'待检',pass:'合格',fail:'不合格',recorded:'已记录'};
const shopHoleKinds=new Set(['tap','countersink','counterbore']);
const shopMetric=value=>typeof value==='number'&&Number.isFinite(value)?String(Number(value.toFixed(4))):'—';
const shopOriginalBore=hole=>hole.original_diameter??hole.diameter;
const shopAssemblyWeld=op=>op?.kind==='weld'&&Array.isArray(op.contacts);

function shopFinishRegion(points){
  return points?.length===2&&points[0][0]!==points[1][0]&&points[0][1]!==points[1][1];
}

function shopPlanButton(part,supply){
  return current.state==='done'&&(supply||part.classification)==='make'
    ?`<button type="button" class="btn" data-action="shop-plan" data-part="${h(part.n)}">${icon('list')}后工序与首件</button>`:'';
}

function shopSegments(paths,closed){
  return paths.flatMap(path=>path.slice(1).map((point,index)=>[path[index],point])
    .concat(closed&&path.length>2?[[path.at(-1),path[0]]]:[]));
}

function shopNearest(segments,point,radius){
  let best=null,bestDist=radius;
  for(const [a,b] of segments){
    for(const vertex of [a,b]){
      const dist=Math.hypot(vertex[0]-point[0],vertex[1]-point[1]);
      if(dist<bestDist){best=vertex;bestDist=dist;}
    }
  }
  if(best)return best;
  for(const [a,b] of segments){
    const dx=b[0]-a[0],dy=b[1]-a[1],length2=dx*dx+dy*dy;
    if(!length2)continue;
    const ratio=Math.min(1,Math.max(0,((point[0]-a[0])*dx+(point[1]-a[1])*dy)/length2));
    const projected=[a[0]+ratio*dx,a[1]+ratio*dy];
    const dist=Math.hypot(projected[0]-point[0],projected[1]-point[1]);
    if(dist<bestDist){best=projected;bestDist=dist;}
  }
  return best;
}

async function openShopPlan(part,initialKind){
  const dialog=$('#shopPlan');
  if(!part||dialog.open)return;
  const job=current;
  const jobEndpoint=`/api/jobs/${encodeURIComponent(job.id)}`;
  const url=`${jobEndpoint}/parts/${part.n}/shop-plan`;
  const batchUrl=`${jobEndpoint}/parts/${part.n}/batch-process`;
  const runQuery=`?run=${encodeURIComponent(job.run)}`;
  const q=selector=>dialog.querySelector(selector);
  const action=(key,label,style='')=>`<button type="button" class="btn ${style}" data-shop-${key}>${label}</button>`;
  const input=(name,label,value='',attrs='')=>`<label class="field">${label}<input name="${name}" value="${h(value)}" ${attrs}></label>`;
  const measurement=(name,label,value,min=0)=>input(name,label,value,`type="number" step="any" min="${min}"`);
  const select=(name,label,choices,value,attrs='')=>`<label class="field">${label}<select name="${name}" ${attrs}>${options(choices,value)}</select></label>`;
  const face=value=>input('face','加工面 / 范围',value,'list="shopPlanFaces" maxlength="80" placeholder="例如内侧"');
  const title=part.part_name||`零件 ${number(part.n)}`;
  let data,plan,activeId=null,view='flat',viewBox=null,busy=false,saved=false,needsReload=false;
  let snapshot='',articleSnapshot='',initialDraft='',weldCatalog;
  const picks=new Map();
  function selection(op){
    if(!picks.has(op.id))picks.set(op.id,{});
    return picks.get(op.id);
  }
  const areDirty=()=>plan&&JSON.stringify(plan)!==snapshot;
  const articleFields=()=>JSON.stringify([...dialog.querySelectorAll('[data-shop-article] input,[data-shop-article] select,[data-shop-article] textarea')]
    .map(el=>el.type==='checkbox'?el.checked:el.value));
  const articleDirty=()=>articleSnapshot&&articleFields()!==articleSnapshot;
  const active=()=>plan?.operations.find(operation=>operation.id===activeId);
  const canEdit=!job.stale&&!job.needs_upgrade;

  dialog.innerHTML=`<header class="shop-head dialog-head"><div><h2 id="shopPlanTitle">后工序与首件</h2>
    <p class="meta">${h(title)} · 实体 #${h(number(part.n))}</p></div><div class="shop-view-tools">
    <button class="btn" type="button" data-shop-inspect disabled>首件检验</button>
    <button class="iconbtn" type="button" data-shop-close aria-label="关闭">${icon('close')}</button></div></header>
    <p class="shop-message error" data-shop-error role="alert" hidden></p>
    <div class="shop-content" data-shop-content><p class="sub" role="status">正在读取本件几何、工序和首件记录…</p></div>`;
  dialog.showModal();
  const content=q('[data-shop-content]');

  function error(message=''){
    const box=q('[data-shop-error]');
    box.textContent=message;
    box.hidden=!message;
    if(message)dialog.scrollTop=0;
  }

  function status(message){
    const box=q('[data-shop-status]');
    if(box)box.textContent=message;
  }

  function readOnly(controls){
    for(const el of controls)el.disabled=!canEdit;
  }

  function setData(result){
    if(data?.run!==result.run)weldCatalog=null;
    picks.clear();
    initialDraft='';
    data=result;
    plan=structuredClone(result.plan||{number:'',revision:'',source:'',require_first_article:false,operations:[]});
    plan.operations??=[];
    snapshot=JSON.stringify(plan);
    if(!active())activeId=plan.operations[0]?.id??null;
    setView(preferredView(active()));
    needsReload=false;
  }

  function availableViews(){
    return Object.fromEntries(Object.entries(shopViewNames).filter(([name])=>name==='flat'?data.outline?.length:
      data.views?.some(projection=>projection.name===name&&projection.segments?.length)));
  }

  function preferredView(op){
    const views=availableViews();
    if(shopAssemblyWeld(op)||shopHoleKinds.has(op?.kind)&&views.flat)return 'flat';
    return [op?.view,view,'flat','front','top','right'].find(name=>Object.hasOwn(views,name))||'flat';
  }

  function setView(name){
    if(view!==name)viewBox=null;
    view=name;
  }

  function operationSummary(op){
    if(shopHoleKinds.has(op.kind))return [op.holes.length?`${op.holes.length} 孔`:'待选孔',op.thread,op.face].filter(Boolean).join(' · ');
    if(op.kind==='finish')return [op.treatment,op.face].filter(Boolean).join(' · ')||'待填处理要求';
    if(shopAssemblyWeld(op))return [`${op.contacts.length} 条接触边`,op.method,op.face].filter(Boolean).join(' · ');
    return [op.label||op.method,op.points?.length===2?shopViewNames[op.view]:'待选两点',op.face].filter(Boolean).join(' · ');
  }

  function renderGroups(focusAttribute){
    const list=q('[data-shop-groups]');
    const scrollTop=list.scrollTop;
    list.innerHTML=plan.operations.length?plan.operations.map((op,index)=>`<li data-shop-operation="${h(op.id)}">
      <button class="shop-group" type="button" aria-pressed="${op.id===activeId}" data-shop-select="${h(op.id)}">
        <b>${index+1}. ${shopKinds[op.kind]}</b><small>${h(operationSummary(op))}</small></button>
      <span class="shop-group-actions"><button type="button" class="text-btn" data-shop-move="-1" ${index?'':'disabled'} aria-label="上移第 ${index+1} 道工序">上移</button>
      <button type="button" class="text-btn" data-shop-move="1" ${index+1===plan.operations.length?'disabled':''} aria-label="下移第 ${index+1} 道工序">下移</button>
      <button type="button" class="text-btn" data-shop-remove aria-label="移除第 ${index+1} 道工序">移除</button></span></li>`).join(''):
      '<li class="hint">从下方添加本件所需的工序或尺寸。</li>';
    list.scrollTop=scrollTop;
    if(!canEdit)list.querySelectorAll('[data-shop-move],[data-shop-remove]').forEach(el=>el.disabled=true);
    if(focusAttribute&&activeId)list.querySelector(`[data-shop-operation="${CSS.escape(activeId)}"] ${focusAttribute}`)?.focus();
  }

  function renderEditor(){
    const op=active();
    const editor=q('[data-shop-editor]');
    if(!op){editor.innerHTML='';return;}
    let fields='';
    if(shopHoleKinds.has(op.kind)){
      fields=face(op.face)+measurement('base_diameter_mm','下料底孔直径（mm）',op.base_diameter_mm);
      if(op.kind==='tap'){
        fields+=input('thread','螺纹规格',op.thread,'maxlength="80" placeholder="例如 M4"')+measurement('pitch_mm','螺距（mm）',op.pitch_mm)
          +select('through','螺纹孔型',{'true':'通孔','false':'盲孔'},String(op.through))
          +(op.through?'':measurement('depth_mm','攻牙深度（mm）',op.depth_mm));
      }else{
        fields+=measurement('diameter_mm','沉孔口径（mm）',op.diameter_mm)+(op.kind==='countersink'
          ?measurement('angle_deg','锥形沉孔夹角（°）',op.angle_deg):measurement('depth_mm','平底沉孔深度（mm）',op.depth_mm));
      }
    }
    if(op.kind==='weld')fields=face(op.face)+input('method','焊接方法',op.method,'maxlength="100"');
    if(op.kind==='finish')fields=face(op.face)+input('treatment','处理方式',op.treatment,'list="shopPlanTreatments" maxlength="100" placeholder="例如去毛刺、打磨、喷粉"');
    if(['weld','finish'].includes(op.kind))fields+=`<label class="field shop-wide">${op.kind==='weld'?'焊接要求':'颜色、外观、遮蔽等要求'}
      <textarea name="requirement" rows="2" maxlength="400">${h(op.requirement)}</textarea></label>`;
    if(op.kind==='dimension')fields=input('label','尺寸名称',op.label,'maxlength="140" placeholder="例如折后高度"')
      +select('axis','标注方向',{aligned:'两点距离',x:'水平距离',y:'垂直距离'},op.axis)
      +measurement('nominal','名义尺寸（mm）',op.nominal)+measurement('minus','下偏差幅值（mm）',op.minus)
      +measurement('plus','上偏差幅值（mm）',op.plus);
    editor.innerHTML=`<h3>${shopKinds[op.kind]}参数</h3><div class="shop-fields">${fields}</div>
      ${shopHoleKinds.has(op.kind)?'<p class="hint" data-shop-bore-note></p>':''}`;
    readOnly(editor.querySelectorAll('input,select,textarea'));
    renderBoreNote();
  }

  function renderBoreNote(){
    const el=q('[data-shop-bore-note]');
    if(!el)return;
    const op=active();
    const different=data.holes?.some(hole=>op.holes.includes(hole.id)&&Math.abs(op.base_diameter_mm-hole.diameter)>0.001);
    el.textContent=different?'保存时，所选孔的割线将按填写的下料底孔直径更新。':'下料割线使用底孔直径。螺纹与沉孔口径写入工艺图。';
    el.classList.toggle('shop-warning-text',Boolean(op.base_diameter_mm&&different));
  }

  function readWeldCatalog(force=false){
    if(weldCatalog&&!force)return;
    const state={status:'loading'};
    weldCatalog=state;
    const validPoint=point=>Array.isArray(point)&&point.length===2&&point.every(Number.isFinite);
    const validPath=(line,min)=>Array.isArray(line)&&line.length>=min&&line.every(validPoint);
    const list=value=>Array.isArray(value)?value:[];
    api(batchUrl+`?run=${encodeURIComponent(data.run)}`).then(result=>{
      state.status='ready';
      state.outline=list(result.outline).filter(line=>validPath(line,2));
      state.groups=list(result.groups).filter(row=>row?.id!=null).map(row=>({...row,id:String(row.id)}));
      state.footprints=list(result.footprints).filter(row=>row&&validPath(row.points,2))
        .map(row=>({...row,group:String(row.group)}));
      state.contacts=list(result.contacts).filter(row=>row?.id&&row.group!=null&&Number.isInteger(row.member)
        &&row.points?.length===2&&validPath(row.points,2))
        .map(row=>({...row,id:String(row.id),group:String(row.group),family:String(row.family??'')}));
      state.warning=list(result.warning).length?result.warning.join('；'):result.warning;
    }).catch(err=>{
      state.status='failed';
      state.warning=err.status?err.message:'装配接触边暂时无法读取。可重新读取装配，或改用手动两点。';
    }).finally(()=>{
      if(weldCatalog===state&&dialog.open&&content.isConnected&&shopAssemblyWeld(active()))renderLocation(drawing);
    });
  }

  function weldChoices(op){
    const live=weldCatalog?.contacts||[];
    const known=new Map(live.map(row=>[row.id,row]));
    // Keep a saved selection visible when the current catalog only returns part of the model.
    const saved=data.plan?.operations?.find(row=>row.id===op.id)?.contacts||[];
    for(const row of [...saved,...op.contacts])if(!known.has(row.id))known.set(row.id,row);
    const owned=new Set(plan.operations.filter(row=>row!==op&&shopAssemblyWeld(row)).flatMap(row=>row.contacts.map(line=>line.id)));
    const {weldGroup}=selection(op);
    const shown=[...known.values()].filter(row=>!weldGroup||row.group===weldGroup||op.contacts.some(line=>line.id===row.id));
    return {known,shown,owned,liveIds:new Set(live.map(row=>row.id))};
  }

  function renderHoleControls(op,paths){
    const enabled=canEdit&&view==='flat';
    const holes=data.holes||[];
    const {holeSeed}=selection(op);
    return `<p class="hint" data-shop-picked role="status"></p>${view!=='flat'?'<p class="hint">切换到展开图后可点选孔位。</p>':''}
      ${holes.length?`<div class="shop-view-tools shop-batch-tools">
        <label>样孔 <select data-shop-hole-seed ${enabled?'':'disabled'}><option value="">选择样孔</option>
        ${holes.map(hole=>`<option value="${h(hole.id)}" ${hole.id===holeSeed?'selected':''}>${h(hole.id)} · 原 Ø${shopMetric(shopOriginalBore(hole))}</option>`).join('')}</select></label>
        ${action('same-bore','全选同原孔径')}${action('hole-region','框选孔心')}${action('clear-holes','清空选孔')}</div>
        <p class="hint" data-shop-hole-region-note ${paths.length?'':'hidden'}></p>
        <details ${view==='flat'?'open':''}><summary>孔位列表</summary><div class="shop-holes">
        ${holes.map(hole=>`<label class="check"><input type="checkbox" data-shop-hole-check="${h(hole.id)}" ${op.holes.includes(hole.id)?'checked':''} ${enabled?'':'disabled'}>
        <span>${h(hole.id)} · Ø${shopMetric(hole.diameter)}${Math.abs(shopOriginalBore(hole)-hole.diameter)>.001?` · 原 Ø${shopMetric(shopOriginalBore(hole))}`:''}
        <small>(${shopMetric(hole.x)}, ${shopMetric(hole.y)}) mm</small></span></label>`).join('')}</div></details>`:''}`;
  }

  function renderWeldControls(op,choices){
    const {shown,owned,liveIds}=choices;
    const {weldGroup,weldSeed}=selection(op);
    const groups=weldCatalog?.groups||[];
    const labels=new Map(groups.map(group=>[group.id,group.label||group.id]));
    const label=row=>`${labels.get(row.group)||row.group} · 实体 #${row.member}`;
    const coords=row=>row.points.map(([x,y])=>`(${shopMetric(x)}, ${shopMetric(y)})`).join(' → ');
    return `<p class="hint" data-shop-picked role="status"></p>
      ${weldCatalog?.status==='loading'?'<p class="hint" role="status">正在从本版装配读取接触边…</p>':''}
      ${weldCatalog?.warning?`<p class="hint shop-warning-text">${h(weldCatalog.warning)}</p>`:''}
      ${weldCatalog?.status==='failed'?`<div class="shop-view-tools">${action('retry-weld','重新读取装配')}</div>`:''}
      ${weldCatalog?.status==='ready'&&!liveIds.size?'<p class="hint">本展开面未找到可定位的装配接触边。可核对装配或改用手动两点。</p>':''}
      ${groups.length||shown.length?`<div class="shop-view-tools shop-batch-tools">
        ${groups.length?`<label>装配组件 <select data-shop-weld-group ${canEdit?'':'disabled'}><option value="">全部组件</option>
        ${groups.map(group=>`<option value="${h(group.id)}" ${group.id===weldGroup?'selected':''}>${h(group.label||group.id)}${Array.isArray(group.members)?` · ${group.members.length} 件`:''}</option>`).join('')}</select></label>`:''}
        ${shown.length?`
        <label>样边 <select data-shop-contact-seed ${canEdit?'':'disabled'}><option value="">选择接触边</option>
        ${shown.filter(row=>!owned.has(row.id)&&liveIds.has(row.id)).map(row=>`<option value="${h(row.id)}" ${row.id===weldSeed?'selected':''}>${h(label(row))} · ${coords(row)}</option>`).join('')}</select></label>
        ${action('same-contact','选同组同类边')}${action('clear-contacts','清空选边')}`:''}</div>`:''}
      ${weldGroup&&!shown.some(row=>row.group===weldGroup&&liveIds.has(row.id))?'<p class="hint">所选组件没有可定位的接触边。可切换组件或核对装配。</p>':''}
      ${shown.length?`<details open><summary>装配接触边</summary><div class="shop-holes shop-contacts">
        ${shown.map(row=>`<label class="check"><input type="checkbox" data-shop-contact-check="${h(row.id)}"
          ${op.contacts.some(line=>line.id===row.id)?'checked':''} ${!canEdit||owned.has(row.id)?'disabled':''}>
          <span>${h(label(row))}<small>${coords(row)} mm${owned.has(row.id)?' · 已在其他工序':!liveIds.has(row.id)?' · 上次保存':''}</small></span></label>`).join('')}</div></details>`:''}
      ${canEdit?`<div class="shop-view-tools" data-shop-manual-mode ${op.contacts.length?'hidden':''}>${action('weld-manual','手动选两点')}</div>`:''}`;
  }

  function renderLocation(record){
    const op=active();
    const holeMode=shopHoleKinds.has(op?.kind);
    const weldMode=shopAssemblyWeld(op);
    const pointMode=op&&!holeMode&&!weldMode;
    const picked=op?selection(op):{};
    const choices=weldMode?weldChoices(op):null;
    const paths=view==='flat'?(data.outline?.length?data.outline:weldMode?weldCatalog?.outline||[]:[]):
      data.views?.find(projection=>projection.name===view)?.segments||[];
    const holes=view==='flat'?data.holes||[]:[];
    const centerHoles=op?.kind==='dimension'?holes:[];
    const panel=q('[data-shop-location]');
    const views=availableViews();
    const footprints=weldMode?weldCatalog?.footprints||[]:[];
    const board=paths.length||choices?.shown.length||footprints.length;
    Object.assign(record,{paint:null,toggleHole:null,toggleContact:null,pick:null,pickCenter:null,vertices:[],
      setHoles:null,setContacts:null});
    panel.innerHTML=`<div class="section-head"><h3>${weldMode?'装配接触边 · 展开图':'零件几何'}</h3><div class="shop-view-tools">
      ${!weldMode&&Object.keys(views).length?`<label>视图 <select id="shopPlanView" aria-label="视图">${options(views,view)}</select></label>`:''}
      ${board?action('fit','全图'):''}</div></div>
      ${board?`<div class="shop-board"><svg data-shop-drawing aria-label="${weldMode?'装配位置及接触边':'本件实际几何'}"></svg></div>`:
        '<p class="shop-empty hint">此零件暂未生成可用的二维几何。</p>'}
      <div class="shop-pick-controls" data-shop-pick-controls></div>`;

    function refreshSelection(selector,selected){
      const ids=new Set(selected);
      for(const el of panel.querySelectorAll(`[data-shop-${selector}-check]`))el.checked=ids.has(el.getAttribute(`data-shop-${selector}-check`));
      renderGroups();
      renderBoreNote();
      updatePicked();
      updateControls();
      record.paint?.();
    }

    if(holeMode)Object.assign(record,{
      setHoles(ids,seed){
        op.holes=[...new Set(ids)];
        if(op.base_diameter_mm==null&&op.holes.length){
          const hole=holes.find(row=>row.id===(seed||op.holes[0]));
          if(hole){
            op.base_diameter_mm=Number(shopMetric(hole.diameter));
            q('[data-shop-editor] input[name="base_diameter_mm"]').value=op.base_diameter_mm;
          }
        }
        refreshSelection('hole',op.holes);
      },
      toggleHole(id,makeSeed){
        if(!holes.some(row=>row.id===id))return;
        if(makeSeed){
          picked.holeSeed=id;
          q('[data-shop-hole-seed]').value=id;
        }
        record.setHoles(op.holes.includes(id)?op.holes.filter(item=>item!==id):[...op.holes,id],id);
      }
    });

    if(weldMode)Object.assign(record,{
      setContacts(contacts){
        if(contacts.length>256){status('每道工序最多可选择 256 条接触边。');return;}
        op.contacts=contacts;
        refreshSelection('contact',op.contacts.map(row=>row.id));
        q('[data-shop-manual-mode]').hidden=op.contacts.length>0;
      },
      toggleContact(id,makeSeed){
        if(choices.owned.has(id))return;
        const prior=op.contacts.find(row=>row.id===id);
        const row=choices.known.get(id);
        if(!row)return;
        if(makeSeed&&choices.liveIds.has(id)){
          picked.weldSeed=id;
          q('[data-shop-contact-seed]').value=id;
        }
        record.setContacts(prior?op.contacts.filter(line=>line.id!==id):
          [...op.contacts,{id:row.id,group:row.group,member:row.member,family:row.family,points:row.points}]);
      }
    });

    if(board){
      const svg=q('[data-shop-drawing]');
      const segments=shopSegments(paths,view==='flat');
      const pts=paths.flat();
      const [min,max]=[[Infinity,Infinity],[-Infinity,-Infinity]];
      const extents=paths.length?pts:[...footprints.flatMap(row=>row.points),...choices.shown.flatMap(row=>row.points)];
      for(const [x,y] of extents){
        min[0]=Math.min(min[0],x);max[0]=Math.max(max[0],x);
        min[1]=Math.min(min[1],y);max[1]=Math.max(max[1],y);
      }
      const span=Math.max(max[0]-min[0],max[1]-min[1],1);
      const pad=span*.08;
      const fit=[min[0]-pad,-max[1]-pad,max[0]-min[0]+2*pad,max[1]-min[1]+2*pad];
      const pathText=(points,closed=false)=>`M${points.map(([x,y])=>`${x} ${-y}`).join('L')}${closed?'Z':''}`;
      const regionPath=([[ax,ay],[bx,by]])=>pathText([[ax,ay],[ax,by],[bx,by],[bx,ay]],true);
      const perimeter=paths.filter(line=>line.length).map(line=>pathText(line,view==='flat')).join('');
      const centers=centerHoles.map(hole=>[hole.x,hole.y]);
      const centerKeys=new Set(centers.map(point=>point.join(',')));
      const centersById=new Map(centerHoles.map(hole=>[String(hole.id),hole]));
      const vertices=[...new Map([...centers,...pts].map(p=>[p.join(','),p])).values()];
      const hasPointTargets=canEdit&&pointMode&&vertices.length<=72;
      const centerRadius=(hole,scale)=>Math.max(scale*2,Math.min(hole.diameter*.45,scale*4));
      function coordinates(event){
        const matrix=svg.getScreenCTM()?.inverse();
        if(!matrix)return null;
        const p=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix);
        return {point:[p.x,-p.y],unitsPerPixel:Math.abs(matrix.a)};
      }
      function nearestCenter({point,unitsPerPixel}){
        let nearest=null,distance=Infinity;
        for(const hole of centerHoles){
          const candidate=Math.hypot(hole.x-point[0],hole.y-point[1]);
          if(candidate<distance&&candidate<=centerRadius(hole,unitsPerPixel)){
            nearest=hole;
            distance=candidate;
          }
        }
        return nearest;
      }
      function paint(){
        const box=viewBox||fit;
        svg.setAttribute('viewBox',box.join(' '));
        const scale=Math.max(box[2]/(svg.clientWidth||460),box[3]/(svg.clientHeight||280));
        const currentPoints=op?.view===view?op.points||[]:[];
        let marks='';
        if(shopFinishRegion(op?.kind==='finish'?currentPoints:null)){
          marks=`<path class="shop-selected-line shop-selected-area" d="${regionPath(currentPoints)}"/>`;
        }else if(currentPoints.length===2)marks=`<path class="shop-selected-line" d="${pathText(currentPoints)}"/>`;
        const marker=([x,y],i,radius,attrs='')=>`<circle cx="${x}" cy="${-y}" r="${radius}" ${attrs}><title>${i} (${shopMetric(x)}, ${shopMetric(y)}) mm</title></circle>`;
        const isHole=hole=>holeMode&&op.holes.includes(hole.id);
        const selectedContacts=new Set(weldMode?op.contacts.map(row=>row.id):[]);
        const selectedMembers=new Set(weldMode?op.contacts.map(row=>row.member):[]);
        const seed=choices?.known.get(picked.weldSeed);
        const assembly=weldMode?footprints.filter(row=>!picked.weldGroup||row.group===picked.weldGroup||selectedMembers.has(row.member))
          .map(row=>`<path class="shop-footprint${selectedMembers.has(row.member)?' is-picked':''}${row.member===seed?.member?' is-seed':''}"
            d="${pathText(row.points,row.points.length>2)}"><title>装配实体 #${h(row.member)}</title></path>`).join('')+
          choices.shown.map(row=>{
            const segment=op.contacts.find(line=>line.id===row.id)||row;
            const segmentPath=pathText(segment.points);
            const label=`实体 #${row.member} 接触边`;
            return `<path class="shop-contact${selectedContacts.has(row.id)?' is-picked':''}${row.id===picked.weldSeed?' is-seed':''}"
              d="${segmentPath}"/>${canEdit&&!choices.owned.has(row.id)?`<path class="shop-weld-hit" d="${segmentPath}"
              data-shop-contact="${h(row.id)}" tabindex="0" role="button" aria-label="${label}"><title>${label}</title></path>`:''}`;
          }).join(''):'';
        svg.innerHTML=`<path class="${view==='flat'?'shop-outline':'shop-projection'}" d="${perimeter}"/>`
          +(weldMode?assembly:holes.map(hole=>`<circle class="shop-hole${isHole(hole)?' is-picked':''}${hole.id===picked.holeSeed?' is-seed':''}" cx="${hole.x}" cy="${-hole.y}" r="${Math.max(hole.diameter/2,scale*2.4)}"/>
            ${holeMode&&canEdit?`<circle class="shop-target" data-shop-hole="${h(hole.id)}" cx="${hole.x}" cy="${-hole.y}" r="${Math.max(hole.diameter/2,scale*7)}">
              <title>${h(hole.id)} · Ø${shopMetric(hole.diameter)} mm</title></circle>`:''}`).join(''))
          +(hasPointTargets?vertices.map((point,i)=>centerKeys.has(point.join(','))?'':marker(point,'定位点',scale*5,`class="shop-vertex" data-shop-point="${i}" tabindex="0" role="button" aria-label="选取定位点 (${shopMetric(point[0])}, ${shopMetric(point[1])}) mm"`)).join(''):'')
          +(canEdit?centerHoles.map(hole=>`<circle class="shop-center-dot" cx="${hole.x}" cy="${-hole.y}" r="${scale*1.4}"/>
            ${marker([hole.x,hole.y],`${h(hole.id)} 孔心`,centerRadius(hole,scale),`class="shop-center-target" data-shop-center="${h(hole.id)}" tabindex="0" role="button" aria-label="选取 ${h(hole.id)} 孔心"`)}`).join(''):'')
          +marks
          +(holeMode&&picked.region?.length===2?`<path class="shop-selected-line shop-batch-region" d="${regionPath(picked.region)}"/>`:'')
          +(holeMode&&picked.corner?marker(picked.corner,'框选起点',scale*4,'class="shop-selected-point"'):'')
          +currentPoints.map((point,i)=>marker(point,`点 ${i+1}`,scale*4,'class="shop-selected-point"')).join('');
      }
      function pickRegion(point){
        if(!picked.corner){picked.corner=point;updatePicked();paint();return;}
        const corner=picked.corner;
        if(!shopFinishRegion([corner,point])){status('请选一个能围成矩形的对角点。');return;}
        picked.region=[corner,point];
        picked.corner=null;
        picked.selectingRegion=false;
        const inside=holes.filter(({x,y})=>[x,y].every((v,i)=>v>=Math.min(corner[i],point[i])-.001&&v<=Math.max(corner[i],point[i])+.001));
        picked.regionCount=inside.length;
        record.setHoles([...op.holes,...inside.map(hole=>hole.id)]);
      }
      function pick(point){
        const prior=op.view===view&&op.points.length<2?op.points:[];
        if(prior.length&&Math.hypot(prior[0][0]-point[0],prior[0][1]-point[1])<.0001){status('第二点须与第一点不同。');return;}
        op.view=view;
        op.points=[...prior,point];
        renderGroups();
        updatePicked();
        updateControls();
        paint();
      }
      function pickCenter(id){
        const hole=centersById.get(id);
        if(hole)pick([hole.x,hole.y]);
      }
      svg.onclick=event=>{
        if(!canEdit||busy)return;
        if(holeMode&&picked.selectingRegion){
          const coords=coordinates(event);
          if(coords)pickRegion(coords.point);
          return;
        }
        const contact=event.target.closest('[data-shop-contact]');
        if(contact&&weldMode){record.toggleContact(contact.dataset.shopContact,true);return;}
        const hole=event.target.closest('[data-shop-hole]');
        if(hole&&holeMode){record.toggleHole(hole.dataset.shopHole,true);return;}
        if(!pointMode)return;
        const vertex=event.target.closest('[data-shop-point]');
        const center=event.target.closest('[data-shop-center]');
        const coords=coordinates(event);
        const nearestHole=coords&&nearestCenter(coords);
        if(nearestHole||center){pickCenter(String(nearestHole?.id??center.dataset.shopCenter));return;}
        const nearest=vertex?vertices[Number(vertex.dataset.shopPoint)]:coords&&shopNearest(segments,coords.point,coords.unitsPerPixel*9);
        if(nearest)pick(nearest);
        else status('请点击图上的轮廓或边线。');
      };
      svg.onkeydown=event=>{
        const target=event.target.closest('[data-shop-point],[data-shop-center],[data-shop-contact]');
        if(!target||!canEdit||busy||![' ','Enter'].includes(event.key))return;
        event.preventDefault();
        if(target.hasAttribute('data-shop-contact')){
          record.toggleContact(target.dataset.shopContact,true);
          svg.querySelector(`[data-shop-contact="${CSS.escape(target.dataset.shopContact)}"]`)?.focus();
        }else if(target.hasAttribute('data-shop-center')){
          pickCenter(target.dataset.shopCenter);
          svg.querySelector(`[data-shop-center="${CSS.escape(target.dataset.shopCenter)}"]`)?.focus();
        }else{
          pick(vertices[Number(target.dataset.shopPoint)]);
          svg.querySelector(`[data-shop-point="${target.dataset.shopPoint}"]`)?.focus();
        }
      };
      svg.addEventListener('wheel',event=>{
        if(!event.ctrlKey)return;
        const coords=coordinates(event);
        if(!coords)return;
        event.preventDefault();
        const box=viewBox||fit;
        const [x,y]=[coords.point[0],-coords.point[1]];
        const scale=event.deltaY<0?.75:1/.75;
        if(box[2]*scale>fit[2]*1.35||box[2]*scale<fit[2]*.025)return;
        viewBox=[x+(box[0]-x)*scale,y+(box[1]-y)*scale,box[2]*scale,box[3]*scale];
        paint();
      },{passive:false});
      record.paint=paint;
      record.pick=pointMode?index=>pick(vertices[index]):null;
      record.pickCenter=pickCenter;
      record.vertices=vertices;
      paint();
    }
    const controls=q('[data-shop-pick-controls]');
    if(holeMode)controls.innerHTML=renderHoleControls(op,paths);
    if(weldMode)controls.innerHTML=renderWeldControls(op,choices);
    if(pointMode)controls.innerHTML=`<p class="hint" data-shop-picked role="status"></p><div class="shop-view-tools">
      ${action('clear-points','清除选点')}${op.kind==='dimension'?action('measured','用两点测得值'):''}</div>
      ${op.kind==='weld'&&canEdit&&!op.points.length?`<div class="shop-view-tools">${action('weld-assembly','选装配接触边')}</div>`:''}
      ${canEdit&&paths.length&&centerHoles.length?`<div class="shop-view-tools shop-coordinates"><label>按孔号取孔心
      <select data-shop-hole-center><option value="">请选择孔位</option>${centerHoles.map(hole=>`<option value="${h(hole.id)}">${h(hole.id)} · Ø${shopMetric(hole.diameter)} · (${shopMetric(hole.x)}, ${shopMetric(hole.y)}) mm</option>`).join('')}</select></label>
      <button type="button" class="btn" data-shop-pick-center disabled>取孔心</button></div>`:''}
      ${canEdit&&paths.length?`<details><summary>按坐标选点</summary><div class="shop-view-tools shop-coordinates">
      <select data-shop-coordinate aria-label="真实几何坐标">${record.vertices.map(([x,y],i)=>`<option value="${i}">(${shopMetric(x)}, ${shopMetric(y)}) mm</option>`).join('')}</select>
      ${action('pick-coordinate','选取')}</div></details>`:''}`;
    if(board)controls.insertAdjacentHTML('beforeend','<p class="hint shop-zoom-note">按住 Ctrl 滚动可在光标处缩放。</p>');
    updatePicked();
  }

  function measured(op){
    if(op?.points?.length!==2)return null;
    const dx=Math.abs(op.points[1][0]-op.points[0][0]),dy=Math.abs(op.points[1][1]-op.points[0][1]);
    return op.axis==='x'?dx:op.axis==='y'?dy:Math.hypot(dx,dy);
  }

  function updatePicked(){
    const op=active(),picked=q('[data-shop-picked]');
    if(!picked||!op)return;
    if(shopHoleKinds.has(op.kind)){
      picked.textContent=`已选 ${op.holes.length} 个孔。可在展开图或列表中多选。`;
      const seed=q('[data-shop-hole-seed]');
      if(seed){
        const state=selection(op);
        q('[data-shop-same-bore]').disabled=!canEdit||view!=='flat'||!seed.value;
        q('[data-shop-clear-holes]').disabled=!canEdit||view!=='flat'||!(op.holes.length||state.holeSeed||state.region||state.selectingRegion);
        const region=q('[data-shop-hole-region]');
        region.disabled=!canEdit||view!=='flat'||!data.outline?.length;
        region.textContent=state.selectingRegion?'取消框选':'框选孔心';
        region.setAttribute('aria-pressed',Boolean(state.selectingRegion));
        q('[data-shop-hole-region-note]').textContent=state.selectingRegion?
          (state.corner?'在图上点选矩形的对角。':'在图上点选矩形的第一角。'):
          state.region?`矩形内有 ${state.regionCount} 个孔心，可逐孔调整。`:'';
      }
      return;
    }
    if(shopAssemblyWeld(op)){
      const assembly=selection(op),seed=weldChoices(op).known.get(assembly.weldSeed);
      const members=new Set(op.contacts.map(row=>row.member)).size;
      picked.textContent=`已选 ${op.contacts.length} 条接触边 · ${members} 个装配位置。`;
      const same=q('[data-shop-same-contact]');
      if(same)same.disabled=!canEdit||!seed?.family;
      const clear=q('[data-shop-clear-contacts]');
      if(clear)clear.disabled=!canEdit||!op.contacts.length;
      return;
    }
    const points=op.points||[];
    const measure=op.kind==='dimension'?measured(op):null;
    const region=op.kind==='finish'&&points.length===2?shopFinishRegion(points)?' · 矩形范围':' · 指定边':'';
    const describePoint=([x,y],i)=>{
      const hole=op.kind==='dimension'&&op.view==='flat'&&data.holes?.find(hole=>hole.x===x&&hole.y===y);
      return `点 ${i+1}${hole?` ${hole.id} 孔心`:''} (${shopMetric(x)}, ${shopMetric(y)})`;
    };
    picked.textContent=points.length?`${shopViewNames[op.view]} · ${points.map(describePoint).join('，')} mm${region}${measure==null?'':` · 测得 ${shopMetric(measure)} mm`}${points.length===1?'，请选第二点。':''}`
      :op.kind==='finish'?'可选择两个对角点标记矩形范围。同横坐标或纵坐标的两点标记一条指定边。':q('[data-shop-hole-center]')?'可按孔号取孔心，也可在图上选两点。':'请在轮廓或边线上依次点选两个定位点。';
    q('[data-shop-clear-points]').disabled=!canEdit||!points.length;
    const measuredButton=q('[data-shop-measured]');
    if(measuredButton)measuredButton.disabled=!canEdit||!measure;
  }

  function renderHistory(){
    const history=data.history||[];
    if(!history.length)return '';
    return `<details class="shop-history"><summary>历史首件记录（${history.length} 项）</summary><ul>${history.map(entry=>{
      const values=entry.values||{};
      const labels=new Map((entry.inspection||[]).map(row=>[row.id,row.label]));
      const readings=Object.entries(values).map(([id,value])=>{
        const result=entry.results?.[id];
        return `<li>${h(labels.get(id)||id)} · ${h(shopResults[value]||value)}${typeof value==='number'&&result?` · ${h(shopResults[result]||result)}`:''}</li>`;
      }).join('');
      const edition=entry.version?`工序版本 ${entry.version.slice(0,12)}`:'';
      const drawing=entry.revision?`${entry.number||'图纸'} ${entry.revision}`:'';
      return `<li><details><summary>${h(entry.sample||'未填样件号')} · ${h(entry.inspector||'未填检验人')} · ${entry.trial?'演示记录 · ':''}${h(shopResults[entry.status]||entry.status||'待检')}</summary>
        <small>${h([entry.created,drawing,edition,entry.note].filter(Boolean).join(' · '))}</small>${readings?`<ul>${readings}</ul>`:''}</details></li>`;
    }).join('')}</ul></details>`;
  }

  function renderInspection(){
    const article=data.article;
    const result=article?.status||'pending';
    const rows=data.inspection||[];
    const form=q('[data-shop-article]');
    form.innerHTML=`<div class="section-head"><h3 id="shopInspectionTitle">首件检验</h3>
      <span data-shop-article-result class="chip ${result==='pass'&&!article?.trial?'ready':result==='fail'?'failed':'review'}">${article?.trial?'演示记录 · ':''}${h(shopResults[result]||result)}</span></div>
      ${rows.length?`<div class="tablewrap"><table class="shop-inspection"><thead><tr><th scope="col">检验项</th><th scope="col">名义值</th><th scope="col">验收范围 / 要求</th><th scope="col">实测 / 结果</th><th scope="col">判定</th></tr></thead><tbody>
      ${rows.map(row=>{
        const value=article?.values?.[row.id];
        const numeric=row.kind==='numeric';
        const unit=row.unit?` ${row.unit}`:'';
        const range=row.lower!=null||row.upper!=null?`${row.lower??'不限'} 至 ${row.upper??'不限'}${unit}`:row.requirement||row.criteria||'—';
        const savedValue=value==null?'':'data-shop-prior-value';
        return `<tr><th scope="row">${h(row.label)}</th><td>${row.nominal!=null?h(row.nominal+unit):'—'}</td><td>${h(range)}</td>
          <td>${numeric?`<input aria-label="${h(row.label)} 实测值" type="number" min="0" step="any" data-inspection-id="${h(row.id)}" ${savedValue} value="${h(value)}">`
          :`<select aria-label="${h(row.label)} 检验结果" data-inspection-id="${h(row.id)}" ${savedValue}>${options({'':'待检',pass:'合格',fail:'不合格'},value||'')}</select>`}</td>
          <td data-shop-row-result>${h(shopResults[article?.results?.[row.id]]||'待检')}</td></tr>`;
      }).join('')}</tbody></table></div>
      <div class="shop-fields shop-article-fields">${input('inspector','检验人',article?.inspector,'required maxlength="80"')}
      ${input('sample','首件样件号',article?.sample,'required maxlength="120"')}
      <label class="field shop-wide">备注 / 处置<textarea name="note" rows="2" maxlength="400">${h(article?.note)}</textarea></label></div>
      <label class="check"><input type="checkbox" name="trial" ${article?.trial??job.demo?'checked':''}>演示记录（用于试录，正式放行需实物首件）</label>
      <div class="actions"><button class="btn primary" type="submit">保存首件记录</button></div>`:'<p class="hint">保存工序和尺寸后，本件检验项会在这里显示。</p>'}
      <p class="hint" data-shop-article-note></p><p class="hint" data-shop-article-change role="status"></p>${renderHistory()}`;
    articleSnapshot=articleFields();
  }

  function updateArticleSample(form){
    const article=data.article;
    if(!article||article.sample===form.elements.sample.value.trim()&&article.trial===form.elements.trial.checked)return;
    const previous=form.querySelectorAll('[data-shop-prior-value]');
    for(const el of previous){el.value='';el.removeAttribute('data-shop-prior-value');}
    const summary=form.querySelector('[data-shop-article-result]');
    summary.textContent=form.elements.trial.checked?'演示记录 · 待检':'待检';
    summary.className='chip review';
    for(const el of form.querySelectorAll('[data-shop-row-result]'))el.textContent='待检';
    if(previous.length)form.querySelector('[data-shop-article-change]').textContent='已清除上一条记录带入的读数和判定。请填写本次检验结果。';
  }

  function updateControls(){
    const dirty=areDirty();
    const savedPlan=data.version&&(data.edition||plan.operations.length)&&!dirty&&!needsReload;
    q('[data-shop-save]').disabled=!canEdit||busy||(!dirty&&!data.problem)||needsReload;
    q('[data-shop-download]').disabled=busy||!savedPlan;
    const article=q('[data-shop-article]');
    for(const el of article.querySelectorAll('input,select,textarea,[type="submit"]'))el.disabled=!canEdit||busy||!savedPlan||Boolean(data.problem);
    q('[data-shop-article-note]').textContent=dirty?'请先保存本件工序和尺寸。':'';
    status(needsReload?'工序已保存。请关闭并重新打开以读取最新记录。':dirty?'有未保存的工序变更。':data.edition?`工序版本 ${data.edition.slice(0,12)}${data.hold?' · '+data.hold:''}`:'按图填写图号、版次和依据，再添加本件所需的工序。');
  }

  const drawing={};
  function renderWork(focusAttribute){
    renderGroups(focusAttribute);
    renderEditor();
    if(shopAssemblyWeld(active()))readWeldCatalog();
    renderLocation(drawing);
    updateControls();
  }

  function render(){
    content.innerHTML=`<datalist id="shopPlanFaces"><option value="正面"><option value="反面"><option value="内侧"><option value="外侧"><option value="双面"><option value="全件"></datalist>
      <datalist id="shopPlanTreatments"><option value="去毛刺"><option value="打磨"><option value="喷粉"><option value="喷漆"><option value="电镀"><option value="阳极氧化"></datalist>
      ${(data.problem||!canEdit)?`<p class="shop-warning">${h(data.problem||'当前计算版本已过期，请重新计算后修改工序。')}</p>`:''}
      <div class="shop-source"><div class="shop-fields">${input('number','图号',plan.number,'maxlength="120"')}
      ${input('revision','图纸版次',plan.revision,'maxlength="80"')}
      ${input('source','工艺依据',plan.source,'maxlength="400" placeholder="正式图号、注记或审批记录" class="shop-source-value"')}</div>
      ${action('source','打开对照图纸')}</div>
      <div class="shop-grid"><section class="shop-config" aria-label="工序编制"><h3>工序顺序</h3><ol class="shop-groups" data-shop-groups></ol>
      <div class="shop-add" role="group" aria-label="添加工序">${Object.entries(shopKinds).map(([kind,label])=>`<button type="button" class="btn" data-shop-add="${kind}">${icon('plus')}${label}</button>`).join('')}</div>
      <div class="shop-editor" data-shop-editor></div></section>
      <section class="shop-location" data-shop-location aria-label="几何选取"></section></div>
      <div class="shop-save-bar"><label class="check"><input type="checkbox" name="require_first_article" ${plan.require_first_article?'checked':''}>要求本版首件合格后签发</label>
        <div class="actions">${action('download',icon('download')+(data.problem?'下载工程核对包':'下载工程包'))}${action('save',icon('check')+'保存工序','primary')}</div></div>
      <p class="hint shop-save-status" data-shop-status role="status"></p>
      <form class="shop-article" data-shop-article aria-labelledby="shopInspectionTitle" tabindex="-1"></form>`;
    q('[data-shop-inspect]').disabled=false;
    readOnly(content.querySelectorAll('.shop-source input,[data-shop-add],[name="require_first_article"]'));
    renderInspection();
    renderWork();
  }

  function draftOperation(kind){
    if(plan.operations.length>=160){error('本件最多可保存 160 道工序。');return;}
    const token=Array.from(crypto.getRandomValues(new Uint8Array(12)),byte=>byte.toString(16).padStart(2,'0')).join('');
    const operation={id:`op-${token}`,kind};
    if(shopHoleKinds.has(kind))Object.assign(operation,{holes:[],face:'',base_diameter_mm:null});
    else if(kind==='weld')Object.assign(operation,{view:'flat',contacts:[]});
    else Object.assign(operation,{view:preferredView(),points:[]});
    if(kind==='tap')Object.assign(operation,{thread:'',pitch_mm:null,through:true});
    if(kind==='dimension')Object.assign(operation,{label:'',nominal:null,minus:0,plus:0,unit:'mm',axis:'aligned'});
    plan.operations.push(operation);
    activeId=operation.id;
    setView(preferredView(operation));
  }

  function add(kind){
    draftOperation(kind);
    renderWork();
    q('[data-shop-editor] input')?.focus();
  }

  function planProblem(){
    for(const [key,label] of [['number','图号'],['revision','图纸版次'],['source','工艺依据']]){
      if(!plan[key]?.trim())return {message:`请填写${label}。`,field:key};
    }
    if(plan.require_first_article&&!plan.operations.length)return {message:'要求首件时请至少登记一道工序。'};
    for(const [index,op] of plan.operations.entries()){
      const failure=message=>({id:op.id,message:`第 ${index+1} 道工序（${shopKinds[op.kind]}）${message}`});
      const positive=key=>Number.isFinite(op[key])&&op[key]>0;
      if(op.kind!=='dimension'&&!op.face?.trim())return failure('需要填写加工面或范围。');
      if(shopHoleKinds.has(op.kind)){
        if(!op.holes.length||!positive('base_diameter_mm'))return failure('需要选择孔位并填写下料底孔直径。');
        if(op.kind==='tap'&&(!op.thread?.trim()||!positive('pitch_mm')||!op.through&&!positive('depth_mm')))return failure('请填写螺纹规格、螺距及所需深度。');
        if(op.kind!=='tap'&&(!positive('diameter_mm')||op.diameter_mm<=op.base_diameter_mm))return failure('沉孔口径应大于下料底孔直径。');
        if(op.kind==='countersink'&&(!positive('angle_deg')||op.angle_deg>=180))return failure('夹角须介于 0° 和 180° 之间。');
        if(op.kind==='counterbore'&&!positive('depth_mm'))return failure('请填写平底沉孔深度。');
      }
      if(shopAssemblyWeld(op)){
        if(!op.contacts.length)return failure('需要选取装配接触边，或改用手动两点。');
      }else if((['weld','dimension'].includes(op.kind)||op.points?.length)&&op.points.length!==2)return failure('需要在同一视图选两点。');
      if(op.kind==='weld'&&(!op.method?.trim()||!op.requirement?.trim()))return failure('需要填写焊接方法与要求。');
      if(op.kind==='finish'&&(!op.treatment?.trim()||!op.requirement?.trim()))return failure('需要填写处理方式与验收要求。');
      if(op.kind==='dimension'&&(!op.label?.trim()||!positive('nominal')||![op.minus,op.plus].every(v=>Number.isFinite(v)&&v>=0)))return failure('需要填写尺寸名称、正的名义尺寸和公差。');
    }
    return null;
  }

  async function request(work){
    if(busy)return;
    busy=true;
    content.classList.add('shop-busy');
    error();
    updateControls();
    try{await work();}
    catch(err){error(err.message||'操作失败，请重试。');}
    finally{busy=false;content.classList.remove('shop-busy');updateControls();}
  }

  function editableOperation(op){
    const payload={...op};
    if(op.kind==='tap'&&op.through)delete payload.depth_mm;
    if(op.kind==='finish'&&!op.points?.length){delete payload.points;delete payload.view;}
    return payload;
  }

  async function refreshRecord(result,message){
    saved=true;
    needsReload=true;
    const run=result.run||data.run;
    if(result.run&&result.run!==data.run){
      status('正在重算并回读本件切割图。');
      let currentRun;
      do{
        await new Promise(resolve=>setTimeout(resolve,800));
        currentRun=await api(jobEndpoint+'?brief=1');
        if(currentRun.run!==run)throw new Error('工单启动了更新的计算版本，请刷新工单。');
      }while(currentRun.state==='processing');
      if(currentRun.state!=='done')throw new Error(currentRun.error||'本版重算未完成，请返回工单查看。');
    }
    setData(await api(url+`?run=${encodeURIComponent(run)}`));
    render();
    showToast(message);
  }

  function allowClose(){
    if(busy)return false;
    const untouched=!areDirty()||initialDraft===JSON.stringify(plan);
    return needsReload||untouched&&!articleDirty()||window.confirm('本件有未保存的工序或首件数据。要关闭并放弃这些变更吗？');
  }

  dialog.oncancel=event=>{if(!allowClose())event.preventDefault();};
  dialog.onclose=()=>{if(saved&&current?.id===job.id)attempt(refresh);};
  dialog.oninput=event=>{
    const el=event.target;
    if(el.matches('[data-inspection-id]'))el.removeAttribute('data-shop-prior-value');
    if(!plan||busy||!canEdit||el.closest('[data-shop-article]'))return;
    const field=el.name;
    if(!field||el.tagName==='SELECT')return;
    if(el.closest('[data-shop-editor]')){
      active()[field]=el.type==='number'?(el.value===''?null:el.valueAsNumber):el.value.trim();
      renderGroups();
      renderBoreNote();
    }else if(el.closest('.shop-source'))plan[field]=el.value.trim();
    else if(field==='require_first_article')plan[field]=el.checked;
    updateControls();
  };
  dialog.onchange=event=>{
    const el=event.target;
    if(!plan||busy)return;
    if(el.id==='shopPlanView'){
      setView(el.value);
      renderLocation(drawing);
      q('#shopPlanView')?.focus();
    }
    if(!canEdit)return;
    if(el.matches('[data-shop-article] [name="sample"],[data-shop-article] [name="trial"]'))updateArticleSample(el.form);
    if(el.matches('[data-inspection-id]'))el.removeAttribute('data-shop-prior-value');
    if(el.hasAttribute('data-shop-hole-check'))drawing.toggleHole?.(el.dataset.shopHoleCheck);
    if(el.hasAttribute('data-shop-contact-check'))drawing.toggleContact?.(el.dataset.shopContactCheck);
    if(el.hasAttribute('data-shop-hole-seed')||el.hasAttribute('data-shop-contact-seed')){
      selection(active())[el.hasAttribute('data-shop-hole-seed')?'holeSeed':'weldSeed']=el.value;
      updatePicked();
      drawing.paint?.();
    }
    if(el.hasAttribute('data-shop-weld-group')){
      Object.assign(selection(active()),{weldGroup:el.value,weldSeed:null});
      renderLocation(drawing);
      q('[data-shop-weld-group]')?.focus();
    }
    if(el.hasAttribute('data-shop-hole-center'))q('[data-shop-pick-center]').disabled=!el.value;
    if(el.matches('[data-shop-editor] select')){
      active()[el.name]=el.name==='through'?el.value==='true':el.value;
      if(el.name==='through'){renderEditor();q('[data-shop-editor] select[name="through"]')?.focus();}
      updatePicked();
      updateControls();
    }
  };
  dialog.onclick=async event=>{
    const el=event.target.closest('button');
    if(!el)return;
    if(el.hasAttribute('data-shop-close')){if(allowClose())dialog.close();return;}
    if(!plan||busy)return;
    if(el.hasAttribute('data-shop-inspect')){
      const form=q('[data-shop-article]');
      form.scrollIntoView({block:'start'});
      form.focus({preventScroll:true});
      return;
    }
    if(el.hasAttribute('data-shop-source')){
      if(!allowClose())return;
      if(saved){await attempt(refresh);saved=false;}
      dialog.close();
      await attempt(()=>openDrawingWorkflow(current?.parts.find(item=>item.n===part.n)));
      return;
    }
    if(el.hasAttribute('data-shop-fit')){viewBox=null;drawing.paint?.();return;}
    if(el.hasAttribute('data-shop-retry-weld')){readWeldCatalog(true);renderLocation(drawing);return;}
    if(el.hasAttribute('data-shop-select')){
      activeId=el.dataset.shopSelect;
      setView(preferredView(active()));
      renderWork('[data-shop-select]');
      return;
    }
    if(el.hasAttribute('data-shop-download')){
      await request(async()=>{
        const params=new URLSearchParams({run:data.run,version:data.version});
        const response=await workbenchFetch(`${url}/download?${params}`);
        if(!response.ok){const body=await response.json();throw new Error(body.error||'工程包暂不可下载。');}
        const disposition=response.headers.get('content-disposition')||'';
        const utf=disposition.match(/filename\*=UTF-8''([^;]+)/i);
        const file=utf?decodeURIComponent(utf[1]):disposition.match(/filename="?([^";]+)/i)?.[1]||`${plan.number}-${plan.revision}-工程包.zip`;
        const href=URL.createObjectURL(await response.blob()),link=document.createElement('a');
        link.href=href;link.download=file;link.click();
        setTimeout(()=>URL.revokeObjectURL(href),30000);
      });
      return;
    }
    if(!canEdit)return;
    if(el.hasAttribute('data-shop-same-bore')){
      const op=active(),seed=data.holes.find(row=>row.id===selection(op).holeSeed);
      if(seed){
        const same=data.holes.filter(row=>Math.abs(shopOriginalBore(row)-shopOriginalBore(seed))<=.001);
        drawing.setHoles([...op.holes,...same.map(row=>row.id)],seed.id);
      }
      return;
    }
    if(el.hasAttribute('data-shop-hole-region')){
      const state=selection(active());
      state.selectingRegion=!state.selectingRegion;
      state.corner=null;
      if(state.selectingRegion)state.region=null;
      updatePicked();drawing.paint?.();return;
    }
    if(el.hasAttribute('data-shop-clear-holes')){
      Object.assign(selection(active()),{holeSeed:null,selectingRegion:false,corner:null,region:null});
      q('[data-shop-hole-seed]').value='';
      drawing.setHoles([]);
      return;
    }
    if(el.hasAttribute('data-shop-same-contact')){
      const op=active(),{known,owned,liveIds}=weldChoices(op);
      const seed=known.get(selection(op).weldSeed);
      if(seed?.family){
        const already=new Set(op.contacts.map(row=>row.id));
        const matches=[...known.values()].filter(row=>row.group===seed.group&&row.family===seed.family&&
          liveIds.has(row.id)&&!owned.has(row.id)&&!already.has(row.id));
        drawing.setContacts([...op.contacts,...matches.map(({id,group,member,family,points})=>({id,group,member,family,points}))]);
      }
      return;
    }
    if(el.hasAttribute('data-shop-clear-contacts')){
      selection(active()).weldSeed=null;
      q('[data-shop-contact-seed]').value='';
      drawing.setContacts([]);
      return;
    }
    if(el.hasAttribute('data-shop-weld-assembly')||el.hasAttribute('data-shop-weld-manual')){
      const op=active();
      if((op.points||op.contacts).length)return;
      if(shopAssemblyWeld(op)){
        delete op.contacts;
        op.points=[];
        op.view=availableViews().front?'front':'flat';
      }else{
        delete op.points;
        op.contacts=[];
        op.view='flat';
      }
      setView(preferredView(op));
      renderWork();
      return;
    }
    if(el.hasAttribute('data-shop-add')){error();add(el.dataset.shopAdd);return;}
    if(el.closest('[data-shop-operation]')){
      const id=el.closest('[data-shop-operation]').dataset.shopOperation;
      const index=plan.operations.findIndex(op=>op.id===id);
      if(el.hasAttribute('data-shop-move')){
        const next=index+Number(el.dataset.shopMove);
        const [op]=plan.operations.splice(index,1);
        plan.operations.splice(next,0,op);
        renderGroups();
        const row=q(`[data-shop-operation="${CSS.escape(id)}"]`);
        const moved=row.querySelector(`[data-shop-move="${el.dataset.shopMove}"]`);
        (moved.disabled?row.querySelector('[data-shop-select]'):moved).focus();
      }else if(el.hasAttribute('data-shop-remove')){
        plan.operations.splice(index,1);
        if(activeId===id)activeId=plan.operations[Math.min(index,plan.operations.length-1)]?.id??null;
        setView(preferredView(active()));
        renderWork('[data-shop-select]');
        if(!activeId)q('[data-shop-add]')?.focus();
      }
      updateControls();
      return;
    }
    if(el.hasAttribute('data-shop-clear-points')){
      active().points=[];drawing.paint?.();renderGroups();updatePicked();updateControls();return;
    }
    if(el.hasAttribute('data-shop-pick-coordinate')){
      drawing.pick?.(Number(q('[data-shop-coordinate]').value));return;
    }
    if(el.hasAttribute('data-shop-pick-center')){
      drawing.pickCenter?.(q('[data-shop-hole-center]').value);return;
    }
    if(el.hasAttribute('data-shop-measured')){
      active().nominal=Number(shopMetric(measured(active())));
      q('[data-shop-editor] input[name="nominal"]').value=active().nominal;
      updateControls();
      return;
    }
    if(el.hasAttribute('data-shop-save')){
      const problem=planProblem();
      if(problem){
        if(problem.id){activeId=problem.id;setView(preferredView(active()));renderWork();}
        error(problem.message);
        q(problem.field?`[name="${problem.field}"]`:'[data-shop-editor] input')?.focus();
        return;
      }
      if(articleDirty()&&!window.confirm('保存工序将清除未提交的首件数据。是否继续？'))return;
      await request(async()=>{
        const result=await api(url,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
          run:data.run,version:data.version,plan:{...plan,operations:plan.operations.map(editableOperation)}
        })});
        await refreshRecord(result,'本件工序已保存。');
      });
    }
  };
  dialog.onsubmit=async event=>{
    const form=event.target.closest('[data-shop-article]');
    if(!form)return;
    event.preventDefault();
    if(!canEdit||busy||areDirty()||data.problem)return;
    updateArticleSample(form);
    const fields=new FormData(form);
    const values=Object.fromEntries([...form.querySelectorAll('[data-inspection-id]')].filter(el=>el.value!=='')
      .map(el=>[el.dataset.inspectionId,el.type==='number'?el.valueAsNumber:el.value]));
    await request(async()=>{
      const result=await post(url+'/article',{run:data.run,version:data.version,inspector:String(fields.get('inspector')).trim(),
        sample:String(fields.get('sample')).trim(),trial:fields.has('trial'),values,note:String(fields.get('note')).trim()});
      await refreshRecord(result,'首件记录已保存。');
    });
  };
  try{
    const result=await api(url+runQuery);
    if(dialog.open&&content.isConnected){
      setData(result);
      const document=part.drawing_process;
      const evidence=part.acceptance;
      if(!plan.number){
        plan.number=document?.number||evidence?.drawing||'';
        plan.revision=document?.revision||evidence?.drawing_revision||'';
        snapshot=JSON.stringify(plan);
      }
      if(shopHoleKinds.has(initialKind)||initialKind==='weld'){
        const existing=plan.operations.find(op=>op.kind===initialKind&&(initialKind!=='weld'||shopAssemblyWeld(op)));
        if(existing){
          activeId=existing.id;
          setView(preferredView(existing));
        }else if(canEdit){
          draftOperation(initialKind);
          initialDraft=JSON.stringify(plan);
        }
      }
      render();
    }
  }catch(err){
    if(dialog.open&&content.isConnected){error(err.message);content.innerHTML='';}
  }
}
