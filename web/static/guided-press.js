'use strict';

const guidedPressAxes = {top:[0,1,2], front:[0,2,1], right:[1,2,0]};
const guidedPressViewNames = {top:'俯视 · XY', front:'正视 · XZ', right:'侧视 · YZ'};

function guidedPressNormal(hole){
  const axis=hole.world_axis, center=hole.world_center;
  if(![axis,center].every(vector=>Array.isArray(vector)&&vector.length===3&&vector.every(Number.isFinite)))return null;
  const length=Math.hypot(...axis);
  return length>.001?axis.map(value=>value/length):null;
}

function guidedPressFormed(hole,view){
  const normal=guidedPressNormal(hole), axes=guidedPressAxes[view];
  if(!normal||!axes)return null;
  const [a,b,c]=normal, [x,y]=axes;
  const tangent=Math.abs(a)<.8?[0,c,-b]:[-c,0,a];
  const length=Math.hypot(...tangent), u=tangent.map(value=>value/length);
  const v=[b*u[2]-c*u[1],c*u[0]-a*u[2],a*u[1]-b*u[0]];
  const radius=(hole.original_diameter??hole.diameter)/2;
  const circle=Array.from({length:33},(_,i)=>{
    const angle=i*Math.PI/16;
    return [x,y].map(j=>hole.world_center[j]+radius*(u[j]*Math.cos(angle)+v[j]*Math.sin(angle)));
  });
  return {center:[hole.world_center[x],hole.world_center[y]],circle};
}

function guidedPressPreferredView(hole,views){
  const normal=guidedPressNormal(hole);
  if(!normal)return null;
  return Object.keys(guidedPressAxes).filter(name=>Math.abs(normal[guidedPressAxes[name][2]])>=.5&&views.some(view=>view.name===name))
    .sort((a,b)=>Math.abs(normal[guidedPressAxes[b][2]])-Math.abs(normal[guidedPressAxes[a][2]]))[0];
}

function guidedPressPath(points,closed=false){
  return points?.length?'M'+points.map(([x,y])=>`${x} ${-y}`).join('L')+(closed?'Z':''):'';
}

function guidedPressBoard(model,selection,view,targetDiameter=null){
  const flat=view==='flat', origin=flat?[0,0]:view.origin, size=flat?model.size:view.size;
  const margin=Math.max(...size,1)*.065, hit=margin*.13;
  const [w,height]=size, [x,y]=origin;
  const bounds=[x-margin,-y-height-margin,w+2*margin,height+2*margin];
  const outline=flat?model.outline.map(ring=>guidedPressPath(ring,true)).join(''):
    view.segments.map(segment=>guidedPressPath(segment)).join('');
  const bends=flat?model.bends.map(bend=>`<path class="guided-press-bend" d="${guidedPressPath(bend.points)}"/>`).join(''):'';
  const marks=model.holes.map(hole=>{
    const formed=flat?null:guidedPressFormed(hole,view.name);
    if(!flat&&!formed)return '';
    const [cx,cy]=flat?[hole.x,hole.y]:formed.center;
    const shape=flat?`<circle cx="${cx}" cy="${-cy}" r="${hole.diameter/2}"/>`:
      `<path d="${guidedPressPath(formed.circle,true)}"/>`;
    const target=flat&&targetDiameter&&selection.has(hole.id)?
      `<circle class="guided-press-target" cx="${cx}" cy="${-cy}" r="${targetDiameter/2}"/>`:'';
    return `<g class="guided-press-hole${selection.has(hole.id)?' is-selected':''}" data-press-pick="${h(hole.id)}">
      <title>${h(hole.id)} · ${h(cx)}, ${h(cy)} mm</title>${shape}${target}
      <circle class="guided-press-hit" cx="${cx}" cy="${-cy}" r="${Math.max(hit,hole.diameter/2)}"/>
      <circle class="guided-press-center" cx="${cx}" cy="${-cy}" r="${hit*.42}"/></g>`;
  }).join('');
  const label=flat?'展开孔位':guidedPressViewNames[view.name];
  return `<svg role="img" aria-label="${label}" viewBox="${bounds.join(' ')}">
    <path class="guided-press-outline" d="${outline}"/>${bends}<g>${marks}</g></svg>`;
}

