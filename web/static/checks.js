'use strict';

const checkKinds={hole:'压铆底孔',mark:'定位打标线',punch:'数冲工位',cut_open:'独立激光割线',interference:'折后装配干涉待处理',manual:'人工核对'};

function checkStatus(row,signed){
  if(row.state==='blocked') return '有差异';
  if(signed) return '已核准';
  return row.state==='manual'?'待人工核对':'实测相符';
}

function checkResults(part){
  if(!part.checks?.length) return '';
  return `<section class="work-checks"><h3>工单工艺核对</h3>${part.checks.map(c=>`<div class="check-result ${c.state}">
    <div><strong>${h(c.requirement.label)}</strong><span>${checkStatus(c,part.signed)}</span></div>
    <p>${h(c.state==='manual'&&part.signed?'师傅已按依据核对。':c.message)}</p><small>依据　${h(c.requirement.source)}</small>
    ${c.differences?.length?`<details><summary>差异明细（${c.differences.length} 处）</summary><ul>${c.differences.map(d=>`<li>${h(d)}</li>`).join('')}</ul></details>`:''}</div>`).join('')}</section>`;
}

function confirmationFields(part){
  if(!part.checks?.length) return '';
  return part.checks.map(c=>`<label class="check check-confirm"><input type="checkbox" data-confirm="${h(c.id)}" required><span><b>${h(c.requirement.label)}</b><br>${h(c.state==='manual'?c.requirement.source:c.message+' 已按依据核对位置与用途。')}</span></label>`).join('');
}

function checkEditorRow(item={},available=checkKinds,features=[]){
  const kind=item.kind||Object.keys(available)[0];
  const sizes=[...new Set(features.map(f=>f.original_diameter??f.diameter))].sort((a,b)=>a-b);
  return `<div class="requirement-row">
    <div class="studio-fields"><label class="field">核对类别<select data-r="kind">${options(available,kind)}</select></label>
    <label class="field">要求名称<input data-r="label" maxlength="140" value="${h(item.label)}" required placeholder="例如 内侧焊接定位"></label></div>
    <label class="field">依据（工单、图号及版次，或五金规格）<input data-r="source" maxlength="400" value="${h(item.source)}" required></label>
    <div data-show="hole mark punch cut_open" class="studio-fields"><label class="field">每件要求数量<input data-r="count" type="number" min="0" max="100000" step="1" value="${h(item.count??'')}" required></label>
    <label class="field" data-show="hole">目标孔径 mm<input data-r="diameter" type="number" min="0.001" step="any" value="${h(item.diameter??'')}" required></label></div>
    <label class="field" data-show="hole">限定孔号（选填，空格分隔）<input data-r="hole_ids" value="${h((item.hole_ids||[]).join(' '))}" placeholder="H001 H002"><small>留空时统计全图可识别的同径圆孔。</small></label>
    ${sizes.length?`<label class="field" data-show="hole">按原孔径填入候选孔号<select data-r="group"><option value="">请选择，再按工单核实孔位</option>${sizes.map(d=>`<option value="${h(d)}">Ø${h(d)} mm</option>`).join('')}</select></label>`:''}
    <label class="field" data-show="mark punch cut_open">目标端点 mm（选填，每行 X1,Y1,X2,Y2）<textarea data-r="segments" rows="3">${h((item.segments||[]).map(s=>s.join(', ')).join('\n'))}</textarea><small>按展开图坐标填写。只填数量时，位置由师傅核对。</small></label>
    <label class="field" data-show="mark punch">目标圆弧（选填，每行圆心 X,Y、半径 mm、起角°、终角°）<textarea data-r="arcs" rows="3">${h((item.arcs||[]).map(a=>a.join(', ')).join('\n'))}</textarea><small>从起角逆时针画到终角。</small></label>
    <button type="button" data-check-remove class="text-btn">移除此项</button></div>`;
}

const acceptanceFields = [
  ['drawing','图号或图纸依据'], ['drawing_revision','图纸版次'], ['material','图纸材料'],
  ['short_side_mm','短边目标 (mm)'], ['long_side_mm','长边目标 (mm)'], ['size_tolerance_mm','长短边允许偏差 ± (mm)'],
  ['thickness_mm','板厚目标 (mm)'], ['thickness_tolerance_mm','板厚允许偏差 ± (mm)'],
  ['process_source','适用工艺卡及版次'], ['machine','设备'], ['tooling','刀具或模具']
];

