'use strict';

function formingPlanButton(part,supply){
  return current.state==='done'&&(supply||part.classification)==='make'
    ?`<button type="button" class="btn" data-action="forming-plan" data-part="${h(part.n)}">${icon('tool')}拆缝与折弯</button>`:'';
}

function formingRings(outline){
  if(!outline?.length)return [];
  return typeof outline[0][0]==='number'?[outline]:outline;
}

function formingBoundary(outline){
  return shopSegments(formingRings(outline).slice(0,1),true)
    .filter(([a,b])=>a[0]!==b[0]||a[1]!==b[1]);
}

function formingSeamThrough(points,boundary){
  if(points?.length<2)return null;
  const [x,y]=points[0],[endX,endY]=points.at(-1);
  const dx=endX-x,dy=endY-y;
  const crossings=[];
  for(const [[ax,ay],[bx,by]] of boundary){
    const ux=bx-ax,uy=by-ay,det=dx*uy-dy*ux;
    if(Math.abs(det)<1e-9)continue;
    const t=((ax-x)*uy-(ay-y)*ux)/det;
    const edge=((ax-x)*dy-(ay-y)*dx)/det;
    if(edge>=-1e-9&&edge<=1+1e-9&&!crossings.some(value=>Math.abs(value-t)<1e-9))crossings.push(t);
  }
  const left=Math.max(...crossings.filter(t=>t<=.5));
  const right=Math.min(...crossings.filter(t=>t>.5));
  return Number.isFinite(left)&&Number.isFinite(right)?[left,right].map(t=>[x+t*dx,y+t*dy]):null;
}

