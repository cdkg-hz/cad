'use strict';

window.BrakeClearance = (() => {
  const equipmentLabels = {machine:'机床', punch:'上模', die:'下模'};
  const phases = {load:'送入', form:'折弯下行', retract:'退刀', unload:'取出'};
  const poses = ['送入前', '开折', '下死点', '退刀后', '取出后'];
  const statuses = {clear:'本截面有可证间隙', collision:'发现实体相交', unverified:'待核验'};
  const poseFields = [['x_mm','板料 X'], ['y_mm','板料 Y'], ['rotation_deg','基准侧角度（°）'], ['ram_y_mm','滑块 Y']];
  const rectFields = [['left','最小 X'], ['bottom','最小 Y'], ['right','最大 X'], ['top','最大 Y']];
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = field => Number.isFinite(field?.valueAsNumber) ? field.valueAsNumber : null;
  const text = field => field?.value.trim() ?? '';
  const numberInput = (key, label, value, extra = '') => `<label class="field">${label}<input type="number" data-bc-key="${key}" step="any" value="${esc(value)}" ${extra}></label>`;
  const textInput = (key, label, value, extra = '') => `<label class="field">${label}<input type="text" data-bc-key="${key}" maxlength="500" value="${esc(value)}" ${extra}></label>`;
  const options = (values, selected) => values.map(([value,label]) => `<option value="${value}" ${value===selected?'selected':''}>${label}</option>`).join('');
  const button = (action, label, cls='btn') => `<button type="button" class="${cls}" data-bc-action="${action}">${label}</button>`;
  const css = `<style>
    .brake-clearance {min-width:0;display:grid;gap:.8rem}
    .brake-clearance :is(h3,p,ol,ul){margin:0}
    .brake-clearance .bc-card {border:1px solid var(--line,#ccd5de);border-radius:8px;padding:.7rem;min-width:0;margin:0}
    .brake-clearance .bc-card > summary {cursor:pointer;font-weight:600}
    .brake-clearance .bc-card > summary + * {margin-top:.7rem}
    .brake-clearance .bc-stack {display:grid;gap:.65rem;min-width:0}
    .brake-clearance .bc-fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,9rem),1fr));gap:.65rem;min-width:0}
    .brake-clearance :is(input,select) {width:100%;min-width:0}
    .brake-clearance .bc-vertices {display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:.55rem}
    .brake-clearance .bc-vertex {display:grid;grid-template-columns:1fr 1fr auto;align-items:end;gap:.35rem}
    .brake-clearance .bc-actions {display:flex;gap:.5rem;align-items:center;flex-wrap:wrap}
    .brake-clearance .bc-list {display:grid;gap:.45rem;padding-left:1.3rem;overflow-wrap:anywhere}
    .brake-clearance .bc-result {display:grid;gap:.55rem;overflow-wrap:anywhere}
  </style>`;

  function vertexRow(point = []) {
    return `<div class="bc-vertex" data-bc-vertex>${numberInput('x','顶点 X',point[0])}
      ${numberInput('y','顶点 Y',point[1])}${button('remove-vertex','移除','text-btn')}</div>`;
  }

  function profileRow(equipment, profile = {}) {
    const format = profile.format === 'rect' || !profile.polygon ? 'rect' : 'points';
    const points = profile.polygon || [];
    const xs = points.map(point => point[0]);
    const ys = points.map(point => point[1]);
    const bounds = points.length ? [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] : [];
    const rect = profile.format === 'rect' && profile.bounds ? profile.bounds : bounds;
    const vertices = points.length ? points : [[], [], []];
    return `<fieldset class="bc-card bc-stack" data-bc-profile>
      <legend>占位截面</legend>
      <div class="bc-fields">
        ${textInput('name','障碍名称',profile.name)}
        ${equipment==='machine'?`<label class="field">运动方式<select data-bc-key="motion">${options([['','请选择'],['fixed','固定在床身'],['ram','随滑块升降']],profile.motion)}</select></label>`:''}
        <label class="field">几何性质<select data-bc-key="kind">${options([['envelope','保守占位包络'],['solid','实际实心截面']],profile.kind)}</select></label>
        <label class="field">录入方式<select data-bc-key="format">${options([['rect','矩形四边坐标'],['points','轮廓顶点']],format)}</select></label>
      </div>
      <div data-bc-format="rect" ${format==='rect'?'':'hidden'}><div class="bc-fields">${rectFields.map(([key,label],i)=>numberInput(key,label,rect[i])).join('')}</div></div>
      <div data-bc-format="points" ${format==='points'?'':'hidden'}>
        <div class="bc-stack"><p class="hint">按轮廓顺时针或逆时针录入，末点自动连回首点。</p>
          <div class="bc-vertices" data-bc-vertices>${vertices.map(vertexRow).join('')}</div>
          <div class="bc-actions">${button('add-vertex','添加顶点')}</div></div>
      </div>
      <div class="bc-actions">${button('remove-profile','移除此截面','text-btn')}</div>
    </fieldset>`;
  }

  function equipmentGroup(equipment, label, row, equipmentId) {
    const profiles = row?.profiles?.length ? row.profiles : [{}];
    return `<details class="bc-card" data-bc-equipment="${equipment}">
      <summary>${label}截面${equipmentId?` · ${esc(equipmentId)}`:''}</summary>
      <div class="bc-stack">
        <div class="bc-fields">
          ${textInput('id','编号或型号',equipmentId||row?.id,equipmentId?'readonly':'')}
          ${textInput('source','图纸版次或实测记录',row?.source)}
        </div>
        <div class="bc-stack" data-bc-profiles>${profiles.map(profile=>profileRow(equipment,profile)).join('')}</div>
        <div class="bc-actions">${button('add-profile','添加占位截面')}</div>
      </div>
    </details>`;
  }

  function stepGroup(bend, index, previous) {
    const side = bend.moving_side === 'left' ? '左侧活动' : bend.moving_side === 'right' ? '右侧活动' : '活动侧待选';
    const flip = bend.flip === true ? '翻面' : bend.flip === false ? '原面' : '翻面待选';
    const sameSetup = previous?.flip === bend.flip && previous?.moving_side === bend.moving_side;
    const row = sameSetup ? previous : null;
    return `<details class="bc-card" data-bc-step="${index}">
      <summary>第 ${index+1} 道 · ${esc(bend.id)} · ${esc(bend.angle)}° · ${side} · ${flip}</summary>
      <div class="bc-stack">${textInput('source','装夹与行程依据',row?.source)}
        ${poses.map((label,i)=>`<fieldset class="bc-card bc-stack" data-bc-pose>
          <legend>${label}</legend><div class="bc-fields">${poseFields.map(([key,name])=>numberInput(key,name,row?.poses?.[i]?.[key])).join('')}</div>
          ${i?`<div class="bc-actions">${button('copy-pose','沿用前一位置','text-btn')}</div>`:''}
        </fieldset>`).join('')}
      </div>
    </details>`;
  }

  function readProfile(profile, equipment) {
    const field = key => profile.querySelector(`[data-bc-key="${key}"]`);
    const format = text(field('format'));
    const bounds = rectFields.map(([key])=>num(field(key)));
    const [left,bottom,right,top] = bounds;
    const validRect = bounds.every(value=>value!==null) && left<right && bottom<top;
    const polygon = format==='rect'
      ? validRect ? [[left,bottom],[right,bottom],[right,top],[left,top]] : []
      : [...profile.querySelectorAll('[data-bc-vertex]')].map(vertex=>['x','y'].map(key=>num(vertex.querySelector(`[data-bc-key="${key}"]`))));
    return {name:text(field('name')), motion:equipment==='machine'?text(field('motion')):equipment==='punch'?'ram':'fixed',
      kind:text(field('kind')), format, ...(format==='rect'?{bounds}:{}), polygon};
  }

  function renderIssue(issue) {
    const coordinates = issue.xy_mm ? ` · X ${esc(issue.xy_mm[0])}，Y ${esc(issue.xy_mm[1])} mm` : '';
    const pose = issue.phase && issue.angle_deg!==undefined ? ` · ${esc(phases[issue.phase])} · 折到 ${esc(issue.angle_deg)}° · 滑块 Y ${esc(issue.ram_y_mm)} mm` : '';
    const obstacle = issue.obstacle ? ` · ${esc(equipmentLabels[issue.equipment] || '工件')} ${esc(issue.obstacle)}` : '';
    return `<li><strong>${esc(statuses[issue.status] || '待核验')}</strong>${obstacle}${coordinates}${pose}<br>${esc(issue.message)}</li>`;
  }

  function resultHtml(result) {
    const issues = (result.issues || []).filter(issue=>!issue.step);
    const sections = (result.steps || []).map(step=>`<details class="bc-card" ${step.status==='collision'?'open':''}>
      <summary>第 ${esc(step.step)} 道 · ${esc(step.bend_id)} · ${esc(statuses[step.status])}</summary>
      ${step.source ? `<p class="meta">行程依据 ${esc(step.source)}</p>` : ''}
      ${step.issues?.length ? `<ul class="bc-list">${step.issues.map(renderIssue).join('')}</ul>` : ''}
    </details>`).join('');
    return `<strong>${esc(statuses[result.status] || '待核验')} · ${esc(result.summary)}</strong>
      <p class="hint">${esc(result.scope)}</p>
      ${result.section ? `<p class="meta">当前下料图截面展开宽 ${esc(result.section.width_mm)} mm · 轴向长 ${esc(result.section.axial_length_mm)} mm · 板厚 ${esc(result.section.thickness_mm)} mm</p>` : ''}
      ${issues.length ? `<ul class="bc-list">${issues.map(renderIssue).join('')}</ul>` : ''}${sections}`;
  }

  function mount(container, {bends=[], thicknessMm, initialSpec={}, initialResult, equipmentIds={}, catalog={}, onChange, onCheck}={}) {
    initialSpec ||= {};
    const oldSteps = new Map((initialSpec.steps || []).map(row=>[row.id,row]));
    const root = document.createElement('section');
    root.className = 'brake-clearance';
    root.innerHTML = `${css}<h3>折弯机截面干涉</h3>
      <p class="hint">用同一工位截面坐标录入，X 向右、Y 向上，单位为毫米。随滑块运动的轮廓按滑块 Y 为 0 时的位置填。</p>
      <div class="bc-fields">${textInput('source','工位覆盖与轨迹误差依据',initialSpec.source)}
        ${numberInput('position_error_mm','最大位置误差（mm）',initialSpec.position_error_mm,'min="0" max="100"')}</div>
      <p class="hint">位置误差须覆盖截面尺寸、定位和阶段间轨迹近似。工件截面直接取当前下料图、折位及板厚${Number.isFinite(thicknessMm)?` ${esc(thicknessMm)} mm`:''}。</p>
      ${Object.entries(equipmentLabels).map(([key,label])=>{
        const id=equipmentIds[key];
        const saved=initialSpec[key];
        const catalogRow=catalog[key];
        const matching=(!id || saved?.id===id)?saved:null;
        return equipmentGroup(key,label,matching || (catalogRow?.id===id&&catalogRow?.profiles?.length?catalogRow:null),id);
      }).join('')}
      <p class="hint">逐道填固定侧与弯曲区的切点 X、Y 及其逆时针角度。以展开截面从左到右的切线方向为 0°，翻面沿截面 X 轴，五个位置之间按直线和等角度变化计算。</p>
      ${bends.map((bend,i)=>stepGroup(bend,i,oldSteps.get(bend.id))).join('')}
      <div class="bc-actions">${onCheck?button('check','检查截面干涉','btn primary'):''}</div>
      <div class="bc-result" role="status" aria-live="polite" hidden data-bc-result></div>`;
    container.replaceChildren(root);
    const resultPanel = root.querySelector('[data-bc-result]');
    const checkButton = root.querySelector('[data-bc-action="check"]');
    let epoch=0;

    function getSpec() {
      const field = key=>root.querySelector(`[data-bc-key="${key}"]`);
      const equipment = Object.fromEntries(Object.keys(equipmentLabels).map(key=>{
        const section=root.querySelector(`[data-bc-equipment="${key}"]`);
        return [key,{id:text(section.querySelector('[data-bc-key="id"]')), source:text(section.querySelector('[data-bc-key="source"]')),
          profiles:[...section.querySelectorAll('[data-bc-profile]')].map(profile=>readProfile(profile,key))}];
      }));
      const steps = [...root.querySelectorAll('[data-bc-step]')].map((section,i)=>({
        id:bends[i].id, flip:bends[i].flip ?? null, moving_side:bends[i].moving_side ?? '',
        source:text(section.querySelector('[data-bc-key="source"]')),
        poses:[...section.querySelectorAll('[data-bc-pose]')].map(pose=>Object.fromEntries(poseFields.map(([key])=>[key,num(pose.querySelector(`[data-bc-key="${key}"]`))])))
      }));
      return {source:text(field('source')),position_error_mm:num(field('position_error_mm')),...equipment,steps};
    }

    function renderResult(result) {
      resultPanel.hidden = !result;
      resultPanel.innerHTML = result ? resultHtml(result) : '';
    }

    function changed() {
      epoch++;
      renderResult(null);
      onChange?.(getSpec());
    }

    root.addEventListener('input', event=>{
      if (!event.target.matches('[data-bc-key]')) return;
      if (event.target.dataset.bcKey==='format') {
        for (const node of event.target.closest('[data-bc-profile]').querySelectorAll('[data-bc-format]')) {
          node.hidden = node.dataset.bcFormat !== event.target.value;
        }
      }
      changed();
    });

    root.addEventListener('click', async event=>{
      const action=event.target.closest('[data-bc-action]');
      if (!action) return;
      const profile=action.closest('[data-bc-profile]');
      const equipment=action.closest('[data-bc-equipment]');
      switch (action.dataset.bcAction) {
        case 'add-profile': {
          const list=equipment.querySelector('[data-bc-profiles]');
          if (list.childElementCount>=12) return;
          list.insertAdjacentHTML('beforeend',profileRow(equipment.dataset.bcEquipment));
          list.lastElementChild.querySelector('input').focus();
          break;
        }
        case 'remove-profile':
          profile.remove();
          equipment.querySelector('[data-bc-action="add-profile"]').focus();
          break;
        case 'add-vertex': {
          const list=profile.querySelector('[data-bc-vertices]');
          if (list.childElementCount>=160) return;
          list.insertAdjacentHTML('beforeend',vertexRow());
          list.lastElementChild.querySelector('input').focus();
          break;
        }
        case 'remove-vertex':
          action.closest('[data-bc-vertex]').remove();
          profile.querySelector('[data-bc-action="add-vertex"]').focus();
          break;
        case 'copy-pose': {
          const fieldset=action.closest('[data-bc-pose]');
          for (const [key] of poseFields) {
            const selector=`[data-bc-key="${key}"]`;
            fieldset.querySelector(selector).value=fieldset.previousElementSibling.querySelector(selector).value;
          }
          fieldset.querySelector('input').focus();
          break;
        }
        case 'check': {
          const checking=++epoch;
          const progress='正在检查各阶段的截面间隙…';
          checkButton.disabled=true;
          resultPanel.hidden=false;
          resultPanel.textContent=progress;
          try {
            const result=await onCheck(getSpec());
            if (root.isConnected && checking===epoch) {
              if (result) renderResult(result.brake || result);
              else if (resultPanel.textContent===progress) renderResult(null);
            }
          } catch (error) {
            if (root.isConnected && checking===epoch) {
              resultPanel.hidden=false;
              resultPanel.textContent=error.message || '截面检查未完成。';
            }
          } finally {
            checkButton.disabled=false;
          }
          return;
        }
        default: return;
      }
      changed();
    });
    renderResult(initialResult);
    return {getSpec,renderResult};
  }

  return {mount};
})();