function acceptanceForm(part){
  if(part.classification !== 'make') return '';
  const spec = part.acceptance;
  const fields = acceptanceFields.map(([key, label]) => `<label class="field">${label}
    <input data-acceptance="${key}" ${key.endsWith('_mm')?'type="number" min="0" step="any"':'maxlength="400"'} value="${h(spec?.[key] ?? '')}"></label>`).join('');
  return `<fieldset><legend>加工图验收依据</legend>
    <label><input type="checkbox" id="useAcceptance" ${spec?'checked':''}> 已取得本件图纸、公差及工艺卡</label>
    <div id="acceptanceFields" class="studio-fields" ${spec?'':'hidden'}>${fields}</div></fieldset>`;
}

function openCheckEditor(part){
  const kinds=part.classification==='buy'?{manual:checkKinds.manual}:checkKinds;
  const items=(part.checks||[]).map(c=>c.requirement);
  const features=part.hole_features||[];
  const body=`<p class="sub">${h(part.part_name)} · 按每件工单录入目标值，保存后与切割 DXF 核对。</p>
    <div id="requirementRows">${items.map(r=>checkEditorRow(r,kinds,features)).join('')}</div>
    <button type="button" id="addRequirement" class="btn">添加核对项</button>${acceptanceForm(part)}`;
  modal('本件工艺要求',body,'保存工艺要求',async()=>{
    const rows=[...document.querySelectorAll('.requirement-row')].map(row=>{
      const val=k=>row.querySelector('[data-r="'+k+'"]').value.trim();
      const kind=val('kind');
      const item={kind,label:val('label'),source:val('source')};
      if(kind!=='manual'&&kind!=='interference') item.count=Number(val('count'));
      if(kind==='hole'){
        item.diameter=Number(val('diameter'));item.hole_ids=val('hole_ids').split(/[\s,，]+/).filter(Boolean).map(s=>s.toUpperCase());
      }
      if(kind==='mark'||kind==='punch'||kind==='cut_open'){
        const geometryRows=(key,size,message)=>val(key).split(/\r?\n/).filter(s=>s.trim()).map(line=>{
          const points=line.trim().split(/[\s,，]+/).map(Number);
          if(points.length!==size||!points.every(Number.isFinite)) throw new Error(message);
          return points;
        });
        item.segments=geometryRows('segments',4,'每行目标端点须填写四个毫米坐标。');
        if(kind!=='cut_open') item.arcs=geometryRows('arcs',5,'每行目标圆弧须填写圆心、半径和起止角。');
      }
      return item;
    });
    const payload = {run:current.run, part:part.n, requirements:rows};
    if(part.classification === 'make'){
      payload.acceptance = $('#useAcceptance').checked ? Object.fromEntries(
        [...document.querySelectorAll('[data-acceptance]')].map(input =>
          [input.dataset.acceptance, input.type === 'number' ? input.valueAsNumber : input.value.trim()])) : null;
    }
    await post(jobUrl()+'/requirements',payload);
    await refresh();
  });
  const holder=$('#requirementRows');
  const useAcceptance=$('#useAcceptance');
  if(useAcceptance){
    const syncAcceptance=()=>{
      $('#acceptanceFields').hidden=!useAcceptance.checked;
      for(const input of document.querySelectorAll('[data-acceptance]')){
        input.disabled=!useAcceptance.checked;
        input.required=useAcceptance.checked;
      }
    };
    useAcceptance.onchange=syncAcceptance;
    syncAcceptance();
  }
  function sync(row){
    const kind=row.querySelector('[data-r="kind"]').value;
    row.querySelectorAll('[data-show]').forEach(el=>{
      el.hidden=!el.dataset.show.split(' ').includes(kind);
    });
    row.querySelectorAll('[data-r]').forEach(input=>input.disabled=!!input.closest('[hidden]'));
  }
  holder.querySelectorAll('.requirement-row').forEach(sync);
  holder.onchange=e=>{
    const row=e.target.closest('.requirement-row');
    if(e.target.dataset.r==='kind')sync(row);
    if(e.target.dataset.r==='group' && e.target.value){
      row.querySelector('[data-r="hole_ids"]').value=features.filter(f=>(f.original_diameter??f.diameter)===Number(e.target.value)).map(f=>f.id).join(' ');
    }
  };
  holder.onclick=e=>{if(e.target.closest('[data-check-remove]'))e.target.closest('.requirement-row').remove();};
  $('#addRequirement').onclick=()=>{
    holder.insertAdjacentHTML('beforeend',checkEditorRow({},kinds,features));sync(holder.lastElementChild);
    holder.lastElementChild.querySelector('[data-r="kind"]').focus();
  };
}