async function openFormingPlan(part){
  const dialog=$('#formingPlan'),job=current;
  if(!part||!job||dialog.open)return;
  const sourcePart=part.forming_parent||part.n;
  const endpoint=`/api/jobs/${encodeURIComponent(job.id)}/parts/${encodeURIComponent(sourcePart)}/forming-plan`;
  const jobEndpoint=`/api/jobs/${encodeURIComponent(job.id)}`;
  const canEdit=!job.stale&&!job.needs_upgrade;
  const q=selector=>dialog.querySelector(selector);
  const fmt=value=>Number.isFinite(value)?String(Number(value.toFixed(4))):'—';
  const coord=point=>point.map(fmt).join(', ');
  const button=(key,label,attrs='',style='')=>`<button type="button" class="btn ${style}" data-forming-action="${key}" ${attrs}>${label}</button>`;
  const input=(key,label,value='',attrs='')=>`<label class="field">${label}<input name="${key}" value="${h(value)}" ${attrs}></label>`;
  const numeric=(key,label,value,min=0,attrs='')=>input(key,label,value,`type="number" step="any" min="${min}" ${attrs}`);
  const choose=(key,label,choices,value)=>`<label class="field">${label}<select name="${key}">${Object.entries(choices)
    .map(([id,text])=>`<option value="${h(id)}" ${id===value?'selected':''}>${h(text)}</option>`).join('')}</select></label>`;
  const sides={left:'轴向左侧',right:'轴向右侧'};
  const directions={UP:'向上',DOWN:'向下'};
  const assemblyStates={unverified:'待核对',checked:'检查配合件',independent:'独立交付',collision:'已知干涉'};
  const hemModes={measured_flat:'实测折位到割边',outside_minus_deduction:'按工艺表用外尺寸减扣除'};
  const confirmLoss='放弃本次尚未保存的修改？';

  let data,plan,result,brake,baseline,previewSnapshot,geometryPreview,mode,pending,memberIndex=0;
  let busy=false,applied=false,reloadNeeded=false,closed=false,previewed=false;

  dialog.innerHTML=`<header class="dialog-head forming-head">
    <div><h2 id="formingPlanTitle">拆缝与折弯</h2><p class="meta">${h(part.part_name||`零件 ${part.n}`)} · 实体 #${h(sourcePart)}</p></div>
    <button type="button" class="iconbtn" data-forming-action="close" aria-label="关闭" autofocus>${icon('close')}</button>
  </header>
  <p class="callout forming-error" role="alert" data-forming-error hidden></p>
  <div class="forming-body" data-forming-body><p class="sub" role="status">正在读取展开和工艺方案…</p></div>`;

  const showError=(message='')=>{
    const box=q('[data-forming-error]');
    box.textContent=message;
    box.hidden=!message;
    if(message)dialog.scrollTop=0;
  };
  const say=message=>{
    const el=q('[data-forming-status]');
    if(el)el.textContent=message;
  };
  const readPlan=(spec=brake?.getSpec?.())=>({...plan,brake:{...plan.brake,...spec}});
  const snapshot=spec=>JSON.stringify(readPlan(spec));
  const dirty=(value=plan&&snapshot())=>!!plan&&!applied&&baseline!==value;
  const foldId=id=>id.replace(/^P[1-9]\d*-/,'');
  const scoped=id=>foldId(id)!==id;
  const geometryKey=draft=>JSON.stringify([draft.seams,draft.hems,draft.added_bends]);
  const geometryCurrent=()=>geometryPreview===geometryKey(plan);
  const needsBlankPreview=()=>plan.sequence.some(step=>scoped(step.id))&&!geometryCurrent();
  const canSave=(value=snapshot())=>!needsBlankPreview()&&
    (dirty(value)||data.context_stale&&previewed&&previewSnapshot===value);
  const currentRunMatches=()=>current?.id===job.id&&current.run===data.run;
  const bendList=()=>[
    ...data.bends,
    ...plan.added_bends.map((bend,index)=>({id:`A${index+1}`,...bend})),
  ];
  const hemEligible=bend=>Math.abs(Math.abs(bend.angle)-180)<.01;
  const bendOptions=(bends=bendList())=>Object.fromEntries(bends.map(b=>[b.id,`${b.id} · ${fmt(b.angle)}°`]));
  const selectedMember=()=>memberIndex?result?.members?.[memberIndex-1]:null;

  function blankBends(payload=result){
    return (payload?.members||[]).flatMap(member=>(member.bends||[]).map(bend=>({
      ...bend,id:`P${member.index}-${foldId(bend.id)}`,
    })));
  }

  function blankGeometry(payload){
    const geometry=new Map();
    for(const member of payload?.members||[]){
      const outline=JSON.stringify(member.outline);
      for(const bend of member.bends||[]){
        const id=`P${member.index}-${foldId(bend.id)}`;
        geometry.set(id,outline+JSON.stringify([bend.points,bend.angle,bend.radius,bend.direction]));
      }
    }
    return geometry;
  }

  function availableSteps(candidates,index=-1){
    const used=plan.sequence.filter((_,i)=>i!==index).map(step=>step.id);
    return candidates.filter(b=>!used.some(id=>id===b.id||
      foldId(id)===foldId(b.id)&&(!scoped(id)||!scoped(b.id))));
  }

  function stepCandidates(){
    const byId=new Map(bendList().map(b=>[b.id,b]));
    if(result?.members?.length>1&&geometryCurrent()){
      for(const bend of blankBends())byId.set(bend.id,bend);
    }
    return [...byId.values()];
  }

  function stepLabel(id,bend){
    const suffix=bend?` · ${fmt(bend.angle)}°`:'';
    const source=foldId(id);
    if(scoped(id))return `板坯 ${id.slice(1,id.indexOf('-'))} · ${source}${suffix}`;
    return `${id}${suffix}`;
  }

  function renderRows(group,restore){
    const host=q(`[data-forming-rows="${group}"]`);
    const entries=plan[group];
    const candidates=group==='sequence'?stepCandidates():[];
    const remove=label=>button('remove',`移除`,`aria-label="移除${h(label)}"`);
    const fields=(row,index)=>{
      if(group==='seams')return [
        `拆缝 ${index+1}`,`(${coord(row.points[0])}) → (${coord(row.points[1])}) mm`,
        numeric('gap_mm','缝宽（mm）',row.gap_mm),
      ];
      if(group==='added_bends')return [
        `补充折位 A${index+1}`,`(${coord(row.points[0])}) → (${coord(row.points[1])}) mm`,
        numeric('angle','折弯角（°）',row.angle,0,'max="180"')+
        numeric('radius','内 R（mm）',row.radius)+choose('direction','方向',{'':'请选择方向',...directions},row.direction)+
        numeric('allowance_mm','展开弧长（mm，可选）',row.allowance_mm)+
        input('parameter_source','展开弧长依据',row.parameter_source,'maxlength="400"'),
      ];
      if(group==='hems')return [
        `压死边 ${index+1}`,'',
        choose('bend','折位',bendOptions(bendList().filter(b=>hemEligible(b)||b.id===row.bend)),row.bend)+choose('side','回边侧',sides,row.side)+
        choose('value_mode','计算依据',hemModes,row.value_mode||'measured_flat')+
        numeric('return_mm','回边长（mm）',row.return_mm)+numeric('deduction_mm','扣除（mm）',row.deduction_mm)+
        numeric('flat_mm','实测折位到割边（mm）',row.flat_mm)+
        numeric('pre_angle_deg','预折角（°）',row.pre_angle_deg,0,'max="180"')+
        numeric('closed_gap_mm','终压间隙（mm）',row.closed_gap_mm)+input('datum','尺寸基准',row.datum,'maxlength="400"')+
        input('source','压死边依据',row.source,'maxlength="400"')+
        `<label class="check"><input name="verified" type="checkbox" ${row.verified?'checked':''}>已核实尺寸与依据</label>`,
      ];
      const choices=Object.fromEntries(availableSteps(candidates,index).map(bend=>[bend.id,stepLabel(bend.id,bend)]));
      if(row.id&&!Object.hasOwn(choices,row.id))choices[row.id]=stepLabel(row.id)+' · 待复核';
      return [`第 ${index+1} 道`,'',
        choose('id','折位',{'':'请选择折位',...choices},row.id)+
        choose('moving_side','移动侧',sides,row.moving_side)+
        `<label class="check"><input name="flip" type="checkbox" ${row.flip?'checked':''}>本步翻面</label>`,
      ];
    };
    host.innerHTML=entries.map((row,index)=>{
      const [label,detail,controls]=fields(row,index);
      return `<div class="forming-row" data-row="${group}" data-forming-index="${index}">
        <div class="forming-row-head"><div><strong>${h(label)}</strong>${detail?`<p class="meta">${h(detail)}</p>`:''}</div>
          <div class="forming-row-actions">
          ${group==='sequence'?button('up','↑',`aria-label="第 ${index+1} 道上移" ${index===0?'disabled':''}`)+
            button('down','↓',`aria-label="第 ${index+1} 道下移" ${index===entries.length-1?'disabled':''}`):''}
          ${remove(label)}</div></div><div class="forming-fields">${controls}</div></div>`;
    }).join('');
    for(const el of host.querySelectorAll('input,select'))el.dataset.field=el.name;
    if(restore!=null)host.querySelector(`[data-forming-index="${restore}"] select, [data-forming-index="${restore}"] input`)?.focus();
  }

  function renderPlot(){
    const svg=q('#formingPlanDrawing');
    const chosen=selectedMember();
    const rings=formingRings(chosen?.outline||data.outline);
    const bends=chosen?chosen.bends||[]:bendList();
    const outlinePoints=rings.flat();
    const boxPoints=outlinePoints.length?outlinePoints:bends.flatMap(b=>b.points||[]);
    const coords=boxPoints.length?boxPoints:[[0,0],[100,50]];
    let x=Infinity,y=Infinity,maxX=-Infinity,maxY=-Infinity;
    for(const [px,py] of coords){
      x=Math.min(x,px);y=Math.min(y,-py);
      maxX=Math.max(maxX,px);maxY=Math.max(maxY,-py);
    }
    const w=Math.max(1,maxX-x),height=Math.max(1,maxY-y);
    const pad=Math.max(w,height)*.07;
    const path=points=>points.map(([px,py],i)=>`${i?'L':'M'}${px},${-py}`).join(' ');
    svg.setAttribute('viewBox',`${x-pad} ${y-pad} ${w+2*pad} ${height+2*pad}`);
    svg.dataset.mode=mode||'';
    const holeCircles=(!chosen?data.holes||[]:[]).filter(hole=>[hole.x,hole.y,hole.diameter].every(Number.isFinite))
      .map(hole=>`<circle class="forming-hole" cx="${hole.x}" cy="${-hole.y}" r="${hole.diameter/2}"/>`).join('');
    const labels=bends.map((bend,index)=>{
      const points=bend.points;
      if(!points?.length)return '';
      const a=points[0],b=points.at(-1);
      const dx=b[0]-a[0],dy=b[1]-a[1],length=Math.hypot(dx,dy);
      const at=[(a[0]+b[0])/2,(a[1]+b[1])/2];
      const arrowSize=Math.min(length/9,Math.max(w,height)/75);
      const tip=[a[0]+dx*.75,a[1]+dy*.75];
      const wings=length?[-1,1].map(side=>[
        tip[0]+(-dx-dy*side*.6)*arrowSize/length,
        tip[1]+(-dy+dx*side*.6)*arrowSize/length,
      ]):null;
      return `<g><path class="forming-axis ${String(bend.id).startsWith('A')?'is-added':''}" d="${path(points)}"/>
        ${wings?`<path class="forming-axis-arrow" d="${path([wings[0],tip,wings[1]])}"/>`:''}
        <path class="forming-axis-hit" data-forming-axis="${index}" d="${path(points)}"/>
        <text x="${at[0]}" y="${-at[1]}" dy="-.35em" font-size="${Math.max(w,height)/36}">${h(bend.id)}</text></g>`;
    }).join('');
    svg.innerHTML=`<path class="forming-outline" d="${rings.map(ring=>path(ring)+'Z').join(' ')}"/>${holeCircles}${labels}
      ${chosen?'':plan.seams.map(seam=>`<path class="forming-seam" d="${path(seam.points)}"/>`).join('')}
      ${pending?`<circle class="forming-pick" cx="${pending[0]}" cy="${-pending[1]}" r="${Math.max(w,height)/100}"/>`:''}`;
    const bendSummary=q('[data-forming-bend-summary]');
    bendSummary.innerHTML=bends.length?`<p class="hint">沿折位箭头方向区分左侧和右侧。</p><ul>${bends.map(bend=>`<li>${h(bend.id)} · ${fmt(bend.angle)}° · 内 R${fmt(bend.radius)} mm · ${h(directions[bend.direction]||bend.direction)}</li>`).join('')}</ul>`:
      '<p class="hint">此视图无折位。</p>';
  }

  function renderMembers(){
    const memberButtons=q('[data-forming-members]');
    const members=result?.members||[];
    if(memberIndex>members.length)memberIndex=0;
    const showMember=(label,index)=>`<button type="button" class="btn" data-forming-member="${index}" aria-pressed="${index===memberIndex}">${h(label)}</button>`;
    memberButtons.innerHTML=showMember('原展开',0)+members.map((item,index)=>{
      const label=item.name||`板坯 ${item.index??index+1}`;
      const size=item.size?.length===2?` · ${item.size.map(fmt).join(' × ')} mm`:'';
      return showMember(label+size,index+1);
    }).join('');
    renderPlot();
  }

  function renderReport(value){
    const box=q('[data-forming-report]');
    const report=result?.report;
    if(!report?.status){
      box.innerHTML=data.problem?`<p class="hint">${h(data.problem)}</p>`:'<p class="hint">预览后显示需复核项目。</p>';
      return;
    }
    const stale=data.context_stale&&!previewed;
    const issues=(report.issues||[]).map(issue=>`<li>${h(typeof issue==='string'?issue:issue.message||issue.label||issue.code)}</li>`).join('');
    const currentPreview=previewSnapshot===value;
    const pairs=(report.assembly_pairs||[]).map(pair=>{
      const center=pair.center_mm?.length===3?` · 相交区重心（原 STEP，mm）(${h(coord(pair.center_mm))})`:'';
      return `<li>实体 #${h(pair.part)} · 原 STEP 重叠 ${h(pair.overlap_mm3)} mm³${center}</li>`;
    }).join('');
    const label=stale?'依据已变化':!currentPreview?'预览需更新':report.status==='clear'?'工艺方案检查通过':'待复核';
    box.innerHTML=`<p class="forming-report-title">
      <span class="chip ${report.status==='clear'&&!stale&&currentPreview?'ready':'review'}">${label}</span>
      <span>${(result.members||[]).length} 块板坯</span></p>
      ${stale?`<p class="hint">${h(data.problem||'工单或图纸已变化，请重新预览并保存。')}</p>`:''}
      ${issues||pairs?`<ul class="forming-issues">${issues}${pairs}</ul>`:''}`;
  }

  function syncControls(spec){
    const value=snapshot(spec);
    const changed=dirty(value);
    const disabled=busy||reloadNeeded||!canEdit;
    for(const controls of dialog.querySelectorAll('[data-forming-inputs]'))controls.disabled=disabled;
    const preview=q('[data-forming-action=preview]');
    const save=q('[data-forming-action=save]');
    const link=q('[data-forming-action=download]');
    preview.disabled=disabled;
    save.disabled=disabled||!canSave(value);
    if(changed||busy||reloadNeeded||!data.saved||data.context_stale||data.exportable===false)link.removeAttribute('href');
    else link.href=`${endpoint}/download?run=${encodeURIComponent(data.run)}`;
    link.setAttribute('aria-disabled',String(!link.hasAttribute('href')));
    q('[data-forming-partners]').hidden=plan.assembly.status!=='checked';
    const hasHem=bendList().some(b=>hemEligible(b)&&!plan.hems.some(hem=>hem.bend===b.id));
    q('[data-forming-action=add-hem]').disabled=!hasHem;
    q('[data-forming-hem-hint]').hidden=hasHem||!!plan.hems.length;
    q('[data-forming-action=add-sequence]').disabled=!availableSteps(stepCandidates()).length;
    const hint=q('[data-forming-sequence-hint]');
    hint.textContent=needsBlankPreview()?'拆缝或折位已变动，请重新预览后核对分板工步。':
      '同一折位保留在多块板坯时，可共用工步，也可按板坯分别设置。';
    if(previewSnapshot!==value)brake?.renderResult(null);
    renderReport(value);
  }

  function syncMode(next,keepMember=false){
    mode=next;pending=null;
    if(!keepMember)memberIndex=0;
    for(const key of ['seam','bend'])q(`[data-forming-action="${key}"]`).setAttribute('aria-pressed',String(mode===key));
    q('[data-forming-coordinates]').hidden=!mode;
    if(mode)q('[data-forming-coordinate-form]').reset();
    q('[data-forming-draw-hint]').textContent=mode==='seam'?
      '点击当前图外轮廓两处添加拆缝。点击已有折位可沿轴拆分。':
      mode==='bend'?'点击展开图两处添加折位，靠近外边时吸附。':'选择拆缝或补充折位，再在原展开图上选点。';
    renderMembers();
  }

  function brakeResult(){
    const report=result?.report;
    if(memberIndex) return report?.brake_members?.find(r=>r.member===selectedMember()?.index)||null;
    return report?.brake?.status?report.brake:null;
  }

  function mountBrake(initialSpec=brake?.getSpec?.()??plan.brake){
    const host=q('[data-forming-brake]');
    if(!window.BrakeClearance){
      host.textContent='折弯机间隙检查未加载。';
      return;
    }
    const byId=new Map([...bendList(),...blankBends()].map(b=>[b.id,b]));
    const bends=plan.sequence.filter(step=>byId.has(step.id)).map(step=>({...byId.get(step.id),...step}));
    const equipmentIds={machine:job.process_template?.machine_id};
    brake=window.BrakeClearance.mount(host,{
      bends,thicknessMm:data.thickness_mm??data.thickness??part.thickness,initialSpec,equipmentIds,
      onCheck:()=>preview(true),onChange:spec=>{if(!busy)syncControls(spec);},
    });
    if(previewSnapshot===snapshot())brake?.renderResult(brakeResult());
  }

  function addLine(points){
    if(points.length!==2||!points.flat().every(Number.isFinite))return;
    const [a,b]=points;
    if(Math.hypot(a[0]-b[0],a[1]-b[1])<.00001){
      say('请选两个不同的点。');
      return;
    }
    const group=mode==='seam'?'seams':'added_bends';
    plan[group].push(mode==='seam'?{points,gap_mm:0}:{points,angle:180,radius:null,direction:''});
    renderRows(group,plan[group].length-1);
    renderRows('sequence');
    if(group==='added_bends'){renderRows('hems');mountBrake();}
    syncMode(null);syncControls();
    say(group==='seams'?'已添加拆缝。预览查看分出的板坯。':'已添加折位。请核对角度、内半径和方向。');
  }

  function onDrawingClick(event){
    if(!mode||busy||!canEdit||reloadNeeded)return;
    const svg=event.currentTarget;
    const hit=event.target.closest('[data-forming-axis]');
    const activeMember=selectedMember();
    const boundary=formingBoundary(activeMember?.outline||data.outline);
    if(mode==='seam'&&hit&&!pending){
      const axis=(activeMember?.bends||bendList())[Number(hit.dataset.formingAxis)];
      const points=formingSeamThrough(axis.points,boundary);
      if(points){addLine(points);return;}
      say('无法沿该折位取到两处外边交点，请直接在外边选点。');
      return;
    }
    const matrix=svg.getScreenCTM();
    if(!matrix)return;
    const point=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse());
    const raw=[point.x,-point.y];
    const snapped=shopNearest(boundary,raw,12/Math.hypot(matrix.a,matrix.b));
    if(mode==='seam'&&!snapped){say('请在外轮廓附近点击，或用坐标录入端点。');return;}
    const selected=snapped||raw;
    if(pending){addLine([pending,selected]);return;}
    pending=selected;
    say(`已取第一点（${coord(pending)}）mm，请选第二点。`);
    renderPlot();
  }

  function showEditor(){
    const partners=data.parts||job.parts.filter(p=>p.n!==sourcePart&&!p.forming_parent&&!p.generated);
    const availableAxes=data.outline.length;
    q('[data-forming-body]').innerHTML=`<div class="forming-inputs">
      <fieldset class="forming-source" data-forming-inputs aria-label="方案依据">
      ${input('number','图号',plan.number,'maxlength="120"')}${input('revision','版次',plan.revision,'maxlength="80"')}
      ${input('source','图纸或工艺依据',plan.source,'maxlength="400" placeholder="分件图、焊接详图或工艺文件"')}
      </fieldset>
      <div class="forming-grid">
        <section class="forming-visual" aria-label="图形与检查结果">
          <nav class="forming-members" data-forming-members aria-label="查看板坯"></nav>
          <div class="forming-board"><svg id="formingPlanDrawing" role="img" aria-label="展开轮廓与折位"></svg></div>
          <div data-forming-bend-summary class="forming-bend-summary"></div>
          <section class="forming-report" aria-label="方案检查结果" data-forming-report tabindex="0"></section>
        </section>
        <fieldset class="forming-config" data-forming-inputs aria-label="工艺参数">
          <section class="forming-section" aria-labelledby="formingGeometryTitle">
            <div class="forming-section-head"><h3 id="formingGeometryTitle">拆缝与折位</h3></div>
            <div class="forming-tools">
              ${button('seam','画拆缝',`aria-pressed="false" ${data.outline.length?'':'disabled'}`)}
              ${button('bend','补充折位',`aria-pressed="false" ${availableAxes?'':'disabled'}`)}
            </div>
            <p class="hint" data-forming-draw-hint>${availableAxes?'选择拆缝或补充折位，再在原展开图上选点。':'当前没有可定位的展开轮廓。可先填写方案依据和装配要求。'}</p>
            <details data-forming-coordinates hidden><summary>用展开坐标录入端点</summary>
              <form data-forming-coordinate-form class="forming-coordinate-form">
                <div class="forming-fields">
                  ${['x1','y1','x2','y2'].map((axis,i)=>input(axis,`点 ${i<2?1:2} ${axis[0].toUpperCase()}（mm）`,'','type="number" step="any" required')).join('')}
                </div><button type="submit" class="btn">添加两点</button>
              </form>
            </details>
            <div data-forming-rows="seams"></div><div data-forming-rows="added_bends"></div>
          </section>
          <section class="forming-section" aria-labelledby="formingHemTitle">
            <div class="forming-section-head"><h3 id="formingHemTitle">压死边</h3>${button('add-hem','添加压死边')}</div>
            <p class="hint" data-forming-hem-hint>找不到 180° 折位时，可按图补充折位。</p>
            <div data-forming-rows="hems"></div>
          </section>
          <section class="forming-section" aria-labelledby="formingOrderTitle">
            <div class="forming-section-head"><h3 id="formingOrderTitle">折弯顺序</h3>${button('add-sequence','添加工步')}</div>
            <p class="hint" data-forming-sequence-hint></p>
            ${input('order_source','顺序依据',plan.order_source,'maxlength="400" placeholder="工艺卡或试折记录"')}
            <div data-forming-rows="sequence"></div>
          </section>
          <section class="forming-section" aria-labelledby="formingBrakeTitle">
            <h3 id="formingBrakeTitle">设备与装夹核查</h3>
            ${input('setup_source','轴向刀模端部、夹持、吨位与道间换位核查记录',plan.setup_source,'maxlength="400"')}
            <label class="check"><input name="setup_verified" type="checkbox" ${plan.setup_verified?'checked':''}>已按本件设备记录核实</label>
            ${input('brake.tooling_set_id','实际刀模组编号',plan.brake.tooling_set_id,
              `maxlength="100" ${job.process_template?.tooling_id?`placeholder="工单指定 ${h(job.process_template.tooling_id)}"`:''}`)}
            <div data-forming-brake></div>
          </section>
          <section class="forming-section" aria-labelledby="formingAssemblyTitle">
            <h3 id="formingAssemblyTitle">试装与装配</h3><div class="forming-fields">
              ${choose('assembly.status','装配核对',assemblyStates,plan.assembly.status)}
              ${input('assembly.source','装配依据',plan.assembly.source,'maxlength="400" placeholder="装配图、试装记录或交付要求"')}
            </div>
            <details data-forming-partners hidden><summary>选择配合件 <span data-forming-partner-count></span></summary>
              <div class="forming-partner-list">${partners.map(p=>`<label class="check">
                <input type="checkbox" name="assembly.parts" value="${h(p.n)}" ${plan.assembly.parts?.includes(p.n)?'checked':''}>
                #${h(p.n)} · ${h(p.name||p.part_name||'未命名零件')}</label>`).join('')||'<p class="hint">本单没有其他可选配合件。</p>'}</div>
            </details>
          </section>
        </fieldset>
      </div></div>
      <footer class="forming-footer">
        <p role="status" data-forming-status>${canEdit?'':'请刷新本单规则并重新计算后再修改。'}</p>
        <div class="forming-tools">
          ${button('preview','预览方案')}
          <a class="btn" data-forming-action="download">${icon('download')}下载核对稿</a>
          ${button('save','保存并重算','','primary')}
        </div>
      </footer>`;
    q('#formingPlanDrawing').onclick=onDrawingClick;
    q('[data-forming-coordinate-form]').onsubmit=event=>{
      event.preventDefault();
      const values=new FormData(event.currentTarget);
      addLine([['x1','y1'],['x2','y2']].map(pair=>pair.map(key=>Number(values.get(key)))));
    };
    for(const group of ['seams','added_bends','hems','sequence'])renderRows(group);
    syncMode(null,true);
    mountBrake();
    q('[data-forming-partner-count]').textContent=`（${plan.assembly.parts?.length||0} 件）`;
    baseline=snapshot();previewSnapshot=baseline;
    if(!data.context_stale)brake?.renderResult(brakeResult());
    syncControls();
  }

  function setData(response){
    data={...response,outline:response.outline||[],bends:response.bends||[]};
    plan={number:'',revision:'',source:'',seams:[],hems:[],sequence:[],order_source:'',setup_source:'',setup_verified:false,brake:{},
      added_bends:[],assembly:{status:'unverified',source:'',parts:[]},...structuredClone(response.plan)};
    plan.brake??={};
    plan.assembly={status:'unverified',source:'',parts:[],...plan.assembly};
    brake=null;result=response;busy=false;applied=false;reloadNeeded=false;previewed=false;
    geometryPreview=response.context_stale?null:geometryKey(plan);
    memberIndex=part.forming_parent&&part.n!==sourcePart?(part.forming_index||0):0;
    showEditor();
  }

  async function request(method,path='',payload){
    const response=await workbenchFetch(endpoint+path,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const json=await response.json();
    if(!response.ok){
      const error=Error(json.error||'操作失败，请重试。');
      error.status=response.status;
      throw error;
    }
    return json;
  }

  async function preview(fromBrake=false){
    if(busy||!canEdit||reloadNeeded)return;
    if(!currentRunMatches()){markStale();return;}
    const submitted=readPlan();
    busy=true;
    syncControls();showError();say('正在计算板坯和工艺检查…');
    try{
      const next=await request('POST','/preview',{run:data.run,version:data.version,plan:submitted});
      if(closed)return;
      const hasScoped=submitted.sequence.some(step=>scoped(step.id));
      const previousBlanks=hasScoped?blankGeometry(result):null;
      const currentBlanks=hasScoped?blankGeometry(next):null;
      const changedBlank=id=>scoped(id)&&previousBlanks.get(id)!==currentBlanks.get(id);
      result=next;
      geometryPreview=geometryKey(submitted);
      previewSnapshot=JSON.stringify(submitted);
      previewed=true;
      renderRows('sequence');
      if(submitted.sequence.some(step=>changedBlank(step.id))){
        const steps=submitted.brake.steps?.filter(step=>!changedBlank(step.id));
        mountBrake({...submitted.brake,steps});
      }
      syncMode(null,true);
      brake?.renderResult(brakeResult());
      say('预览已更新。');
      if(!fromBrake&&window.matchMedia('(max-width: 840px)').matches){
        q('[data-forming-members]').scrollIntoView({block:'nearest'});
      }
    }catch(error){
      if(!closed){
        if(error.status===409)markStale(error.message);
        else showError(error.message);
        say('预览未完成。');
      }
      if(fromBrake)throw error;
    }
    finally{busy=false;if(!closed)syncControls();}
  }

  function markStale(message='本单结果已变化。请关闭并刷新工单，再打开本件方案。'){
    reloadNeeded=true;
    showError(message);
    syncControls();
  }

  async function save(){
    if(busy||!canEdit||reloadNeeded||!canSave())return;
    if(!currentRunMatches()){markStale();return;}
    const submitted=readPlan();
    busy=true;
    syncControls();showError();say('正在保存方案…');
    try{
      const saved=await request('PUT','',{run:data.run,version:data.version,plan:submitted});
      applied=true;
      if(closed){if(current?.id===job.id)await refresh();return;}
      say('方案已保存，正在重新计算工单…');
      while(!closed){
        const state=await api(jobEndpoint+'?brief=1');
        if(state.run!==saved.run){markStale();return;}
        if(state.state==='done')break;
        if(state.state!=='processing')throw Error(state.error||'工单未完成重新计算，请查看工单状态。');
        await new Promise(resolve=>setTimeout(resolve,950));
      }
      if(closed)return;
      const response=await api(`${endpoint}?run=${encodeURIComponent(saved.run)}`);
      if(closed)return;
      if(current?.id===job.id&&current.run!==saved.run)await refresh();
      if(closed)return;
      setData(response);
      const download=q('[data-forming-action=download]');
      if(download.hasAttribute('href')){
        say('已保存并重算，可以下载本版核对稿。');
        download.focus({preventScroll:true});
      }else say('已保存并重算。请查看当前方案的待复核项目。');
    }catch(error){
      if(!closed){
        if(applied||error.status===409)markStale(error.message);
        else showError(error.message);
        say(applied?'方案已提交，请刷新工单核对结果。':'保留本次修改，可以重试保存。');
      }
    }finally{busy=false;if(!closed)syncControls();}
  }

  function handleField(event){
    const el=event.target, name=el.name;
    if(!name||el.closest('[data-forming-coordinate-form],[data-forming-brake]'))return;
    const row=el.closest('[data-row]');
    const value=el.type==='checkbox'?el.checked:el.type==='number'?(el.value===''?null:el.valueAsNumber):el.value;
    if(row){
      const index=Number(row.dataset.formingIndex);
      plan[row.dataset.row][index][name]=value;
      if(row.dataset.row==='added_bends'&&event.type==='change'){
        const spec=brake?.getSpec?.()??plan.brake;
        renderRows('hems');renderRows('sequence');renderPlot();
        mountBrake({...spec,steps:spec.steps?.filter(step=>foldId(step.id)!==`A${index+1}`)});
      }
      if(row.dataset.row==='seams'||row.dataset.row==='hems'){
        if(event.type==='change')renderRows('sequence');
      }
      if(row.dataset.row==='sequence'&&event.type==='change'){
        if(name==='id')renderRows('sequence',index);
        mountBrake();
      }
    }else if(name==='assembly.parts'){
      plan.assembly.parts=[...dialog.querySelectorAll('[name="assembly.parts"]:checked')].map(item=>Number(item.value));
      q('[data-forming-partner-count]').textContent=`（${plan.assembly.parts.length} 件）`;
    }else if(name==='brake.tooling_set_id')plan.brake.tooling_set_id=value;
    else if(name.startsWith('assembly.'))plan.assembly[name.split('.')[1]]=value;
    else if(Object.hasOwn(plan,name))plan[name]=value;
    syncControls();
  }

  const close=()=>{
    if(busy&&!applied){say('正在提交，请稍候。');return;}
    if(!dirty()||confirm(confirmLoss))dialog.close();
  };
  dialog.oncancel=event=>{
    event.preventDefault();
    if(mode&&!busy){
      syncMode(null,true);
      say('已结束选点。');
    }else close();
  };
  dialog.onclose=()=>{
    closed=true;
    if((applied||reloadNeeded)&&current?.id===job.id)void refresh().catch(()=>{});
    dialog.onclick=dialog.oninput=dialog.onchange=dialog.oncancel=dialog.onclose=null;
  };
  dialog.oninput=dialog.onchange=event=>{if(plan&&!busy&&canEdit&&!reloadNeeded)handleField(event);};
  dialog.onclick=event=>{
    const el=event.target.closest('[data-forming-action],[data-forming-member]');
    if(!el)return;
    const action=el.dataset.formingAction;
    if(action==='close'){close();return;}
    if(!plan)return;
    if(action==='download'){
      if(!el.hasAttribute('href'))event.preventDefault();
      return;
    }
    if(el.dataset.formingMember!=null){
      const selected=Number(el.dataset.formingMember);
      memberIndex=selected;syncMode(null,true);
      if(previewSnapshot===snapshot())brake?.renderResult(brakeResult());
      q(`[data-forming-member="${selected}"]`)?.focus();
      return;
    }
    if(busy||!canEdit||reloadNeeded)return;
    if(action==='preview'){void preview();return;}
    if(action==='save'){void save();return;}
    if(action==='seam'||action==='bend'){
      const currentMember=action==='seam'&&previewSnapshot===snapshot();
      syncMode(action===mode?null:action,currentMember);
      if(mode)q('#formingPlanDrawing').scrollIntoView({block:'nearest'});
      return;
    }
    if(action==='add-hem'){
      const bend=bendList().find(b=>hemEligible(b)&&!plan.hems.some(hem=>hem.bend===b.id));
      if(!bend)return;
      plan.hems.push({bend:bend.id,side:'left',return_mm:null,deduction_mm:null,flat_mm:null,datum:'',source:'',verified:false,
        value_mode:'measured_flat',pre_angle_deg:null,closed_gap_mm:null});
      renderRows('hems',plan.hems.length-1);
      renderRows('sequence');
    }else if(action==='add-sequence'){
      const next=availableSteps(stepCandidates())[0];
      if(!next)return;
      plan.sequence.push({id:next.id,flip:false,moving_side:'left'});
      renderRows('sequence',plan.sequence.length-1);
      mountBrake();
    }else{
      const row=el.closest('[data-row]');
      if(!row)return;
      const group=row.dataset.row,index=Number(row.dataset.formingIndex),rows=plan[group];
      const next=index+(action==='up'?-1:1);
      if(action==='remove'){
        rows.splice(index,1);
        if(group==='added_bends'){
          const idToRemove=`A${index+1}`;
          const spec=brake?.getSpec?.()??plan.brake;
          const renumber=id=>id.replace(/(^|-)A(\d+)$/, (original,prefix,number)=>Number(number)>index+1?
            `${prefix}A${Number(number)-1}`:original);
          for(const [list,key] of [['hems','bend'],['sequence','id']]){
            plan[list]=plan[list].filter(item=>foldId(item[key])!==idToRemove);
            for(const item of plan[list])item[key]=renumber(item[key]);
            renderRows(list);
          }
          const steps=spec.steps?.filter(step=>foldId(step.id)!==idToRemove).map(step=>({...step,id:renumber(step.id)}));
          mountBrake({...spec,steps});
        }
        renderRows(group,Math.min(index,rows.length-1));renderPlot();
        if(group==='seams'||group==='hems')renderRows('sequence');
        if(group==='sequence')mountBrake();
        if(!rows.length)q(`[data-forming-action="${{seams:'seam',added_bends:'bend',hems:'add-hem',sequence:'add-sequence'}[group]}"]`)?.focus();
      }else if(rows[next]){
        [rows[next],rows[index]]=[rows[index],rows[next]];
        renderRows(group,next);
        mountBrake();
      }
    }
    syncControls();
  };
  dialog.showModal();
  try{
    const response=await api(`${endpoint}?run=${encodeURIComponent(job.run)}`);
    if(!closed)setData(response);
  }catch(error){if(!closed){showError(error.message);q('[data-forming-body]').replaceChildren();}}
}
