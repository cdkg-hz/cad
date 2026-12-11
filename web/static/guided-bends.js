'use strict';

function guidedSameBend(a,b){
  return a.radius===b.radius && a.thickness===b.thickness && (a.angle??90)===(b.angle??90);
}

function guidedBendDefault(row,bend,patch){
  const material=patch?.material??row.material;
  if(material===row.material)return bend;
  return Object.hasOwn(bend.material_defaults||{},material)?bend.material_defaults[material]:{};
}

function guidedBendGroups(rows,patches,baseline){
  const groups=new Map();
  for(const row of rows){
    const material=patches[row.part]?.material??row.material;
    for(const bend of row.bends){
      const defaults=baseline(row,bend);
      const key=JSON.stringify([material,bend.thickness,bend.radius,bend.angle??90,bend.editable!==false,
        defaults.deduction??null,defaults.source||'',defaults.scope||'',defaults.ansi_k??null]);
      if(!groups.has(key))groups.set(key,{key,material,bend,defaults,members:[]});
      groups.get(key).members.push({row,bend});
    }
  }
  return [...groups.values()];
}

function guidedBendRangeError(bend,value){
  const limit=bend.deduction_upper_limit;
  if(!Number.isFinite(value) || !Number.isFinite(limit) || (value>0 && value<limit))return '';
  const condition=`${bend.angle??90}° · 板厚 ${bend.thickness} mm · 内 R${bend.radius}`;
  return `${condition}。每道扣除须大于 0 且小于 ${Number(limit.toPrecision(8))} mm，当前填了 ${value} mm。`;
}

function guidedAnsiKDeduction(bend,k){
  const radians=(bend.angle??90)*Math.PI/180;
  return bend.deduction_upper_limit-radians*(bend.radius+k*bend.thickness);
}

function guidedAnsiKGroups(groups,valueFor){
  const available=new Map();
  for(const group of groups){
    const {material,bend}=group;
    if(!material || bend.editable===false || !Number.isFinite(bend.deduction_upper_limit))continue;
    const members=group.members.filter(({row,bend})=>valueFor(row,bend)==null);
    if(!members.length)continue;
    const key=JSON.stringify([material,bend.thickness,bend.radius]);
    if(!available.has(key))available.set(key,{
      label:`${material} · 厚 ${bend.thickness} mm · 内 R${bend.radius}`,conditions:[]
    });
    available.get(key).conditions.push({bend,members});
  }
  return available;
}

function renderGuidedAnsiKTrial(holder,groups,valueFor,apply){
  holder.innerHTML=`<details id="guideKTrial" class="guide-k-trial"><summary>用 K 因子试算</summary>
    <p class="sub">同一折弯工艺下选一组条件，输入已知的 ANSI K 值。试算用于核对稿。</p>
    <div class="guide-bend-batch">
      <label class="field">折弯条件<select data-k-group></select></label>
      <label class="field">ANSI K 因子<input data-k-value type="number" step="any" placeholder="0 到 1"></label>
      <button class="btn" type="button" data-k-calculate>预览扣除值</button>
      <button class="btn" type="button" data-k-apply disabled>填入空白行</button>
    </div>
    <p class="error" data-k-error role="alert"></p>
    <ul data-k-preview hidden></ul></details>`;
  const details=holder.querySelector('details'), choice=holder.querySelector('[data-k-group]');
  const factor=holder.querySelector('[data-k-value]'), calculate=holder.querySelector('[data-k-calculate]');
  const confirm=holder.querySelector('[data-k-apply]'), previewList=holder.querySelector('[data-k-preview]');
  const error=holder.querySelector('[data-k-error]');
  let preview;
  function clearPreview(){
    preview=null;
    previewList.hidden=true;
    previewList.replaceChildren();
    error.textContent='';
    confirm.disabled=true;
  }
  function updateChoices(){
    const available=guidedAnsiKGroups(groups,valueFor), previous=choice.value;
    choice.innerHTML='<option value="">'+(available.size?'选择同一组折弯条件':'暂无可试算的空白条件')+'</option>'+
      [...available].map(([key,group])=>`<option value="${h(key)}">${h(group.label)}</option>`).join('');
    if(available.has(previous))choice.value=previous;
    else if(available.size===1)choice.value=available.keys().next().value;
    choice.disabled=factor.disabled=calculate.disabled=!available.size;
  }
  updateChoices();
  details.ontoggle=()=>{
    if(details.open){clearPreview();updateChoices();}
  };
  choice.onchange=factor.oninput=clearPreview;
  calculate.onclick=()=>{
    clearPreview();
    const group=guidedAnsiKGroups(groups,valueFor).get(choice.value);
    const k=factor.valueAsNumber;
    if(!group){error.textContent='请选择仍有空白扣除值的折弯条件。';return;}
    if(!Number.isFinite(k) || k<0 || k>1){
      error.textContent='ANSI K 因子须在 0 到 1 之间。';factor.focus();return;
    }
    const values=group.conditions.map(item=>({...item,deduction:guidedAnsiKDeduction(item.bend,k)}));
    const invalid=values.map(({bend,deduction})=>guidedBendRangeError(bend,deduction)).find(Boolean);
    if(invalid){error.textContent=invalid;return;}
    preview={k,members:values.flatMap(item=>item.members)};
    previewList.innerHTML=values.map(({bend,deduction,members})=>
      `<li>${h(bend.angle??90)}° · 每道扣 ${h(Number(deduction.toFixed(4))||Number(deduction.toPrecision(4)))} mm · ${members.length} 个位置</li>`).join('');
    previewList.hidden=false;
    confirm.disabled=false;
  };
  confirm.onclick=()=>{
    if(!preview)return;
    if(preview.members.some(({row,bend})=>valueFor(row,bend)!=null)){
      clearPreview();
      updateChoices();
      error.textContent='所选条件已有扣除值，请重新预览可填入的空白行。';
      return;
    }
    apply(preview.members,null,preview.k);
  };
}

