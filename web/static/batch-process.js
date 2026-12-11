'use strict';

const batchKinds={mark:'定位打标',cut_open:'独立激光割线',tap:'攻牙',countersink:'锥形沉孔',counterbore:'平底沉孔',weld:'焊缝'};
const batchMetric=value=>Number(value.toFixed(3)).toString();
const batchLength=points=>Math.hypot(points[1][0]-points[0][0],points[1][1]-points[0][1]);

async function openBatchProcess(part){
  const host=$('#batchProcessDialog'), job=current, run=job.run;
  if(host.open)return;
  const endpoint=`${jobUrl()}/parts/${part.n}/batch-process`;
  const q=s=>host.querySelector(s);
  host.innerHTML=`<header class="dialog-head"><div><h2 id="batchTitle">批量设置工序</h2>
    <p class="meta">${h(guidedPartLabel(part))}</p></div><button class="iconbtn" type="button" data-close aria-label="关闭">${icon('close')}</button></header>
    <div class="batch-toolbar"><label class="field">工序类型<select name="kind">${Object.entries(batchKinds).map(([v,s])=>`<option value="${v}">${s}</option>`).join('')}</select></label>
    <label class="field" data-saved hidden>已保存的组<select name="saved"></select></label></div>
    <div data-content><p role="status">正在读取本版 STEP 和展开图…</p></div>
    <p class="error" data-error role="alert"></p>
    <footer class="actions"><button type="button" class="btn" data-close>关闭</button><button type="button" class="btn" data-preview disabled>预览</button>
    <button type="button" class="btn primary" data-batch-save disabled>保存到 ${h(guidedPartLabel(part))}</button></footer>`;
  host.showModal();
  const body=q('[data-content]'),kindField=q('[name=kind]'),savedField=q('[name=saved]');
  const save=q('[data-batch-save]'),previewButton=q('[data-preview]'),error=q('[data-error]');
  let model=null,revision=0,lines=[],token=null,groupId=null,busy=false,seed='',removing=false;
  let groups=new Set(),refs=new Set(),excluded=new Set();
  const active=()=>host.open&&body.isConnected&&current?.id===job.id&&current.run===run;
  const kind=()=>kindField.value;
  const pattern=()=>q('[name=pattern]')?.value||'frame';
  const isFrame=()=>kind()==='mark'&&pattern()==='frame';
  const sources=()=>kind()==='cut_open'?model.cut_refs:model.contacts;
  function invalidate(){
    revision++;
    removing=false;save.textContent='保存到 '+guidedPartLabel(part);
    lines=[];token=null;save.disabled=true;error.textContent='';
  }
  function markChanged(){
    invalidate();
    if(isFrame())excluded.clear();
    else excluded=new Set([...excluded].filter(id=>refs.has(id)));
    draw();
  }
  function requestBody(){
    const args={run,kind:kind(),excluded:[...excluded]};
    if(groupId)args.group_id=groupId;
    if(removing)return {run,kind:kind(),group_id:groupId,remove:true};
    if(kind()==='mark'){
      args.face=q('[name=face]').value;
      args.pattern=pattern();
    }
    if(isFrame())args.groups=[...groups];
    else args.refs=[...refs];
    if(kind()==='cut_open'){
      args.anchor=q('[name=anchor]').value;
      if(q('[name=angle]').value==='')throw Error('请填写割线方向角。');
      args.angle=Number(q('[name=angle]').value);
    }
    if(kind()==='cut_open'||isFrame()){
      args.length=Number(q('[name=length]').value);
      if(!(args.length>0))throw Error('请填写大于零的线长。');
    }
    return args;
  }
  async function preview(){
    const version=++revision;
    token=null;save.disabled=true;error.textContent='';
    try{
      const result=await post(endpoint+'/preview',requestBody());
      if(!active()||revision!==version)return;
      lines=result.lines;token=result.token;
      draw();
      if(removing)q('[data-count]').textContent='本组登记的线将从当前板件移除。';
      if(!token)error.textContent=lines.find(l=>l.selected&&l.problem)?.problem||'请至少选择一处加工位置。';
    }catch(err){
      if(active()&&revision===version){lines=[];draw();error.textContent=err.message;}
    }
  }
  function toggleLine(id){
    if(excluded.has(id))excluded.delete(id);else excluded.add(id);
    const line=lines.find(l=>l.id===id);
    if(line)line.selected=!excluded.has(id);
    token=null;draw();void preview();
  }
  function chooseSource(id){
    if(!id)return;
    seed=id;
    if(refs.has(id))refs.delete(id);else refs.add(id);
    markChanged();
  }
  function setGroup(id){
    if(groups.has(id))groups.delete(id);else groups.add(id);
    markChanged();drawAssembly();
  }
  function drawAssembly(){
    const canvas=q('[data-batch-assembly]');
    if(!canvas||!model||!isFrame())return;
    const selected=model.groups.filter(g=>groups.has(g.id)).flatMap(g=>g.members);
    mountAssemblyView({canvas,status:q('[data-assembly-status]'),job,selected,dim:selected.length>0,
      onPick:n=>{const group=model.groups.find(g=>g.members.includes(n));if(group)setGroup(group.id);}});
  }
  function stroke(points,cls,attrs=''){
    return `<path class="${cls}" d="${guidedPressPath(points)}" ${attrs}/>`;
  }
  function draw(){
    if(!model||!q('[data-flat]'))return;
    const [w,height]=model.size,margin=Math.max(w,height)*.035||1;
    let content=`<path class="batch-outline" d="${model.outline.map(r=>guidedPressPath(r,true)).join('')}"/>`;
    if(kind()==='mark'){
      for(const f of model.footprints){
        content+=`<path d="${guidedPressPath(f.points,true)}" class="batch-footprint ${groups.has(f.group)?'chosen':''}" ${isFrame()?`data-pick-group="${h(f.group)}"`:''}><title>装配位置 #${h(f.member)}</title></path>`;
      }
    }
    if(!isFrame()){
      for(const ref of sources()){
        const css=refs.has(ref.id)?'chosen':'';
        content+=stroke(ref.points,`batch-reference ${css}`)+stroke(ref.points,'batch-hit',`data-pick-ref="${h(ref.id)}"`);
      }
      const example=sources().find(r=>r.id===seed);
      if(example&&kind()==='cut_open'){
        const font=margin*.86;
        example.points.forEach(([x,y],i)=>{
          content+=`<g class="batch-end"><circle cx="${x}" cy="${-y}" r="${font*.2}"/><text x="${x+font*.3}" y="${-y-font*.2}" font-size="${font}">${i?'B':'A'}</text></g>`;
        });
      }
    }
    lines.forEach(line=>{
      const css=line.selected?(line.problem?'problem':'chosen'):'excluded';
      content+=stroke(line.points,`batch-line ${css}`)+stroke(line.points,'batch-hit',`data-pick-line="${h(line.id)}"`);
    });
    q('[data-flat]').innerHTML=`<svg aria-label="展开位置预览" role="img" viewBox="${[-margin,-height-margin,w+2*margin,height+2*margin].join(' ')}">${content}</svg>`;
    q('[data-count]').textContent=lines.length?`已选 ${lines.filter(l=>l.selected).length} / ${lines.length} 条`:
      isFrame()?`已选 ${model.groups.filter(g=>groups.has(g.id)).reduce((acc,g)=>acc+g.members.length,0)} 根加筋`:`已选 ${refs.size} 处参考位置`;
    for(const input of host.querySelectorAll('[data-batch-group]'))input.checked=groups.has(input.value);
    if(!isFrame()){
      q('[name=reference]').value=seed;
      q('[data-similar]').disabled=!seed;
    }
    const corners=lines.filter(l=>l.role==='corner').map(l=>l.points[0]);
    const center=corners.length?[0,1].map(i=>corners.reduce((sum,p)=>sum+p[i],0)/corners.length):null;
    const names=lines.map((l,i)=>{
      if(l.role==='middle')return '中间筋整边 '+(lines.slice(0,i).filter(other=>other.role==='middle').length+1);
      if(l.role!=='corner'||!center)return '线 '+(i+1);
      const [[x,y],[x2,y2]]=l.points;
      const label=(x>=center[0]?'右':'左')+(y>=center[1]?'上':'下')+'角';
      const directions=['向右','向右上','向上','向左上','向左','向左下','向下','向右下'];
      return label+' · '+directions[(Math.round(Math.atan2(y2-y,x2-x)*4/Math.PI)+8)%8];
    });
    q('[data-lines]').innerHTML=lines.map((l,i)=>`<label class="batch-row ${l.selected&&l.problem?'problem':''}"><input type="checkbox" data-batch-line-check="${h(l.id)}" ${l.selected?'checked':''}>
        <span>${h(names[i])} · ${batchMetric(batchLength(l.points))} mm</span>${l.selected&&l.problem?`<small>${h(l.problem)}</small>`:''}</label>`).join('');
    save.disabled=busy||!token;
  }
  function showFields(record){
    invalidate();seed='';
    groupId=record?.id||null;groups=new Set(record?.groups||[]);refs=new Set(record?.refs||[]);excluded=new Set(record?.excluded||[]);
    const mark=kind()==='mark',frame=mark&&(record?.pattern||'frame')==='frame',choices=mark?model.contacts:model.cut_refs;
    body.innerHTML=`<div class="batch-main"><section class="batch-config">
      ${mark?`<label class="field">画法<select name="pattern"><option value="frame">四角短线＋中间两条整边线</option><option value="contact">沿所选接触边打标</option></select></label>`:''}
      ${frame?`<fieldset class="batch-groups"><legend>选择加筋</legend>${model.groups.map(g=>`<label class="check"><input type="checkbox" value="${h(g.id)}" data-batch-group>${h(g.label)}（${g.members.length} 根）</label>`).join('')||'<p>当前件没有已定位的加筋组。</p>'}</fieldset>`:
      `<label class="field">参考位置<select name="reference"><option value="">图上点选或从列表选择</option>${choices.map((r,i)=>`<option value="${h(r.id)}">${h(r.label||'位置 #'+r.member+' 接触边')} · ${i+1}</option>`).join('')}</select></label>
      <div class="actions"><button type="button" class="btn" data-similar>选中同类位置</button><button type="button" class="text-btn" data-clear-refs>清除选择</button></div>`}
      ${mark?`<label class="field">加工面<select name="face" aria-label="加工面"><option value="">请选择加工面</option><option>内侧</option><option>外侧</option></select></label>`:
      `<label class="field">割线起点<select name="anchor"><option value="start">参考线起点 A</option><option value="end">参考线端点 B</option><option value="middle">参考线中点</option></select></label>
      <label class="field">相对参考线的方向角 °<input name="angle" type="number" step="any" value="${h(record?.angle??0)}"></label><small>0° 沿参考线，90° 向左转。从中点起割时按 A → B 定方向。</small>`}
      ${frame||!mark?`<label class="field">${mark?'角线统一长度':'割线长度'} mm<input name="length" type="number" min="0.001" step="any" value="${h(record?.length??'')}" placeholder="输入毫米数"></label>`:''}
      ${mark&&model.warning?`<p class="hint">${h(model.warning)}</p>`:''}
      <strong data-count role="status"></strong><div data-lines class="batch-lines"></div>
      ${groupId?'<button type="button" class="text-btn" data-remove-group>移除本组</button>':''}</section>
      <section class="batch-views"><figure><figcaption>展开图</figcaption><div data-flat class="batch-board"></div></figure>
      ${frame?`<figure><figcaption>装配位置</figcaption><canvas data-batch-assembly aria-label="选中的加筋装配位置"></canvas><small data-assembly-status></small></figure>`:''}</section></div>`;
    if(mark){q('[name=pattern]').value=frame?'frame':'contact';q('[name=face]').value=record?.face||'';}
    else q('[name=anchor]').value=record?.anchor||'start';
    previewButton.disabled=false;draw();drawAssembly();
  }
  function switchKind(){
    if(!['mark','cut_open'].includes(kind())){
      const next=kind();
      host.close();attempt(()=>openShopPlan(part,next));return;
    }
    if(!model)return;
    const records=model.saved.filter(r=>r.kind===kind());
    savedField.innerHTML=`<option value="">新建一组</option>${records.map((r,i)=>`<option value="${h(r.id)}">第 ${i+1} 组 · ${h(r.face||batchKinds[r.kind])}${r.length?' · '+h(r.length)+' mm':''}</option>`).join('')}`;
    q('[data-saved]').hidden=!records.length;savedField.value=records.at(-1)?.id||'';
    showFields(records.at(-1));
  }
  host.onchange=event=>{
    const target=event.target;
    if(target===kindField){switchKind();return;}
    if(!model)return;
    if(target===savedField){showFields(model.saved.find(r=>r.id===target.value));return;}
    if(target.hasAttribute('data-batch-group')){setGroup(target.value);return;}
    if(target.hasAttribute('data-batch-line-check')){toggleLine(target.dataset.batchLineCheck);return;}
    if(target.name==='reference'){chooseSource(target.value);return;}
    if(target.name==='pattern'){
      const face=q('[name=face]').value;
      showFields({id:groupId,face,pattern:target.value});return;
    }
    if(target.name==='face'||target.name==='anchor'){invalidate();draw();}
  };
  host.oninput=e=>{
    if(e.target.name==='length'||e.target.name==='angle'){invalidate();draw();}
  };
  host.onclick=async event=>{
    const target=event.target.closest('button,[data-pick-group],[data-pick-ref],[data-pick-line]');
    if(!target)return;
    if(target.hasAttribute('data-close')){if(!busy)host.close();return;}
    if(!model||busy)return;
    if(target.hasAttribute('data-preview')){await preview();return;}
    if(target.hasAttribute('data-remove-group')){
      invalidate();removing=true;save.textContent='确认移除本组';await preview();return;
    }
    if(target.dataset.pickGroup){setGroup(target.dataset.pickGroup);return;}
    if(target.dataset.pickLine){toggleLine(target.dataset.pickLine);return;}
    if(target.dataset.pickRef){chooseSource(target.dataset.pickRef);return;}
    if(target.hasAttribute('data-similar')){
      const group=sources().find(r=>r.id===seed);
      if(group)sources().filter(r=>r.family===group.family).forEach(r=>refs.add(r.id));
      markChanged();return;
    }
    if(target.hasAttribute('data-clear-refs')){seed='';refs.clear();markChanged();return;}
    if(target===save&&token){
      busy=true;save.disabled=true;save.textContent='正在保存…';
      const payload={...requestBody(),token};
      host.querySelectorAll('button,input,select').forEach(field=>{field.disabled=true;});
      try{
        await post(endpoint+'/apply',payload);
        await refresh();host.close();showToast('本组工序已保存');
      }catch(err){error.textContent=err.message;token=null;}
      finally{
        busy=false;
        if(host.open){
          host.querySelectorAll('button,input,select').forEach(field=>{field.disabled=false;});
          save.textContent='保存到 '+guidedPartLabel(part);draw();
        }
      }
    }
  };
  host.oncancel=event=>{if(busy)event.preventDefault();};
  try{
    model=await api(`${endpoint}?run=${encodeURIComponent(run)}`);
    if(active())switchKind();
  }catch(err){if(active()){body.innerHTML='';error.textContent=err.message;}}
}
