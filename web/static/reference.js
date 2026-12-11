function outerDifference(r){
  const d=r.outer_detail;if(!d)return '';
  const [x,y,x2,y2]=d.bounds;
  const paths=(lines,color)=>lines.map(points=>`<polyline points="${points.map(([a,b])=>a+','+(-b)).join(' ')}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke"/>`).join('');
  return `<figure style="margin:10px 0"><svg role="img" aria-label="最大外边差局部叠图" style="width:100%;height:160px;background:#f6f8f7" viewBox="${x} ${-y2} ${x2-x} ${y2-y}">${paths(d.manual,'#23715e')}${paths(d.program,'#ac4130')}${paths([d.gap],'#31333a')}</svg>
    <figcaption>红线：程序　绿线：人工　黑线：最大边差。人工图局部坐标 (${d.reference_point.join(', ')}) mm。</figcaption></figure>`;
}
function openReferenceDxf(part){
  const version=current.run;
  const endpoint=jobUrl()+'/parts/'+part.n+'/reference-dxf';
  let chosen=null, report=null, reading=false, sequence=0;
  const body=`<p class="sub">选择该零件同版、毫米制的单件下料 DXF。比对 CUT / INNER 层；没有 CUT 时读取 0 层。支持直角旋转和镜像配准。</p>
    <label class="field">人工下料 DXF<input id="refDrawingFile" type="file" accept=".dxf"></label>
    <section id="refResult" aria-live="polite"></section>`;
  function send(file,apply=false,edgeEdit=null){
    const form=new FormData();form.append('file',file);form.append('run',version);
    if(apply){form.append('apply','yes');form.append('checked','yes');}
    if(edgeEdit){
      form.append('apply_edges','yes');form.append('windows',JSON.stringify(edgeEdit.windows));form.append('evidence',edgeEdit.evidence);
    }
    return api(endpoint,{method:'POST',body:form});
  }
  modal('与人工下料 DXF 比对',body,'完成',async()=>{
    if(reading)throw new Error('正在配准，请等待读取完成。');
    if(report && $('#applyLocalEdges')?.checked){
      if($('#applyRefHoles')?.checked)throw new Error('请分别提交外边修订和孔径修改。');
      const windows=$('#edgeWindows').value.trim().split(/\n/).map(row=>row.trim().split(/[\s,，]+/).map(Number));
      if(windows.some(row=>row.length!==4||!row.every(Number.isFinite)))throw new Error('每行请输入左、下、右、上四个坐标。');
      await send(chosen,true,{windows,evidence:$('#edgeEvidence').value.trim()});
      await refresh();showToast('已保存本件局部修边，正在重新展开。');
    }else if(report && $('#applyRefHoles')?.checked){
      await send(chosen,true);await refresh();showToast('已按本版参考图修正匹配圆孔，请复核局部轮廓。');
    }
  });
  $('#refDrawingFile').onchange=async e=>{
    const file=e.target.files[0], id=++sequence, destination=$('#refResult');
    report=null;chosen=null;reading=!!file;destination.textContent=file?'正在对齐两份下料图…':'';
    if(!file)return;
    try{
      const r=await send(file);if(sequence!==id)return;report=r;chosen=file;
      const count=Object.keys(r.changes).length;
      destination.innerHTML=`<h3>轮廓比对</h3><p>程序外框 ${r.program_size.join(' × ')} mm，人工图 ${r.reference_size.join(' × ')} mm。</p>
        <p>内轮廓配对 ${r.matches} 处（程序 ${r.counts[0]}，人工 ${r.counts[1]}）。</p>
        ${r.outer_gap!=null?`<p>外轮廓局部最大边差 <b>${r.outer_gap} mm</b>，内轮廓最大边差 ${r.inner_gap} mm。</p>`:''}
        ${outerDifference(r)}${r.reason?`<p class="callout">${h(r.reason)}</p>`:''}
        ${r.differences.length?`<details open><summary>内轮廓差异（${r.differences.length}）</summary><ul>${r.differences.map(d=>`<li>${h(d.hole||'轮廓')}　(${d.center.join(', ')}) mm · ${d.current!=null&&d.target!=null?`Ø${Number(d.current.toFixed(3))} → Ø${Number(d.target.toFixed(3))}`:`边差 ${d.edge_gap} mm`}</li>`).join('')}</ul></details>`:''}
        ${count?`<label class="check"><input type="checkbox" id="applyRefHoles"><span>已核实图号、版次与方向；完成时将本件这 ${count} 个圆孔改为人工图孔径。</span></label>`:''}
        ${r.unique&&part.kind==='折弯件'&&!part.edit?.local_edges?`<details><summary>按已确认的工艺修订局部割边</summary>
        <label class="field">人工下料图范围（以外框左下为原点，mm）<textarea id="edgeWindows" placeholder="每行填写左、下、右、上，范围边界须交在两图重合的割线上"></textarea></label>
        <label class="field">图纸及现场依据<input id="edgeEvidence" maxlength="600"></label>
        <label class="check"><input type="checkbox" id="applyLocalEdges">已核实图号、版次和范围，应用到本工单的这个位置</label></details>`:''}`;
    }catch(error){if(sequence===id)destination.textContent=error.message;}
    finally{if(sequence===id)reading=false;}
  };
}

