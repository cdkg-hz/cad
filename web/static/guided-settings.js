'use strict';

function guidedSettingGroups(parts,rows,separate=new Set(),patches={}){
  const byId=new Map(parts.map(p=>[p.n,p]));
  const groups=new Map();
  for(const row of rows){
    const p=byId.get(row.part);
    if(!p)continue;
    const key=JSON.stringify([separate.has(row.part)?row.part:p.definition_id||row.part,p.part_name,row.material,
      row.material_editable,row.material_sources,row.material_lock_reason,row.thickness,row.bends,row.operations,
      row.operation_source,row.operations_editable,row.required_operations,row.operation_evidence,patches[row.part]||null]);
    if(!groups.has(key))groups.set(key,{members:[],part:p});
    groups.get(key).members.push(row);
  }
  return [...groups.values()];
}

function guidedSuggestedOperations(row,patch){
  if(row.operations_editable===false || row.operations!=null || patch?.operations!=null)return null;
  const available=(row.operation_evidence||[]).filter(e=>e.status==='confirmed'||e.status==='suggested');
  return available.length?[...new Set([...(row.required_operations||[]),...available.map(e=>e.kind)])].sort():null;
}

async function renderGuidedSettings(job,holder,focusPart){
  function active(){return holder.isConnected && current===job;}
  let data;
  try{data=await api(jobUrl()+'/guided-settings');}catch(err){
    if(active())holder.textContent=err.message;
    return;
  }
  if(!active())return;
  if(data.run!==job.run){holder.textContent='工单版本已更新，请刷新后继续。';return;}
  const storageKey='fold-desk:settings-draft:'+job.id;
  let draft={};
  try{const saved=JSON.parse(localStorage.getItem(storageKey));if(saved?.run===job.run)draft=saved;}catch{}
  const patches=draft.rows||{};
  let evidence=draft.evidence||'';
  const separate=new Set(draft.separate||[]);
  const editableIds=data.rows.filter(r=>r.material_editable!==false).map(r=>r.part);
  const selected=new Set(editableIds.filter(n=>!draft.selected || draft.selected.includes(n)));
  const rowById=new Map(data.rows.map(r=>[r.part,r]));
  let common=draft.common||'';
  let operationsNotice='';
  function remember(){
    try{localStorage.setItem(storageKey,JSON.stringify({run:data.run,rows:patches,evidence,selected:[...selected],separate:[...separate],common}));}catch{}
  }
  function assign(row,key,value,original){
    const patch=patches[row.part]||{};
    if(JSON.stringify(value)===JSON.stringify(original))delete patch[key];
    else patch[key]=value;
    if(Object.keys(patch).length)patches[row.part]=patch;
    else delete patches[row.part];
  }
  function setMaterial(row,value){
    if(row.material_editable===false)return;
    const before=patches[row.part]?.material??row.material;
    if(value!==before && patches[row.part])delete patches[row.part].bends;
    assign(row,'material',value||row.material||undefined,row.material||undefined);
  }
  function bendValue(row,bend){
    const patch=patches[row.part];
    const custom=patch?.bends?.find(b=>guidedSameBend(b,bend));
    if(custom)return custom.ansi_k==null?custom.deduction:guidedAnsiKDeduction(bend,custom.ansi_k);
    return guidedBendDefault(row,bend,patch).deduction??null;
  }
  function setBend(row,bend,raw,k=null){
    const edits=(patches[row.part]?.bends||[]).filter(b=>!guidedSameBend(b,bend));
    const previous=guidedBendDefault(row,bend,patches[row.part]).deduction??null;
    const condition={radius:bend.radius,thickness:bend.thickness,angle:bend.angle??90};
    if(k!=null)edits.push({...condition,ansi_k:k});
    else if(raw!=='' && Number(raw)!==previous)edits.push({...condition,deduction:Number(raw)});
    assign(row,'bends',edits.length?edits:undefined,undefined);
  }
  function operationFields(row){
    const required=row.required_operations||[];
    const chosen=patches[row.part]?.operations??row.operations??(required.length?required:null);
    const details=row.operation_evidence||[];
    const states={confirmed:'已登记',suggested:'建议核对',review:'需复核'};
    const labels=kinds=>[...new Set(kinds)].map(k=>intakeOperations[k]).join('、');
    const summary=Object.entries(states).map(([status,label])=>{
      const kinds=details.filter(e=>e.status===status && (status!=='suggested'||!details.some(d=>d.kind===e.kind&&d.status==='confirmed'))).map(e=>e.kind);
      return kinds.length?`${label} ${labels(kinds)}`:'';
    }).filter(Boolean);
    const unknown=Object.keys(intakeOperations).filter(k=>!chosen?.includes(k)&&!details.some(e=>e.kind===k));
    if(chosen?.length!==0 && unknown.length)summary.push(`${labels(unknown)}缺少工序依据`);
    const fields=`<fieldset class="guide-ops" ${row.operations_editable===false?'disabled':''}><legend>附加工序</legend>
      ${Object.entries(intakeOperations).map(([v,t])=>`<label><input type="checkbox" data-op="${v}" ${chosen?.includes(v)||required.includes(v)?'checked':''} ${required.includes(v)?'disabled':''}>${t}</label>`).join('')}
      <label><input type="checkbox" data-op="none" ${Array.isArray(chosen)&&!chosen.length&&!required.length?'checked':''} ${required.length?'disabled':''}>无附加工序</label>
      <span data-adopt-ops ${guidedSuggestedOperations(row,patches[row.part])?'':'hidden'}><button type="button" class="text-btn">采用本行工序建议</button></span>
      ${required.length && row.operations==null && !patches[row.part]?.operations?'<button type="button" class="text-btn" data-confirm-ops>确认仅有已勾选的工序</button>':''}</fieldset>
      ${row.operation_source?`<p class="sub">本单已选 ${h(row.operations?.length?labels(row.operations):'无附加工序')} · ${h(row.operation_source)}</p>`:''}
      ${details.length?`<details class="sub"><summary>${h(summary.join(' · '))}</summary><ul>${details.map(e=>{
        const targets=(e.targets||[]).filter(t=>/^H\d{3,7}$/.test(t));
        return `<li><strong>${h(`${states[e.status]} · ${intakeOperations[e.kind]}`)}</strong> · ${h(e.source)}。${h(e.detail)}${targets.length?` ${h(targets.slice(0,8).join('、'))}${targets.length>8?' 等':''}`:''}</li>`;
      }).join('')}</ul></details>`:''}`;
    return !details.length && chosen==null
      ?`<details class="guide-bend-part"><summary>添加附加工序（选填）</summary>${fields}</details>`
      :fields;
  }
  function adoptOperations(rows){
    let count=0;
    for(const row of rows){
      const operations=guidedSuggestedOperations(row,patches[row.part]);
      if(!operations)continue;
      assign(row,'operations',operations,undefined);count++;
    }
    if(!count)return;
    operationsNotice=`已在 ${count} 件板件上勾选工序，保存后可逐件核对加工位置和面。`;
    remember();render();
    holder.querySelector('#guideOperationsNotice').focus({preventScroll:true});
  }
  function render(){
    const groups=guidedSettingGroups(job.parts,data.rows,separate,patches);
    holder.innerHTML=`<form id="guideSettingForm"><div class="guide-settings-head"><div><h2>本单板件参数</h2>
      <p class="sub">同一行共用一套参数。缺少依据的项目可留待补填。</p></div>${btn('对照本单清单','intake-bom')}</div>
      <div class="guide-common"><label class="field">共用材料<input id="guideCommonMaterial" list="ruleMaterials" maxlength="100" value="${h(common)}" placeholder="选择或输入材料"></label>
      <button class="btn" type="button" id="guideFillMaterial">填到勾选件（${selected.size}）</button></div>
      <section id="guideBendTable" class="guide-bend-table"></section>
      <span id="guideAdoptOperations" hidden><button class="btn" type="button">采用工序建议</button></span>
      <span id="guideOperationsNotice" class="sub" role="status" tabindex="-1">${h(operationsNotice)}</span>
      <div id="guideGroups">${groups.map((g,i)=>{
        const row=g.members[0],ids=g.members.map(r=>r.part);
        const material=patches[row.part]?.material??row.material??'';
        const sources=(row.material_sources||[]).map(s=>[s.material,s.source].filter(Boolean).join(' · ')).join('；');
        return `<section class="guide-group" data-index-group="${i}"><header><div>
          <h3>${h(guidedName(g.part))} <small>${h(ids.map(n=>'#'+number(n)).join('、'))}</small></h3>
          <span class="sub">${row.thickness!=null?'模型板厚 '+h(row.thickness)+' mm':'板厚待核对'}</span></div>
          <div class="actions"><label class="check"><input type="checkbox" data-common-group ${ids.every(n=>selected.has(n))?'checked':''} ${row.material_editable===false?'disabled':''}>批量填材</label>
          ${row.material_lock_reason?`<button type="button" class="text-btn" data-guide-classic="${row.part}">逐件核对</button>`:''}
          ${ids.length>1?'<button type="button" class="text-btn" data-separate>分别设置</button>':''}</div></header>
          <div class="guide-params"><label class="field">材料<input data-material list="ruleMaterials" maxlength="100" value="${h(material)}" placeholder="待补材料" ${row.material_editable===false?'disabled':''}>
            ${sources?`<small>${h(sources)}</small>`:''}${row.material_lock_reason?`<small>${h(row.material_lock_reason)}</small>`:''}</label>
          ${row.bends.length?`<details class="guide-bend-part"><summary>单独调整本行折弯</summary>${row.bends.map((b,k)=>`<label class="field">${h(b.angle??90)}° · 内 R${h(b.radius)} · 每道扣除 mm
            <input data-bend="${k}" type="number" step="any" value="${h(bendValue(row,b)??'')}" placeholder="待补扣除值" ${b.editable===false?'disabled':''}></label>`).join('')}</details>`:''}</div>
          ${operationFields(row)}</section>`;
      }).join('')||'<p class="sub">本单暂无可集中设置的自制板件。可在逐件工作台核实供货方式。</p>'}</div>
      <label class="field guide-evidence">本次修改依据<input id="guideEvidence" maxlength="400" value="${h(evidence)}" placeholder="工单、材料清单或工艺表"></label>
      <p id="guideSettingsError" class="error" role="alert"></p><div class="guide-footer"><span class="sub">未提交的输入暂存在本机。</span><button type="submit" class="btn primary">保存并展开</button></div></form>`;
    const form=holder.querySelector('form');
    const rowSections=[...holder.querySelectorAll('[data-index-group]')];
    const adoptAll=holder.querySelector('#guideAdoptOperations');
    const adoptAllButton=adoptAll.querySelector('button');
    function updateAdoptButton(){
      const eligible=data.rows.filter(r=>guidedSuggestedOperations(r,patches[r.part])).length;
      adoptAll.hidden=!eligible;
      adoptAllButton.textContent=`采用工序建议（${eligible} 件）`;
    }
    updateAdoptButton();
    adoptAllButton.onclick=()=>adoptOperations(data.rows);
    function drawBends(){
      const conditions=guidedBendGroups(data.rows,patches,(r,b)=>guidedBendDefault(r,b,patches[r.part]));
      renderBendTable(holder.querySelector('#guideBendTable'),conditions,bendValue,(members,raw,k)=>{
        for(const {row,bend} of members)setBend(row,bend,raw,k);
        rowSections.forEach((section,i)=>{
          const row=groups[i].members[0];
          for(const input of section.querySelectorAll('[data-bend]'))input.value=bendValue(row,row.bends[Number(input.dataset.bend)])??'';
        });
        remember();
        if(k!=null){
          const first=conditions.findIndex(g=>g.members.includes(members[0]));
          drawBends();
          holder.querySelector(`[data-bend-group="${first}"]`)?.focus();
        }
      });
    }
    drawBends();
    function fillCount(){holder.querySelector('#guideFillMaterial').textContent='填到勾选件（'+selected.size+'）';}
    holder.querySelector('#guideCommonMaterial').oninput=e=>{common=e.target.value;remember();};
    holder.querySelector('#guideFillMaterial').onclick=()=>{
      if(!common.trim()||!selected.size){holder.querySelector('#guideSettingsError').textContent='请填写共用材料并勾选要应用的板件。';return;}
      for(const n of selected){const row=rowById.get(n);if(row)setMaterial(row,common.trim());}
      remember();render();
    };
    holder.querySelector('#guideEvidence').oninput=e=>{evidence=e.target.value;remember();};
    rowSections.forEach((section,i)=>{
      const group=groups[i],row=group.members[0];
      const check=section.querySelector('[data-common-group]');
      check.indeterminate=!check.checked && group.members.some(r=>selected.has(r.part));
      check.onchange=()=>{
        for(const r of group.members){if(check.checked)selected.add(r.part);else selected.delete(r.part);}
        fillCount();remember();
      };
      const split=section.querySelector('[data-separate]');
      if(split)split.onclick=()=>{group.members.forEach(r=>separate.add(r.part));remember();render();};
      section.querySelector('[data-material]').oninput=e=>{
        for(const r of group.members)setMaterial(r,e.target.value.trim());
        section.querySelectorAll('[data-bend]').forEach(inp=>{
          inp.value=bendValue(row,row.bends[Number(inp.dataset.bend)])??'';
          const source=inp.parentElement.querySelector('small');if(source)source.hidden=(patches[row.part]?.material??row.material)!==row.material;
        });
        remember();
      };
      section.querySelector('[data-material]').onblur=e=>{
        e.target.value=patches[row.part]?.material??row.material??'';
        drawBends();
      };
      section.querySelectorAll('[data-bend]').forEach(inp=>inp.oninput=()=>{
        group.members.forEach(r=>setBend(r,r.bends[Number(inp.dataset.bend)],inp.value));drawBends();remember();
      });
      const ops=[...section.querySelectorAll('[data-op]')];
      const adopt=section.querySelector('[data-adopt-ops]');
      adopt.querySelector('button').onclick=()=>adoptOperations(group.members);
      const confirmOps=section.querySelector('[data-confirm-ops]');
      if(confirmOps)confirmOps.onclick=()=>{
        const values=ops.filter(o=>o.checked && o.dataset.op!=='none').map(o=>o.dataset.op).sort();
        group.members.forEach(r=>assign(r,'operations',values,undefined));
        remember();render();
      };
      for(const el of ops)el.onchange=()=>{
        if(el.checked && el.dataset.op==='none')ops.forEach(o=>{if(o!==el)o.checked=false;});
        else if(el.checked)ops.find(o=>o.dataset.op==='none').checked=false;
        const values=ops.filter(o=>o.checked && o.dataset.op!=='none').map(o=>o.dataset.op).sort();
        // An unanswered row stays unanswered until an operation or "none" is explicitly selected.
        const answered=ops.some(o=>o.checked);
        for(const r of group.members){
          if(answered)assign(r,'operations',values,r.operations==null?undefined:[...r.operations].sort());
          else assign(r,'operations',undefined,undefined);
        }
        if(!answered)for(const o of ops)o.checked=o.dataset.op==='none'?row.operations?.length===0:!!row.operations?.includes(o.dataset.op);
        adopt.hidden=!guidedSuggestedOperations(row,patches[row.part]);
        updateAdoptButton();
        remember();
      };
    });
    form.onsubmit=async e=>{
      e.preventDefault();
      const error=form.querySelector('#guideSettingsError');
      const rows=Object.entries(patches).map(([id,patch])=>({part:Number(id),...patch}));
      if(rows.length && !evidence.trim()){
        error.textContent='请填写本次修改依据。';form.querySelector('#guideEvidence').focus();return;
      }
      const missing=rows.find(r=>r.bends?.length && !(r.material||rowById.get(r.part)?.material));
      if(missing){error.textContent='请先为 #'+number(missing.part)+' 填材料，或清空该件扣除值后暂存其他项目。';return;}
      const submit=form.querySelector('[type=submit]');
      submit.disabled=true;error.textContent='';
      try{
        await post(jobUrl()+'/guided-settings',{run:data.run,rows,evidence:evidence.trim()});
        if(!active())return;
        try{localStorage.removeItem(storageKey);}catch{}
        guidedOrder.step=3;guidedOrder.settingsPart=null;guidedSaveProgress();await refresh();
      }catch(err){error.textContent=err.message;}
      finally{submit.disabled=false;}
    };
    if(focusPart){
      const index=groups.findIndex(g=>g.members.some(r=>r.part===focusPart));
      const section=rowSections[index];
      const material=section?.querySelector('[data-material]');
      const conditions=guidedBendGroups(data.rows,patches,(r,b)=>guidedBendDefault(r,b,patches[r.part]));
      const missing=conditions.findIndex(g=>g.members.some(m=>m.row.part===focusPart && bendValue(m.row,m.bend)==null));
      const field=material && !material.disabled && !material.value?material:holder.querySelector(`[data-bend-group="${missing}"]:not(:disabled)`);
      field?.focus();(field||section)?.scrollIntoView({block:'nearest'});focusPart=null;
    }
  }
  render();
}
