const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function makeCanvas() {
  const ctx = {
    faces: [],
    clearRect() { this.faces = []; },
    beginPath() { this.points = []; },
    moveTo(x, y) { this.points.push([x, y]); },
    lineTo(x, y) { this.points.push([x, y]); },
    closePath() {},
    fill() { this.faces.push({points: this.points, color: this.fillStyle}); },
    drawImage() { this.copied = true; },
  };
  return {
    isConnected: true, width: 900, height: 660, ctx, dataset: {},
    getContext: () => ctx, setAttribute() {}, focus() {}, setPointerCapture() {},
    getBoundingClientRect: () => ({left: 0, top: 0, width: 900, height: 660}),
  };
}

function harness() {
  const mesh = {
    vertices: [[0,0,0],[12,0,0],[0,11,0],[24,0,0],[36,0,0],[24,11,0],[0,0,8],[12,0,8],[0,11,8]],
    triangles: [[0,1,2,1],[3,4,5,2],[6,7,8,3]], planes: [],
  };
  const requests = [];
  const frames = [];
  const context = vm.createContext({
    api: async url => { requests.push(url); return mesh; },
    requestAnimationFrame: fn => { frames.push(fn); return frames.length; },
    document: {createElement: makeCanvas}, console,
  });
  for (const file of ['model.js', 'assembly-view.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, 'static', file), 'utf8'), context);
  }
  const job = {id:'abc', run:'v1', source_sha256:'same-source',
    parts:[{n:1},{n:2},{n:3},{n:1000001,source_n:1}]};
  return {context, job, requests, flush() { while (frames.length) frames.shift()(); }};
}

const orange = color => color === '#ed985d' || color.startsWith('hsl(25 ');
function centroid(face) {
  return [0,1].map(i => face.points.reduce((sum, p) => sum + p[i], 0) / 3);
}
function event(x, y) {
  return {button:0,pointerId:1,clientX:x,clientY:y,preventDefault(){}};
}

for (const {view,pitch,near} of [{view:'upright',pitch:0,near:1},{view:'upside down',pitch:Math.PI,near:2}]) {
  test(`dragging the near face follows the mouse in all four directions when ${view}`, async () => {
    const {context,flush}=harness();
    const canvas=makeCanvas();
    const mesh={
      vertices:[[-1,5,-1],[1,5,-1],[0,5,2],[-1,-5,-1],[1,-5,-1],[0,-5,2]],
      triangles:[[0,1,2,1],[3,4,5,2]],planes:[],
    };
    const frame={mid:[0,0,0],extent:12};
    const camera=context.solidCamera(frame);
    const position=()=>centroid(canvas.ctx.faces.find(face=>orange(face.color)));
    for (const [dx,dy] of [[12,0],[-12,0],[0,12],[0,-12]]) {
      Object.assign(camera,{yaw:0,pitch});
      await context.renderSolid(canvas,{}, {},null,mesh,{camera,frame,members:new Set([near])});
      const [x,y]=position();
      canvas.onpointerdown(event(x,y));
      canvas.onpointermove(event(x+dx,y+dy));
      canvas.onpointerup(event(x+dx,y+dy));
      flush();
      const [endX,endY]=position();
      assert.ok((endX-x)*dx+(endY-y)*dy>0,`front face moved against drag (${dx}, ${dy})`);
    }
  });
}

test('assembly highlights actual members, picks source positions and reuses the mesh for thumbnails', async () => {
  const {context, job, requests, flush} = harness();
  const canvas = makeCanvas(), thumb = makeCanvas();
  const picked = [];
  const mount = (selected, focus=null, dim=false) => context.mountAssemblyView({
    canvas, job, selected, focus, dim, onPick:n=>picked.push(n), status:{}, thumbnails:[{canvas:thumb,part:1}],
  });
  await mount([1,2],null,true);
  flush();
  const hot = canvas.ctx.faces.filter(f=>orange(f.color));
  assert.equal(hot.length,2);
  const point = centroid(hot[0]);
  canvas.onpointerdown(event(...point));
  canvas.onpointerup(event(...point));
  assert.ok(picked[0] === 1 || picked[0] === 2);
  assert.ok(thumb.ctx.faces.length || thumb.ctx.copied, 'thumbnail is painted');
  assert.equal(requests.length, 1);
  await mount([1000001],1000001,true);
  flush();
  assert.equal(canvas.ctx.faces.filter(f=>orange(f.color)).length,0,'a derived blank has no distinct body in the source assembly');
});

test('switching parts and recomputing the same STEP preserve the rotated viewing angle', async () => {
  const {context, job, requests, flush} = harness();
  let canvas = makeCanvas();
  const mount = n => context.mountAssemblyView({canvas,job,selected:[n],focus:n,dim:false,status:{},onPick(){},thumbnails:[]});
  const heading = () => {
    const [a,b]=canvas.ctx.faces.find(face=>orange(face.color)).points;
    return Math.atan2(b[1]-a[1],b[0]-a[0]);
  };
  await mount(1); flush();
  const start=heading();
  canvas.onpointerdown(event(10,10));
  canvas.onpointermove(event(75,35));
  canvas.onpointerup(event(75,35)); flush();
  const rotated=heading();
  assert.ok(Math.abs(rotated-start)>.01);
  canvas=makeCanvas(); job.run='v2';
  await mount(2); flush();
  assert.ok(Math.abs(heading()-rotated)<1e-8);
  assert.equal(requests.length,1);
});