function renderBendTable(holder,groups,valueFor,apply){
  if(!groups.length){holder.replaceChildren();return;}
  const batch=groups.filter(g=>g.material && g.bend.editable!==false).length>1;
  holder.innerHTML=`<h3>整单折弯扣除</h3>
    <p class="sub">程序按材料、板厚、内半径和折弯角度匹配工艺表。相同条件只填一次。</p>
    <div class="guide-bend-list">${groups.map((group,i)=>{
      const {material,bend,members,defaults}=group;
      const values=new Set(members.map(m=>valueFor(m.row,m.bend)??''));
      const value=values.size===1?[...values][0]:'';
      const basis=[defaults.ansi_k==null?'':`ANSI K ${defaults.ansi_k} 试算`,defaults.source].filter(Boolean).join(' · ');
      const source=values.size>1?'各件已有不同取值':value!=='' && value!==defaults.deduction?'本次填写':basis;
      const condition=`${material||'材料待填'} · 厚 ${bend.thickness} mm · 内 R${bend.radius} · ${bend.angle??90}°`;
      const locked=!material||bend.editable===false;
      return `<div class="guide-bend-line"><label class="check">${batch && !locked?`<input type="checkbox" data-bend-select="${i}">`:''}
        <span>${h(condition)}<small>${h(members.map(m=>'#'+number(m.row.part)).join('、'))}</small></span></label>
        <label class="field">每道扣除 mm<input data-bend-group="${i}" aria-label="${h(condition+' 每道扣除 mm')}" type="number" step="any" value="${h(value)}" ${locked?'disabled':''}
        placeholder="${values.size>1?'逐件值不同':!material?'先填材料':'待补'}"></label>
        <small class="sub" data-bend-source>${h(source)}</small></div>`;
    }).join('')}</div>
    ${batch?`<div class="guide-bend-batch">
      <label class="field">多种条件共用的扣除值 mm<input data-bend-shared type="number" step="any" placeholder="工艺表给出相同值时填写"></label>
      <button type="button" class="btn" data-bend-fill disabled>填入勾选条件</button></div>
      <p id="guideBendBatchError" class="error" role="alert"></p>`:''}<div data-k-trial></div>`;
  renderGuidedAnsiKTrial(holder.querySelector('[data-k-trial]'),groups,valueFor,apply);
  const fields=[...holder.querySelectorAll('[data-bend-group]')];
  function sourceLabel(index,raw){
    const group=groups[index];
    const source=fields[index].closest('.guide-bend-line').querySelector('[data-bend-source]');
    source.textContent=raw!=='' && Number(raw)!==group.defaults.deduction?'本次填写':group.defaults.source||'';
  }
  fields.forEach((field,index)=>{
    const validate=()=>field.setCustomValidity(guidedBendRangeError(groups[index].bend,field.valueAsNumber));
    validate();
    field.oninput=()=>{
      validate();
      if(!field.validity.badInput){apply(groups[index].members,field.value);sourceLabel(index,field.value);}
    };
    field.onblur=()=>{
      const group=groups[index], saved=group.defaults.deduction;
      if(!field.value && saved!=null && !field.validity.badInput &&
          group.members.every(m=>valueFor(m.row,m.bend)===saved))field.value=saved;
    };
  });
  const fill=holder.querySelector('[data-bend-fill]');
  if(!fill)return;
  const raw=holder.querySelector('[data-bend-shared]');
  const checks=[...holder.querySelectorAll('[data-bend-select]')];
  const error=holder.querySelector('#guideBendBatchError');
  function sync(){
    error.textContent='';
    fill.disabled=!Number.isFinite(raw.valueAsNumber)||!checks.some(c=>c.checked);
  }
  checks.forEach(c=>c.onchange=sync);
  raw.oninput=sync;
  fill.onclick=()=>{
    const selected=checks.filter(c=>c.checked).map(c=>Number(c.dataset.bendSelect));
    const invalid=selected.map(i=>guidedBendRangeError(groups[i].bend,raw.valueAsNumber)).find(Boolean);
    if(invalid){error.textContent=invalid;return;}
    error.textContent='';
    apply(selected.flatMap(i=>groups[i].members),raw.value);
    for(const i of selected){
      fields[i].value=raw.value;fields[i].setCustomValidity('');sourceLabel(i,raw.value);
    }
  };
}
