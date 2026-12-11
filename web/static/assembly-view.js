'use strict';

// All positions and thumbnails use the same immutable source STEP mesh.
let mountedAssembly = null;

function indexAssemblyMesh(mesh) {
  const bodies = new Map();
  for (const [a, b, c, n] of mesh.triangles) {
    let body = bodies.get(n);
    if (!body) {
      body = {vertices: [], triangles: [], indices: new Map()};
      bodies.set(n, body);
    }
    const face = [];
    for (const i of [a, b, c]) {
      if (!body.indices.has(i)) {
        body.indices.set(i, body.vertices.length);
        body.vertices.push(mesh.vertices[i]);
      }
      face.push(body.indices.get(i));
    }
    body.triangles.push([...face, n]);
  }
  for (const body of bodies.values()) {
    delete body.indices;
    body.frame = solidFrame(body.vertices);
  }
  return {mesh, bodies, frame: solidFrame(mesh.vertices)};
}

function drawAssemblyThumbnail(canvas, body) {
  if (!body) return;
  if (!body.thumbnail) {
    const tile = document.createElement('canvas');
    tile.width = 120;
    tile.height = 80;
    const project = solidProjector(solidCamera(body.frame), tile.width, tile.height);
    const ctx = tile.getContext('2d');
    for (const triangle of solidScene(body, project)) {
      ctx.fillStyle = 'hsl(183 22% ' + (47 + 18 * solidLight(triangle)) + '%)';
      solidPath(ctx, triangle);
    }
    body.thumbnail = tile;
  }
  canvas.width = body.thumbnail.width;
  canvas.height = body.thumbnail.height;
  canvas.getContext('2d').drawImage(body.thumbnail, 0, 0);
}

function mountAssemblyThumbnails(scene, thumbnails, index) {
  scene.observer?.disconnect();
  const visible = new Map(thumbnails.map(({canvas, part}) => [canvas, index.bodies.get(part)]));
  if (typeof IntersectionObserver === 'undefined') {
    for (const [canvas, body] of visible) drawAssemblyThumbnail(canvas, body);
    return;
  }
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      drawAssemblyThumbnail(entry.target, visible.get(entry.target));
      observer.unobserve(entry.target);
    }
  });
  scene.observer = observer;
  for (const canvas of visible.keys()) observer.observe(canvas);
}

function resetAssemblyView(jobId) {
  const scene = mountedAssembly;
  if (scene?.jobId === jobId && scene.camera) {
    fitSolidCamera(scene.camera, scene.frame);
    scene.focus = null;
    scene.renderer?.redraw();
  }
}

async function mountAssemblyView({canvas, status, job, selected = [], focus = null, dim = false, onPick, thumbnails = []}) {
  const source = job.source_sha256 || job.run;
  let scene = mountedAssembly;
  if (!scene || scene.jobId !== job.id || scene.source !== source) {
    scene?.observer?.disconnect();
    scene = mountedAssembly = {jobId: job.id, source, focus: null, request: 0, projectionCache: {}};
  }
  const selection = selected.join(',');
  const last = scene.rendered;
  if (last && last.canvas === canvas && last.request === scene.request && last.selection === selection &&
      last.dim === dim && scene.focus === focus) {
    mountAssemblyThumbnails(scene, thumbnails.filter(entry => last.originals.has(entry.part)), last.index);
    return;
  }
  const request = ++scene.request;
  const isCurrent = () => canvas.isConnected && scene === mountedAssembly && request === scene.request;
  status.textContent = '正在加载三维装配…';
  try {
    if (!scene.loading) {
      const url = '/api/jobs/' + encodeURIComponent(job.id) + '/assembly-mesh?run=' + encodeURIComponent(job.run);
      scene.loading = api(url).then(indexAssemblyMesh).catch(error => {
        scene.loading = null;
        throw error;
      });
    }
    const index = await scene.loading;
    if (!isCurrent()) return;
    scene.frame = index.frame;
    scene.camera ||= solidCamera(scene.frame);
    // A split blank may refer to its parent for a single-part preview, but has no
    // independent position in the source assembly. Only pick original instances.
    const originals = new Set(job.parts.filter(p => (p.source_n ?? p.n) === p.n && (p.forming_parent ?? p.n) === p.n).map(p => p.n));
    const members = new Set(selected.filter(n => originals.has(n) && index.bodies.has(n)));
    const nextFocus = originals.has(focus) && index.bodies.has(focus) ? focus : null;
    if (scene.focus !== nextFocus) {
      const body = index.bodies.get(nextFocus);
      fitSolidCamera(scene.camera, body ? {mid:body.frame.mid, extent:body.frame.extent * 1.4} : scene.frame);
      scene.focus = nextFocus;
    }
    const review = {
      frame: scene.frame, camera: scene.camera, projectionCache: scene.projectionCache, members, dim, isCurrent,
      pickLabel: '，点击整机定位零件',
      pick: n => { if (originals.has(n)) onPick(n); },
    };
    const renderer = await renderSolid(canvas, {}, status, null, index.mesh, review);
    if (!isCurrent()) return;
    scene.renderer = renderer;
    scene.rendered = {canvas, request, selection, dim, index, originals};
    if (members.size < new Set(selected).size) status.textContent += ' · 部分所选位置没有独立的源实体可高亮';
    mountAssemblyThumbnails(scene, thumbnails.filter(entry => originals.has(entry.part)), index);
  } catch (error) {
    if (isCurrent()) status.textContent = '三维装配暂不可用。' + error.message;
  }
}
