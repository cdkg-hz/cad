function solidFrame(vertices){
  const lo=[Infinity,Infinity,Infinity],hi=[-Infinity,-Infinity,-Infinity];
  for(const p of vertices)p.forEach((x,i)=>{lo[i]=Math.min(lo[i],x);hi[i]=Math.max(hi[i],x);});
  return {mid:lo.map((x,i)=>(x+hi[i])/2),extent:Math.max(Math.hypot(...hi.map((x,i)=>x-lo[i])),.01)};
}

function solidCamera(bounds){
  return {bounds,yaw:-.72,pitch:.49,zoom:1,panX:0,panY:0};
}

function fitSolidCamera(camera,bounds){
  Object.assign(camera,{bounds,zoom:1,panX:0,panY:0});
}

function solidProjector(camera,width,height){
  const {yaw,pitch,zoom,panX,panY,bounds:{mid,extent}}=camera;
  const cos=Math.cos(yaw),sin=Math.sin(yaw),cp=Math.cos(pitch),sp=Math.sin(pitch);
  const factor=Math.min(width,height)*.9/extent*zoom;
  return raw=>{
    const x=raw[0]-mid[0],y=raw[1]-mid[1],z=raw[2]-mid[2];
    const u=cos*x-sin*y,k=sin*x+cos*y;
    return [width/2+panX+u*factor,height/2+panY-(cp*z-sp*k)*factor,(cp*k+sp*z)*factor];
  };
}

function solidScene(mesh,project){
  const v=mesh.vertices.map(project);
  return mesh.triangles.map(([a,b,c,f])=>[v[a],v[b],v[c],f])
    .sort((a,b)=>a[0][2]+a[1][2]+a[2][2]-b[0][2]-b[1][2]-b[2][2]);
}

function solidPath(ctx,[a,b,c]){
  ctx.beginPath();
  ctx.moveTo(a[0],a[1]);ctx.lineTo(b[0],b[1]);ctx.lineTo(c[0],c[1]);ctx.closePath();ctx.fill();
}

function solidLight([a,b,c]){
  const ax=b[0]-a[0],ay=b[1]-a[1],az=b[2]-a[2],bx=c[0]-a[0],by=c[1]-a[1],bz=c[2]-a[2];
  const nx=ay*bz-az*by,ny=az*bx-ax*bz,nz=ax*by-ay*bx;
  return (nz<0?-1:1)*(-.35*nx-.55*ny+.76*nz)/(Math.hypot(nx,ny,nz)||1);
}

