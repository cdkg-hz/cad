'use strict';

function reviewPath(points){
  return points.length?'M'+points.map(([x,y])=>`${x} ${-y}`).join('L'):'';
}

function reviewFeatures(part){
  const witnesses=part.review_features||{};
  return [
    ...(witnesses.faces||[]).map(row=>({...row,key:`face:${row.face}`,kind:'face',label:`面 Face${row.face}`})),
    ...(witnesses.edges||[]).map(row=>({...row,key:`edge:${row.id}`,kind:'edge',label:`边 ${row.id}`})),
    ...(witnesses.bends||[]).filter(row=>part.bends?.[row.line]?.points?.length).map(row=>({
      ...row,key:`bend:${row.line}`,kind:'bend',label:`折位 ${row.line+1}`,
      flat:part.bends[row.line].points
    })),
    ...(part.hole_features||[]).filter(row=>row.world_center&&row.world_axis).map(row=>({
      flat:row,key:`hole:${row.id}`,kind:'hole',label:`孔 ${row.id} · Ø${row.diameter} mm`,
      center:row.world_center,world:reviewCircle(row)
    }))
  ];
}

function reviewCircle(hole){
  const [a,b,c]=hole.world_axis;
  const first=Math.abs(a)<.8?[0,c,-b]:[-c,0,a];
  const length=Math.hypot(...first);
  const u=first.map(value=>value/length);
  const v=[b*u[2]-c*u[1],c*u[0]-a*u[2],a*u[1]-b*u[0]];
  const radius=(hole.original_diameter??hole.diameter)/2;
  return Array.from({length:33},(_,i)=>{
    const angle=i*Math.PI/16;
    return hole.world_center.map((value,j)=>value+radius*(u[j]*Math.cos(angle)+v[j]*Math.sin(angle)));
  });
}

function reviewFlat(part, features){
  const base=intakeFlat(part,'flat',null).image;
  const outline=part.preview.map(r=>reviewPath(r)+'Z').join('');
  const marks=features.map(f=>{
    const attributes=`class="review-feature review-feature-${f.kind}" data-feature="${h(f.key)}" aria-label="${h(f.label)}"`;
    if(f.kind==='hole')return `<circle ${attributes} cx="${h(f.flat.x)}" cy="${h(-f.flat.y)}" r="${h(f.flat.diameter/2)}"/>`;
    const path=f.kind==='face'?f.flat.map(r=>reviewPath(r)+'Z').join(''):reviewPath(f.flat);
    return `<path ${attributes} d="${h(path)}"/>`;
  }).join('');
  return base.replace('<svg ','<svg id="intakeLinkedFlat" ').replace('</svg>',
    `<defs><clipPath id="reviewFlatOutline"><path d="${h(outline)}" clip-rule="evenodd"/></clipPath></defs><g>${marks}</g></svg>`);
}

function reviewFeaturePicker(features, selected){
  if(!features.length)return '<p class="intake-path">本版未记录可联动定位的特征。可直接核对两张图。</p>';
  const choices=Object.fromEntries([['','点击图面或选择特征'],...features.map(f=>[f.key,f.label])]);
  return `<label class="intake-view-select review-feature-control">定位特征 <select id="intakeReviewFeature">${options(choices,selected)}</select></label>
    <span id="intakeReviewSelection" class="intake-path" aria-live="polite"></span>`;
}

function wireReviewFeatures(canvas, features){
  const picker=$('#intakeReviewFeature'), flat=$('#intakeLinkedFlat'), status=$('#intakeReviewSelection');
  let controller;
  function highlight(key, sourceFace=null){
    const feature=features.find(row=>row.key===key);
    const selected=feature?.key||'';
    intakeState.reviewFeature=selected;
    if(picker)picker.value=selected;
    flat?.querySelectorAll('[data-feature]').forEach(el=>el.classList.toggle('is-active',el.dataset.feature===selected));
    canvas.dataset.feature=selected;
    if(status)status.textContent=feature?.label||(sourceFace?`Face${sourceFace} 在本版没有展开对应。`:'');
    controller?.highlight(feature||(sourceFace?{face:sourceFace}:null));
    return feature;
  }
  if(picker)picker.onchange=()=>highlight(picker.value);
  if(flat)flat.onclick=e=>{const target=e.target.closest('[data-feature]');if(target)highlight(target.dataset.feature);};
  return {
    pickLabel:'，点击面或折弯可联动查看',
    feature:highlight(intakeState.reviewFeature),
    pick(face){
      const selected=features.find(row=>row.key===intakeState.reviewFeature&&row.face===face)||
        features.find(row=>row.face===face);
      highlight(selected?.key,face);
    },
    ready(instance){controller=instance;highlight(intakeState.reviewFeature);}
  };
}