async function openGuidedPress(part){
  const job=current, run=job.run;
  const endpoint=`${jobUrl()}/parts/${part.n}/guided-press`;
  const model=await api(`${endpoint}?run=${encodeURIComponent(run)}`);
  if(current?.id!==job.id||current.run!==run)return;
  if(!model.holes.length){
    showToast(model.ambiguous_count?'本版圆孔无法唯一定位，请先核对展开图。':'本版展开图没有可选择的圆孔。');
    return;
  }
  const selected=new Set(), details=new Map(model.holes.map(hole=>[hole.id,hole]));
  const boards=model.views.filter(view=>guidedPressAxes[view.name]);
  const pendingIds=Object.keys(model.saved).filter(id=>
    details.has(id) && model.saved[id].status==='pending' && !model.saved[id].operation);
  const diameterOptions=model.groups.map((group,i)=>
    `<option value="${i}">Ø${h(group.diameter)} mm · ${group.hole_ids.length} 处</option>`).join('');
  const viewOptions=boards.map(view=>`<option value="${view.name}">${guidedPressViewNames[view.name]}</option>`).join('');
  let preview=null;
  const absent=model.holes.filter(hole=>!guidedPressNormal(hole)).length;
  const status=(hole,saved)=>{
    if(saved?.status==='pending')return `<small class="guided-press-pending">${h(saved.reasons.join('、'))}</small>`;
    if(saved)return `<small>已确认 · ${h(saved.model)} · ${h(saved.face)}</small>`;
    if(!guidedPressNormal(hole))return '<small>缺少成形孔位依据</small>';
    return '';
  };
  const rows=model.holes.map(hole=>{
    const original=hole.original_diameter??hole.diameter, saved=model.saved[hole.id];
    const dimensions=original===hole.diameter?`Ø${original}`:`原 Ø${original} · 当前 Ø${hole.diameter}`;
    return `<div class="guided-press-row"><label><input type="checkbox" data-press-hole="${h(hole.id)}"><span>
      <strong>${h(hole.id)}</strong> ${h(dimensions)} mm ${status(hole,saved)}</span></label>
      ${saved?.status==='pending'?`<button type="button" class="text-btn" data-press-resume="${h(hole.id)}">补齐</button>`:''}</div>`;
  }).join('');
  const warnings=[model.ambiguous_count?`${model.ambiguous_count} 个重复孔号未纳入选择。`:'',
    absent?`${absent} 处缺少唯一成形定位，仍可核对和保存底孔尺寸。`:''].filter(Boolean).join(' ');
  modal('设置孔位与工序',`<div id="guidedPress">
    <p class="sub">${h(guidedPartLabel(part))}</p>
    <label class="field">本次处理<select id="guidedPressMode">
      ${model.press_allowed?'<option value="press">设置压铆</option><option value="pending">仅保存孔径，压铆待确认</option>':''}
      <option value="cut">只切孔</option>
    </select></label>
    <p id="guidedPressModeHint" class="hint"></p>
    <div class="guided-press-workspace">
      <section><h3>选孔</h3><label class="field">按原孔径选组<select id="guidedPressGroup">
        <option value="">逐孔选择</option>
        ${pendingIds.length?`<option value="pending">全部压铆待确认孔 · ${pendingIds.length} 处</option>`:''}
        ${diameterOptions}</select></label>
        <div class="guided-press-selection"><span id="guidedPressCount" role="status"></span><button type="button" class="text-btn" id="guidedPressClear">清空</button></div>
        <div class="guided-press-rows">${rows}</div></section>
      <section><div class="guided-press-figures">
        <figure><figcaption>展开孔位</figcaption><div class="guided-press-board" id="guidedPressFlat"></div></figure>
        <figure><figcaption><label>成形孔位 ${boards.length?`<select id="guidedPressView">${viewOptions}</select>`:''}</label></figcaption>
          <div class="guided-press-board" id="guidedPressFormed"></div></figure>
      </div><p class="hint">点击图面或勾选孔号。再次点击可从本次选择中排除。</p>
      ${warnings?`<p class="hint">${h(warnings)}</p>`:''}</section>
    </div>
    <div class="guided-press-fields">
      <label class="field">目标孔径 mm<input id="guidedPressDiameter" type="number" min="0.2" max="10000" step="any" required></label>
      <label class="field" data-press-field>五金型号<input id="guidedPressModel" maxlength="100"></label>
      <label class="field" data-press-field>压铆面<input id="guidedPressFace" maxlength="100"></label>
    </div>
    <label class="field">本单工艺依据<textarea id="guidedPressSource" rows="2" maxlength="400" required></textarea></label>
    <section id="guidedPressPreview" hidden></section>
  </div>`,'预览修改',async()=>{
    if(!selected.size)throw Error('请先选择待处理的圆孔。');
    if(preview){
      if(!root.querySelector('#guidedPressConfirm').checked)throw Error('请核对预览并勾选确认。');
      const result=await post(`${endpoint}/apply`,{...preview.payload,token:preview.data.token,confirmed:true});
      await refresh();
      showToast(result.unchanged?'这组孔已保存。':{
        cut:'已保存切割孔，已清除所选孔的压铆待确认。',
        pending:'孔径已保存，压铆待确认。',
        ready:'已保存所选孔的压铆工序。'
      }[result.status]);
      return;
    }
    const cutOnly=mode.value==='cut';
    const payload={run,hole_ids:[...selected],diameter:diameter.valueAsNumber,
      model:cutOnly?'':modelField.value.trim(), face:cutOnly?'':face.value.trim(),
      source:source.value.trim(), diameter_only:mode.value==='pending', cut_only:cutOnly};
    const payloadKey=revision;
    const data=await post(`${endpoint}/preview`,payload);
    if(!root.isConnected||payloadKey!==revision)return false;
    preview={payload,data};
    render();
    previewArea.hidden=false;
    const cut=data.status==='cut', pending=data.status==='pending';
    previewArea.innerHTML=`<h3>${cut?'只切孔预览':pending?'孔径修改预览 · 压铆待确认':'孔径与压铆工序预览'}</h3>
      <p>${data.holes.length} 处圆孔 · ${cut?'仅切割，清除所选孔的压铆待确认':pending?'仅保存孔径':`${h(payload.model)} · ${h(payload.face)}`}</p>
      <div class="guided-press-preview-table"><table><thead><tr><th scope="col">孔号</th><th scope="col">当前值 → 目标值 mm</th>${cut?'':'<th scope="col">成形投影坐标 mm</th>'}</tr></thead><tbody>
      ${data.holes.map(row=>`<tr><th scope="row">${h(row.hole)}</th><td>Ø${h(row.before)} → Ø${h(row.after)}</td>${cut?'':`<td>${row.formed?
        `${guidedPressViewNames[row.formed.view]} · (${h(row.formed.x)}, ${h(row.formed.y)})`:'待确认'}</td>`}</tr>`).join('')}
      </tbody></table></div>
      <label class="check"><input type="checkbox" id="guidedPressConfirm">我已核对选孔、孔径和本单工艺依据${cut?'，确认只切孔':pending?'，先保存孔径':'，确认加工面'}</label>`;
    submitButton.textContent=cut?'确认只切孔':pending?'确认保存孔径':'确认保存压铆';
    root.querySelector('#guidedPressConfirm').focus();
    return false;
  });

  const root=$('#guidedPress'), group=root.querySelector('#guidedPressGroup');
  const diameter=root.querySelector('#guidedPressDiameter'), modelField=root.querySelector('#guidedPressModel');
  const face=root.querySelector('#guidedPressFace'), source=root.querySelector('#guidedPressSource');
  const mode=root.querySelector('#guidedPressMode'), viewChoice=root.querySelector('#guidedPressView');
  const previewArea=root.querySelector('#guidedPressPreview'), submitButton=root.closest('form').querySelector('[type=submit]');
  const checks=[...root.querySelectorAll('[data-press-hole]')];
  let revision=0;
  root.closest('dialog').classList.add('wide-dialog');

  function invalidate(){
    revision++;
    preview=null;
    previewArea.hidden=true;
    submitButton.textContent='预览修改';
  }
  function render(){
    const cutOnly=mode.value==='cut';
    for(const field of root.querySelectorAll('[data-press-field]')){
      field.style.display=cutOnly?'none':'';
    }
    root.querySelector('#guidedPressModeHint').textContent=cutOnly
      ?'保存所选孔的切割尺寸，清除对应的压铆待确认。'
      :'五金型号或压铆面留空时，保存孔径并保留压铆待确认。';
    checks.forEach(input=>{input.checked=selected.has(input.dataset.pressHole);});
    root.querySelector('#guidedPressCount').textContent=`已选 ${selected.size} 处`;
    root.querySelector('#guidedPressFlat').innerHTML=guidedPressBoard(model,selected,'flat',preview?.data.holes[0]?.after);
    const view=boards.find(item=>item.name===viewChoice?.value);
    root.querySelector('#guidedPressFormed').innerHTML=view?guidedPressBoard(model,selected,view):'本版没有可用的成形投影。';
  }
  function chooseView(id){
    const name=guidedPressPreferredView(details.get(id),boards);
    if(name&&viewChoice)viewChoice.value=name;
  }
  function toggle(id){
    if(selected.has(id))selected.delete(id);
    else{selected.add(id);chooseView(id);}
    invalidate();
    render();
  }
  group.onchange=()=>{
    selected.clear();
    if(group.value!==''){
      const ids=group.value==='pending'?pendingIds:model.groups[Number(group.value)].hole_ids;
      ids.forEach(id=>selected.add(id));
      chooseView(ids.find(id=>guidedPressNormal(details.get(id)))||ids[0]);
      if(group.value==='pending'){
        const diameters=new Set(ids.map(id=>details.get(id).diameter));
        diameter.value=diameters.size===1?[...diameters][0]:'';
      }
    }
    invalidate();
    render();
  };
  root.querySelector('#guidedPressClear').onclick=()=>{group.value='';group.onchange();};
  if(viewChoice)viewChoice.onchange=render;
  root.addEventListener('click',event=>{
    const picked=event.target.closest('[data-press-pick]')?.dataset.pressPick;
    if(picked){toggle(picked);return;}
    const resume=event.target.closest('[data-press-resume]')?.dataset.pressResume;
    if(!resume)return;
    const saved=model.saved[resume];
    group.value='';selected.clear();selected.add(resume);chooseView(resume);
    diameter.value=saved.diameter;modelField.value=saved.model;face.value=saved.face;
    source.value=saved.reasons.some(reason=>reason.includes('已变化'))?'':saved.source;
    mode.value=model.press_allowed?'press':'cut';
    invalidate();render();modelField.focus();
  });
  root.addEventListener('input',event=>{
    if(event.target.dataset.pressHole){toggle(event.target.dataset.pressHole);return;}
    if([diameter,modelField,face,source,mode].includes(event.target)){
      const hadPreview=!!preview;
      invalidate();
      if(hadPreview||event.target===mode)render();
    }
  });
  render();
}
