'use strict';

const orderTabs={
  overview:'总览',parts:'零件列表',checks:'检查结果',files:'加工文件',activity:'操作记录'
};

function orderTabList(){
  return `<div class="order-tabs" role="tablist" aria-label="工单详情">${Object.entries(orderTabs).map(([key,label])=>
    `<button type="button" id="order-tab-${key}" role="tab" aria-controls="order-panel-${key}"
      aria-selected="${key==='overview'}" tabindex="${key==='overview'?0:-1}" data-order-tab="${key}">${label}</button>`).join('')}</div>`;
}

function orderTabPanels(){
  return Object.keys(orderTabs).filter(key=>key!=='overview').map(key=>
    `<section class="order-tab-panel" id="order-panel-${key}" role="tabpanel" aria-labelledby="order-tab-${key}" tabindex="0" hidden></section>`).join('');
}

function orderParts(job){
  const parts=job.parts.map(part=>`<tr><td>
    <button type="button" class="rowlink" data-order-part="${part.n}">${h(intakeTitle(part))}</button>
    <div class="meta">${h(intakeDescription(part))}</div></td>
    <td>${h(part.classification==='buy'?'标准件采购':part.classification==='outsource'?'按图外购':part.kind)}</td>
    <td>${h(part.per_set||1)} 件/套</td>
    <td>${part.thickness!=null?`${h(part.thickness)} mm`:'—'}</td>
    <td>${h(part.size?part.bend_count??'—':part.formed_bends?.length||'—')}</td>
    <td>${h(part.recognition?.label||'待识别')}</td>
    <td>${part.size?'已展开':part.failure_code?'展开失败':'待展开'}</td>
    <td>${h(reviewValidation(part))}</td><td>${h(reviewDelivery(part))}</td></tr>`).join('');
  const refs=(job.references||[]).map(ref=>`<tr><td><button type="button" class="rowlink" data-order-reference="${h(intakeRefId(ref))}">${h(ref.name)}</button></td>
    <td>非实体附属项</td><td>${h(ref.quantity)} 个/套</td><td colspan="5">—</td><td>${h(intakeRefSupply[intakeRefDisposition(ref)]||'待确认')}</td></tr>`).join('');
  return `<section class="panel"><h2 class="order-tab-heading">零件与附属项</h2>
    ${parts||refs?`<div class="tablewrap"><table><thead><tr><th scope="col">零件名称 / 编号</th><th scope="col">类型</th><th scope="col">数量</th>
      <th scope="col">板厚</th><th scope="col">折弯数</th><th scope="col">识别</th><th scope="col">展开</th>
      <th scope="col">验证</th><th scope="col">交付</th></tr></thead><tbody>${parts}${refs}</tbody></table></div>`:
      '<p class="sub">解析后显示本单零件。</p>'}</section>`;
}

function orderChecks(panel,job){
  if(job.state!=='done'||!job.parts.length){
    panel.innerHTML='<section class="panel"><p class="sub">计算结束后显示本单验证结果。</p></section>';
    return;
  }
  const issues=job.parts.filter(part=>part.quality_level==='C');
  const partOptions=Object.fromEntries(job.parts.map(part=>[part.n,`${intakeDescription(part)} · ${intakeTitle(part)} · ${reviewValidation(part)}`]));
  panel.innerHTML=`<section class="panel"><div class="section-head"><div><h2>本单验证</h2>
    <p class="sub">${h(issues.length)} 个位置禁止交付 · ${h(job.check_blockers||0)} 项工艺要求有差异</p></div>
    <a class="link" href="${jobUrl()}/quality-report?run=${encodeURIComponent(job.run)}">下载数字检查报告</a></div>
    <label class="field">查看零件<select id="orderCheckPart">${options(partOptions,String(intakePart()?.n??issues[0]?.n??job.parts[0].n))}</select></label>
    <div id="orderCheckDetail"></div></section>`;
  const select=panel.querySelector('select'), detail=panel.querySelector('#orderCheckDetail');
  const show=()=>{
    const part=job.parts.find(row=>String(row.n)===select.value);
    detail.innerHTML=part?`<p class="sub">${h(part.reason)}</p>${reviewDiagnostics(part)}`:'';
    const diagnosis=detail.querySelector('.review-diagnostics');
    if(diagnosis)diagnosis.open=true;
  };
  select.onchange=show;
  show();
}

function orderFiles(job,guidance=''){
  if(job.state==='processing')return '<section class="panel"><p class="sub">计算结束后显示可下载的文件。</p></section>';
  const qualified=job.stale?[]:job.parts.filter(part=>part.quality_level==='A');
  const cuts=qualified.map(part=>`<li><a class="link" href="${jobUrl()}/parts/${part.n}/qualified-dxf?run=${encodeURIComponent(job.run)}">
    下载 ${h(intakeTitle(part))} · #${h(number(part.n))} 合格 DXF</a></li>`).join('');
  return `<div class="stack">${issueHistory(job)}<section class="panel"><h2 class="order-tab-heading">合格切割 DXF</h2>
    ${cuts?`<ul class="order-records">${cuts}</ul>`:guidance?'':'<p class="sub">正式切割 DXF 待验收。请查看检查结果，或先下载核对稿。</p>'}
    ${guidance}</section></div>`;
}