function reviewValidation(part){
  if(part.failure_code)return '展开失败';
  if(part.check_blockers||part.dxf_validation_problem||part.acceptance_result?.failures?.length)return '检查有差异';
  if(part.quality_level==='A')return '验收通过';
  if(part.dxf_validation?.passed)return 'DXF 复读通过';
  return '待验证';
}

function reviewDelivery(part){
  if(part.classification==='buy'||part.classification==='outsource')return part.signed?'交付已核准':'交付待核准';
  if(part.quality_level==='C')return '禁止交付';
  if(part.quality_level==='A'&&!current.stale)return '允许交付';
  return '交付待核';
}

function reviewDiagnostics(part,showChecks=true){
  const diagnosis=part.thickness_evidence;
  const evidence=part.geometry_evidence;
  const coverage=part.unfold_failure;
  const measured=part.dxf_validation?.measured;
  const records=part.review_records||[];
  const failures=part.dxf_validation?.failures||[];
  const run=encodeURIComponent(current.run);
  const next={
    MISSING_BEND_RULE:'按本件材料、板厚与内半径核对工艺表，录入适用的折弯扣除后重算。',
    UNFOLD_COVERAGE:'检查回折、成形及未覆盖的板面。确认原件和工艺后再出切割图。',
    EDIT_GEOMETRY:'检查编辑的坐标、板坯及工艺依据，修正后重算。',
    KERNEL_GEOMETRY:'检查源 STEP 是否完整，重导或重新计算后再复核。',
    GEOMETRY_REVIEW:'核对原件的板面、边界与折弯结构，再选择适用的展开方式。'
  }[part.failure_code]||(part.dxf_validation_problem?'核对轮廓、孔和工序图层，修正对应零件后重算。':'');
  return `<details class="review-diagnostics"><summary>几何诊断与验证明细 · ${reviewValidation(part)}</summary>
    ${next?`<p>零件 #${h(number(part.n))} 的展开与切割图需复核。 ${h(next)}</p>`:''}
    <dl>
      ${part.failure_code?`<div><dt>错误码</dt><dd><code>${h(part.failure_code)}</code></dd></div>`:''}
      ${part.occurrence_key?`<div><dt>STEP 装配位置 ID</dt><dd><code>${h(part.occurrence_key)}</code></dd></div>`:''}
      ${diagnosis?`<div><dt>测厚基准</dt><dd>${h(diagnosis.face_indices_1based?.map(i=>'Face'+i).join(' / '))} · 间距 ${h(diagnosis.plane_distance_mm?.toFixed(4))} mm</dd></div>`:''}
      ${evidence?.face_types?`<div><dt>面类型</dt><dd>${h(Object.entries(evidence.face_types).map(([kind,count])=>`${kind} × ${count}`).join('、'))}</dd></div>`:''}
      ${evidence?.edge_types?`<div><dt>边类型</dt><dd>${h(Object.entries(evidence.edge_types).map(([kind,count])=>`${kind} × ${count}`).join('、'))}</dd></div>`:''}
      ${coverage?`<div><dt>体积覆盖</dt><dd>${h(coverage.covered_volume_mm3.toFixed(2))} / ${h(coverage.source_volume_mm3.toFixed(2))} mm³ · 允许差 ${h(coverage.allowed_error_mm3.toFixed(4))} mm³</dd></div>`:''}
      ${measured?.size_mm?`<div><dt>切割 DXF 实测</dt><dd>${h(measured.size_mm.map(value=>Number(value.toFixed(3))).join(' × '))} mm · ${h(measured.outer_loops)} 个外环 · ${h(measured.inner_loops)} 个内环</dd></div>`:''}
    </dl>
    ${failures.length?`<ul>${failures.map(f=>`<li>${h(f.message)} <code>${h(f.code)}</code></li>`).join('')}</ul>`:''}
    ${part.acceptance_result?.failures?.length?`<ul>${part.acceptance_result.failures.map(f=>`<li>${h(f)}</li>`).join('')}</ul>`:''}
    <div class="actions"><a class="link" href="${jobUrl()}/quality-report?run=${run}">下载数字检查报告</a>
    ${part.failure_code?`<a class="link" href="${jobUrl()}/review-log?run=${run}">下载内核运行日志（worker.log）</a>`:''}</div>
    ${showChecks?checkResults(part):''}
    ${records.length?`<h3>审核记录</h3><ul>${records.map(row=>`<li>${h(row.recorded_at)} · ${h(row.reviewer)} · ${row.result==='approved'?'核准':'退回'} · ${h(row.note||row.basis)}</li>`).join('')}</ul>`:''}</details>`;
}

function reviewSource(job){
  const units=job.source_units,source=job.source_inventory;
  if(!source||!units)return '';
  const names={millimetre:'毫米',inch:'英寸',metre:'米',centimetre:'厘米'};
  const declared=(units.declared_units||[]).map(unit=>names[unit.toLowerCase()]||unit).join('、');
  return `<details class="intake-notes review-source"><summary>STEP 解析结果</summary>
    <dl><div><dt>文件</dt><dd>${h(job.filename)}</dd></div>
    <div><dt>源长度单位</dt><dd>${h(declared||'待核对')}${units.reason?' · '+h(units.reason):''}</dd></div>
    ${job.source_bounds_mm?`<div><dt>实体包围盒</dt><dd>${h(job.source_bounds_mm.join(' × '))} mm</dd></div>`:''}
    <div><dt>实体数</dt><dd>${h(job.solid_count??job.parts.filter(part=>!part.source_n).length)}</dd></div>
    <div><dt>零件定义</dt><dd>${h(source.leaf_definition_count)} · ${h(source.solid_definition_count)} 个有实体</dd></div></dl></details>`;
}

function reviewDrawing(part){
  if(!part.preview?.length||!part.size)return '<p class="intake-path">此版没有可用展开图。</p>';
  const rings=part.preview.map(r=>reviewPath(r)+'Z').join('');
  const bends=(part.bends||[]).map(b=>`<path class="intake-bend" d="${h(reviewPath(b.points||[]))}"/>`).join('');
  const [w,height]=part.size,margin=Math.max(w,height)*.055;
  return `<svg role="img" aria-label="此版本的展开轮廓" viewBox="${-margin} ${-height-margin} ${w+2*margin} ${height+2*margin}">
    <path class="intake-edge" d="${h(rings)}"/>${bends}</svg>`;
}

async function openReviewVersions(part){
  const job=current,run=encodeURIComponent(job.run);
  const url=`${jobUrl()}/parts/${part.n}/review-versions?run=${run}`;
  const {versions}=await api(url);
  if(current!==job||current.parts[position]!==part)return;
  const prior=versions.filter(row=>!row.current);
  const runName=row=>`${row.timestamp.replace('T',' ')} · ${row.run.slice(0,8)}`;
  const summary=row=>[row.size?`${row.size.join(' × ')} mm`:null,row.thickness!=null?`板厚 ${row.thickness} mm`:null,
    row.bend_count!=null?`${row.bend_count} 道折弯`:null,row.material].filter(Boolean).join(' · ');
  const versionCard=(label,row)=>`<section class="review-version"><h3>${label} · ${h(runName(row))}</h3>
    <p class="meta">${h(summary(row))}</p><div class="intake-board">${reviewDrawing(row)}</div></section>`;
  modal('展开版本对比',`<div id="reviewVersions"><p class="sub">${h(part.part_name)} · 实体 #${h(number(part.n))}</p>
    ${prior.length?`<label class="field">对比版次<select id="reviewOldRun">${options(Object.fromEntries(prior.map(row=>[row.run,runName(row)])),prior[0].run)}</select></label>`:
      '<p class="intake-path">本件只有一次已完成的计算。修正并重算后可对比。</p>'}
    <div class="review-version-grid"><div id="reviewOldDrawing" role="status"></div>
      ${versionCard('当前版',{...versions[0],...part})}</div></div>`,'返回',async()=>{});
  if(!prior.length)return;
  const select=$('#reviewOldRun'), drawing=$('#reviewOldDrawing');
  const previousHoles=new Map((part.hole_features||[]).map(f=>[f.id,f.diameter]));
  async function load(){
    const previous=select.value;
    drawing.textContent='正在读取所选版本…';
    try{
      const {comparison}=await api(url+'&compare='+encodeURIComponent(previous));
      if(!drawing.isConnected||select.value!==previous)return;
      const changed=comparison.hole_features.filter(f=>previousHoles.has(f.id)&&previousHoles.get(f.id)!==f.diameter);
      drawing.innerHTML=versionCard('对比版',comparison)+(changed.length?
        `<details><summary>圆孔直径变化（${changed.length} 处）</summary><ul>${changed.map(f=>
          `<li>${h(f.id)} · Ø${h(f.diameter)} → Ø${h(previousHoles.get(f.id))} mm</li>`).join('')}</ul></details>`:'');
    }catch(error){
      if(drawing.isConnected&&select.value===previous)drawing.textContent=error.message;
    }
  }
  select.onchange=load;
  await load();
}