async function renderSolid(canvas,part,status,chosen,mesh=null,review=null){
  status.textContent='正在从 STEP 加载原始实体…';
  const data=await (mesh||api(`${jobUrl()}/parts/${part.n}/mesh?run=${encodeURIComponent(current.run)}`));
  if(!canvas.isConnected||review?.isCurrent?.()===false)return;
  const planes=new Set(data.planes),ctx=canvas.getContext('2d');
  const bounds=review?.frame||solidFrame(data.vertices);
  const camera=review?.camera||solidCamera(bounds);
  let drag=null,selected=null,list=[],frame=0;
  let feature=review?.feature||null;
  canvas.width=900;canvas.height=660;
  canvas.tabIndex=0;
  function draw(){
    frame=0;
    if(!canvas.isConnected||review?.isCurrent?.()===false)return;
    const project=solidProjector(camera,canvas.width,canvas.height);
    const cache=review?.projectionCache;
    const view=[camera.bounds,camera.yaw,camera.pitch,camera.zoom,camera.panX,camera.panY,canvas.width,canvas.height];
    if(cache?.view?.every((value,i)=>value===view[i]))list=cache.triangles;
    else{
      list=solidScene(data,project);
      if(cache){cache.view=view;cache.triangles=list;}
    }
    ctx.clearRect(0,0,canvas.width,canvas.height);
    const members=review?.members;
    const fade=review?.dim&&members?.size;
    // Put the selected instances above the faded exterior. Hit testing uses the same paint order.
    if(fade)list=[...list.filter(row=>!members.has(row[3])),...list.filter(row=>members.has(row[3]))];
    for(const triangle of list){
      const f=triangle[3],shade=solidLight(triangle);
      if(members?.has(f))ctx.fillStyle=`hsl(25 82% ${54+shade*12}%)`;
      else if(fade)ctx.fillStyle=`hsl(211 24% ${46+shade*9}%)`;
      else ctx.fillStyle=f===selected||f===feature?.face?'#ed985d':`hsl(211 35% ${36+shade*12}%)`;
      solidPath(ctx,triangle);
    }
    if(feature?.kind==='face'||feature?.kind==='bend'){
      ctx.fillStyle='#ed985d94';
      for(const triangle of list)if(triangle[3]===feature.face)solidPath(ctx,triangle);
    }
    if(feature?.world?.length){
      const points=feature.world.map(project);
      ctx.strokeStyle='#9d3820';
      ctx.lineWidth=4;
      ctx.beginPath();
      points.forEach(([x,y],i)=>i?ctx.lineTo(x,y):ctx.moveTo(x,y));
      ctx.stroke();
      if(feature.kind==='hole'){
        const [x,y]=project(feature.center);
        ctx.beginPath();
        ctx.moveTo(x-5,y);ctx.lineTo(x+5,y);ctx.moveTo(x,y-5);ctx.lineTo(x,y+5);
        ctx.stroke();
      }
    }
  }
  function redraw(){if(!frame)frame=requestAnimationFrame(draw);}
  function screen(){
    const bounds=canvas.getBoundingClientRect();
    const scale=Math.min(bounds.width/canvas.width,bounds.height/canvas.height);
    return {scale,left:bounds.left+(bounds.width-canvas.width*scale)/2,
      top:bounds.top+(bounds.height-canvas.height*scale)/2};
  }
  const signal=data.simplified?' · 轻量预览':'';
  status.textContent='拖动旋转，Shift 拖动平移，滚轮缩放，F 适配视图'+(chosen?'，点击平面可选作展开固定面':review?.pickLabel||'')+signal;
  canvas.setAttribute('aria-keyshortcuts','F');
  canvas.onkeydown=e=>{
    if(e.key.toLowerCase()==='f'){
      fitSolidCamera(camera,bounds);redraw();e.preventDefault();
    }
  };
  canvas.onpointerdown=e=>{
    if(e.button!==0&&e.button!==1)return;
    e.preventDefault();canvas.focus();canvas.setPointerCapture(e.pointerId);
    drag={x:e.clientX,y:e.clientY,moved:false,pan:e.shiftKey||e.button===1};
  };
  canvas.onpointermove=e=>{
    if(!drag)return;
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if(!drag.moved&&Math.hypot(dx,dy)<3)return;
    drag.moved=true;
    if(drag.pan){
      const {scale}=screen();
      camera.panX+=dx/scale;camera.panY+=dy/scale;
    }else{
      // Increasing yaw moves the near face left when the model is upright.
      const upsideDown=Math.cos(camera.pitch)<0;
      camera.yaw+=(upsideDown?dx:-dx)*.012;
      camera.pitch+=dy*.012;
    }
    drag.x=e.clientX;drag.y=e.clientY;redraw();
  };
  canvas.onpointerup=e=>{
    if((chosen||review)&&drag&&!drag.pan&&!drag.moved){
      const rect=screen(),x=(e.clientX-rect.left)/rect.scale,y=(e.clientY-rect.top)/rect.scale;
      const side=(a,b)=>(b[0]-a[0])*(y-a[1])-(b[1]-a[1])*(x-a[0]);
      for(let i=list.length-1;i>=0;i--){
        const [a,b,c,face]=list[i],edges=[side(a,b),side(b,c),side(c,a)];
        if(Math.abs((b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0]))<1e-6)continue;
        if(Math.max(...edges)>0&&Math.min(...edges)<0)continue;
        if(review){review.pick(face);break;}
        selected=face;
        if(planes.has(face)){chosen(face);status.textContent=`已选固定面 Face${face}。启用 FreeCAD 并填写道数与补偿后可重算。`;}
        else status.textContent=`Face${face} 为曲面，请选择平面作为展开基准。`;
        redraw();break;
      }
    }
    drag=null;
  };
  canvas.onpointercancel=()=>{drag=null;};
  canvas.onwheel=e=>{e.preventDefault();camera.zoom=Math.max(.25,Math.min(18,camera.zoom*(e.deltaY>0?.85:1.18)));redraw();};
  draw();
  return {highlight(next){feature=next;redraw();},redraw};
}