function orderRecordTime(text,utc=false){
  const value=utc?text.replace(' ','T')+'Z':text;
  const date=new Date(value);
  const display=Number.isNaN(date.valueOf())?text:date.toLocaleString('zh-CN',{hour12:false});
  return `<time datetime="${h(value)}">${h(display)}</time>`;
}

async function orderActivity(panel,job){
  const url=jobUrl();
  panel.innerHTML='<div class="panel" role="status">正在读取本单操作记录…</div>';
  const pending=panel.firstElementChild;
  try{
    const [reviews,downloads]=await Promise.all([api(url+'/review-records'),api(url+'/downloads')]);
    if(!pending.isConnected)return;
    const recordList=(title,rows,empty)=>`<section class="panel"><h2 class="order-tab-heading">${title}</h2>
      ${rows.length?`<ul class="order-records">${rows.map(row=>`<li>${row}</li>`).join('')}</ul>`:`<p class="sub">${empty}</p>`}</section>`;
    const reviewsView=reviews.map(r=>`<strong>${r.result==='approved'?'核准':'退回'} · 零件 #${h(number(r.part))}</strong>
      <span>${orderRecordTime(r.recorded_at)} · ${h(r.reviewer)} · 计算版本 ${h(r.run.slice(0,8))}</span>
      <span>依据 ${h(r.basis)}${r.note?` · ${h(r.note)}`:''}</span>`);
    const releases=(job.issues||[]).map(r=>`<a class="link" href="${url}/issues/${encodeURIComponent(r.id)}">${h(r.filename)}</a>
      <span>${orderRecordTime(r.created)} · 签发编号 ${h(r.id.slice(0,8))}</span>`);
    const artifacts={issued_zip:'签发包 ZIP',qualified_dxf:'合格切割 DXF'};
    const downloadsView=downloads.map(r=>`<strong>${h(artifacts[r.artifact]||r.artifact)}${r.part!=null?` · 零件 #${h(number(r.part))}`:''}</strong>
      <span>${orderRecordTime(r.requested_at,true)} · ${r.artifact==='issued_zip'?'签发编号':'计算版本'} ${h(r.version.slice(0,8))}</span>`);
    panel.innerHTML=`<div class="stack">
      ${recordList('审核记录',reviewsView,'本单暂未录入审核决定。')}
      ${recordList('签发记录',releases,'本单暂未签发。')}
      ${recordList('下载记录',downloadsView,'本单暂无合格切割图或签发包下载记录。')}</div>`;
  }catch(error){
    if(pending.isConnected)pending.textContent=error.message;
  }
}

function wireOrderTabs(job){
  const list=main.querySelector('.order-tabs');
  const tabs=[...list.querySelectorAll('[data-order-tab]')];
  function select(key,focus=false){
    intakeState.tab=key;
    for(const tab of tabs){
      const selected=tab.dataset.orderTab===key;
      tab.setAttribute('aria-selected',String(selected));
      tab.tabIndex=selected?0:-1;
      document.getElementById(tab.getAttribute('aria-controls')).hidden=!selected;
      if(selected&&focus)tab.focus();
    }
    const panel=document.getElementById('order-panel-'+key);
    if(key==='parts')panel.innerHTML=orderParts(job);
    if(key==='checks')orderChecks(panel,job);
    if(key==='files')panel.innerHTML=orderFiles(job);
    if(key==='activity')orderActivity(panel,job);
  }
  list.onclick=e=>{const tab=e.target.closest('[data-order-tab]');if(tab)select(tab.dataset.orderTab);};
  list.onkeydown=e=>{
    const index=tabs.indexOf(e.target);
    if(index<0)return;
    const last=tabs.length-1;
    const next={ArrowRight:(index+1)%tabs.length,ArrowLeft:(index+last)%tabs.length,Home:0,End:last}[e.key];
    if(next==null)return;
    e.preventDefault();
    select(tabs[next].dataset.orderTab,true);
  };
  $('#order-panel-parts').onclick=e=>{
    const part=e.target.closest('[data-order-part]'),ref=e.target.closest('[data-order-reference]');
    if(!part&&!ref)return;
    select('overview',true);
    if(part)attempt(()=>focusIntakePart(part.dataset.orderPart,{scope:true}));
    else attempt(()=>intakeAction('intake-reference',{dataset:{reference:ref.dataset.orderReference}}));
  };
  select(intakeState.tab);
}
