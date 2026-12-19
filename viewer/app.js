// asset-server viewer: browse /assets/ (cooked tree) folder by folder and preview
// glTF/GLB models (with their animation clips), images, audio and text files.
// Folder listings come from nginx's JSON autoindex at /api/ls/<path>/.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const ASSETS = '/assets/';
const LS = '/api/ls/';
const MODEL = /\.(glb|gltf)$/i;
const IMAGE = /\.(png|jpe?g|webp|gif|svg)$/i;
const AUDIO = /\.(ogg|wav|mp3|flac)$/i;
const TEXT = /\.(json|md|txt|csv|ya?ml|log)$/i;
const $ = (id) => document.getElementById(id);
const enc = (p) => p.split('/').map(encodeURIComponent).join('/');
const fmtSize = (n) => n == null ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB`
  : `${(n / 1048576).toFixed(1)} MB`;

// ---------------------------------------------------------------- three.js
const canvas = $('view');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.toneMapping = THREE.ACESFilmicToneMapping;
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x26282c);
const pmrem = new THREE.PMREMGenerator(renderer);
scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
scene.add(new THREE.HemisphereLight(0xffffff, 0x444444, 0.6));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(3, 6, 4);
scene.add(sun);
const camera = new THREE.PerspectiveCamera(40, 1, 0.01, 5000);
camera.position.set(3, 2, 4);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
let grid = null;
const loader = new GLTFLoader();
const clock = new THREE.Clock();

const view = { root: null, mixer: null, clips: [], action: null, skel: null, playing: true, scrubbing: false };

function resize() {
  const r = canvas.parentElement.getBoundingClientRect();
  renderer.setSize(r.width, r.height, false);
  camera.aspect = r.width / Math.max(r.height, 1);
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(canvas.parentElement);

renderer.setAnimationLoop(() => {
  const dt = clock.getDelta();
  if (view.mixer && view.action) {
    if (view.playing && !view.scrubbing) view.mixer.update(dt);
    const d = view.action.getClip().duration || 1;
    const t = view.action.time % d;
    if (!view.scrubbing) $('scrub').value = t / d;
    $('time').textContent = `${t.toFixed(2)} / ${d.toFixed(2)}`;
  }
  controls.update();
  renderer.render(scene, camera);
});

function disposeModel() {
  if (!view.root) return;
  scene.remove(view.root);
  view.root.traverse((o) => {
    o.geometry?.dispose();
    for (const m of [].concat(o.material || [])) {
      for (const v of Object.values(m)) if (v?.isTexture) v.dispose();
      m.dispose();
    }
  });
  if (view.skel) { scene.remove(view.skel); view.skel.dispose(); }
  view.mixer?.stopAllAction();
  Object.assign(view, { root: null, mixer: null, clips: [], action: null, skel: null });
}

function frame(obj) {
  const box = new THREE.Box3().setFromObject(obj, true);
  if (box.isEmpty()) box.set(new THREE.Vector3(-1, -1, -1), new THREE.Vector3(1, 1, 1));
  const size = box.getSize(new THREE.Vector3());
  const c = box.getCenter(new THREE.Vector3());
  const r = Math.max(size.length() / 2, 0.01);
  const dist = r / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2));
  camera.near = dist / 200; camera.far = dist * 50; camera.updateProjectionMatrix();
  camera.position.copy(c).add(new THREE.Vector3(0.55, 0.35, 0.75).normalize().multiplyScalar(dist));
  controls.target.copy(c);
  if (grid) { scene.remove(grid); grid.dispose(); }
  const g = Math.pow(10, Math.ceil(Math.log10(Math.max(size.x, size.z, 0.1) * 2)));
  grid = new THREE.GridHelper(g, 20, 0x555a63, 0x3a3e45);
  grid.position.y = box.min.y;
  grid.visible = $('t-grid').checked;
  scene.add(grid);
  return size;
}

function modelStats(gltf, bytes, size) {
  let meshes = 0, tris = 0;
  const mats = new Set(), texs = new Set(), bones = new Set();
  gltf.scene.traverse((o) => {
    if (o.isMesh) {
      meshes++;
      const g = o.geometry;
      tris += (g.index ? g.index.count : g.attributes.position.count) / 3;
      for (const m of [].concat(o.material)) {
        mats.add(m);
        for (const v of Object.values(m)) if (v?.isTexture) texs.add(v);
      }
      if (o.isSkinnedMesh) o.skeleton.bones.forEach((b) => bones.add(b));
    }
  });
  const parts = [fmtSize(bytes), `${meshes} mesh${meshes === 1 ? '' : 'es'}`, `${Math.round(tris).toLocaleString()} tris`,
    `${mats.size} mat`, `${texs.size} tex`];
  if (bones.size) parts.push(`${bones.size} bones`);
  if (gltf.animations.length) parts.push(`${gltf.animations.length} clips`);
  parts.push(`${size.x.toFixed(2)} × ${size.y.toFixed(2)} × ${size.z.toFixed(2)} m`);
  return parts.join(' · ');
}

let loadToken = 0;
async function showModel(path, bytes) {
  const token = ++loadToken;
  setMode('model');
  msg('loading…');
  disposeModel();
  const url = ASSETS + enc(path);
  let gltf;
  try {
    gltf = await loader.loadAsync(url, (e) => {
      if (token === loadToken && e.total) msg(`loading… ${Math.round(100 * e.loaded / e.total)}%`);
    });
  } catch (err) {
    if (token === loadToken) msg(`failed to load: ${err.message || err}`);
    return;
  }
  if (token !== loadToken) return;
  msg('');
  view.root = gltf.scene;
  scene.add(gltf.scene);
  const size = frame(gltf.scene);
  let hasMesh = false;
  gltf.scene.traverse((o) => { hasMesh ||= !!o.isMesh; });
  if (!hasMesh) msg(gltf.animations.length ? 'animation-only file: no meshes to show (clips listed below)' : 'no meshes in this file');
  $('title').textContent = path.split('/').pop();
  $('stats').textContent = modelStats(gltf, bytes, size);
  $('dl').href = url;
  $('hud').hidden = false;
  applyToggles();
  setupClips(gltf);
}

function applyToggles() {
  if (!view.root) return;
  const wire = $('t-wire').checked;
  view.root.traverse((o) => {
    if (o.isMesh) for (const m of [].concat(o.material)) m.wireframe = wire;
  });
  if ($('t-skel').checked && !view.skel) {
    view.skel = new THREE.SkeletonHelper(view.root);
    scene.add(view.skel);
  } else if (!$('t-skel').checked && view.skel) {
    scene.remove(view.skel); view.skel.dispose(); view.skel = null;
  }
  if (grid) grid.visible = $('t-grid').checked;
}
for (const id of ['t-skel', 't-wire', 't-grid']) $(id).addEventListener('change', applyToggles);

// ---------------------------------------------------------------- clips
function setupClips(gltf) {
  view.clips = gltf.animations;
  $('anim').hidden = !view.clips.length;
  resize();
  if (!view.clips.length) return;
  view.mixer = new THREE.AnimationMixer(gltf.scene);
  view.mixer.timeScale = +$('speed').value;
  renderClips();
  const pref = view.clips.findIndex((c) => /(^|[_|])idle$/i.test(c.name));
  playClip(pref >= 0 ? pref : 0);
}

function renderClips() {
  const q = $('clipfilter').value.trim().toLowerCase();
  const ul = $('clips');
  ul.textContent = '';
  view.clips.forEach((c, i) => {
    if (q && !c.name.toLowerCase().includes(q)) return;
    const li = document.createElement('li');
    li.dataset.i = i;
    li.title = c.name;
    li.innerHTML = `<span></span><span class="d">${c.duration.toFixed(2)}s</span>`;
    li.firstChild.textContent = c.name;
    if (view.action?.getClip() === c) li.classList.add('sel');
    li.onclick = () => playClip(i);
    ul.append(li);
  });
}

function playClip(i) {
  if (!view.mixer) return;
  view.mixer.stopAllAction();
  view.action = view.mixer.clipAction(view.clips[i]);
  view.action.reset().play();
  view.playing = true;
  $('play').textContent = '⏸';
  for (const li of $('clips').children) li.classList.toggle('sel', +li.dataset.i === i);
}

$('play').onclick = () => { view.playing = !view.playing; $('play').textContent = view.playing ? '⏸' : '▶'; };
$('speed').onchange = () => { if (view.mixer) view.mixer.timeScale = +$('speed').value; };
$('clipfilter').oninput = renderClips;
const scrub = $('scrub');
scrub.addEventListener('pointerdown', () => { view.scrubbing = true; });
scrub.addEventListener('pointerup', () => { view.scrubbing = false; });
scrub.addEventListener('input', () => {
  if (!view.action) return;
  view.action.time = +scrub.value * view.action.getClip().duration;
  view.mixer.update(0);
});
addEventListener('keydown', (e) => {
  if (e.code === 'Space' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName) && view.action) {
    e.preventDefault();
    $('play').click();
  }
});

// ---------------------------------------------------------------- other files
function msg(t) { $('msg').textContent = t; $('msg').hidden = !t; }

function setMode(mode) {
  canvas.style.visibility = mode === 'model' ? 'visible' : 'hidden';
  $('other').hidden = mode !== 'other';
  if (mode !== 'model') {
    ++loadToken;
    disposeModel();
    $('hud').hidden = true;
    $('anim').hidden = true;
  }
  if (mode !== 'other') $('other').textContent = '';
}

async function showOther(path, size) {
  setMode('other');
  msg('');
  const url = ASSETS + enc(path);
  const box = $('other');
  const head = document.createElement('p');
  head.innerHTML = `<b></b> <span style="color:var(--dim)">${fmtSize(size)}</span> · <a download>download</a>`;
  head.querySelector('b').textContent = path.split('/').pop();
  head.querySelector('a').href = url;
  box.append(head);
  if (IMAGE.test(path)) {
    const img = new Image();
    img.src = url;
    img.onload = () => head.append(` · ${img.naturalWidth}×${img.naturalHeight}`);
    box.append(img);
  } else if (AUDIO.test(path)) {
    const a = document.createElement('audio');
    a.controls = true; a.src = url; a.autoplay = true;
    box.append(a);
  } else if (TEXT.test(path)) {
    const pre = document.createElement('pre');
    if (size > 2 * 1048576) {
      pre.textContent = '(over 2 MB: download it instead)';
    } else {
      const r = await fetch(url);
      let t = await r.text();
      if (/\.json$/i.test(path)) { try { t = JSON.stringify(JSON.parse(t), null, 1); } catch { /* raw */ } }
      pre.textContent = t;
    }
    box.append(pre);
  } else {
    box.append('No preview for this file type.');
  }
}

// ---------------------------------------------------------------- browser
const state = { dir: null, entries: [], file: null };

async function listDir(dir) {
  const r = await fetch(LS + enc(dir) + (dir ? '/' : ''));
  if (!r.ok) throw new Error(`${r.status} listing ${dir || '/'}`);
  const items = await r.json();
  return items.filter((e) => !e.name.startsWith('.'))
    .sort((a, b) => (a.type === 'directory' ? 0 : 1) - (b.type === 'directory' ? 0 : 1)
      || a.name.localeCompare(b.name, undefined, { numeric: true }));
}

function renderCrumbs(dir) {
  const nav = $('crumbs');
  nav.textContent = '';
  if (!dir) return;
  let acc = '';
  for (const part of dir.split('/')) {
    acc = acc ? `${acc}/${part}` : part;
    const sep = document.createElement('span'); sep.textContent = '/';
    const a = document.createElement('a'); a.textContent = part; a.href = '#/' + acc;
    nav.append(sep, a);
  }
}

function renderList() {
  const q = $('filter').value.trim().toLowerCase();
  const ul = $('list');
  ul.textContent = '';
  let shown = 0;
  for (const e of state.entries) {
    if (q && !e.name.toLowerCase().includes(q)) continue;
    shown++;
    const path = state.dir ? `${state.dir}/${e.name}` : e.name;
    const li = document.createElement('li');
    const dir = e.type === 'directory';
    const known = dir || MODEL.test(e.name) || IMAGE.test(e.name) || AUDIO.test(e.name) || TEXT.test(e.name);
    li.className = dir ? 'dir' : known ? '' : 'off';
    li.innerHTML = `<span class="n"></span><span class="s">${dir ? '' : fmtSize(e.size)}</span>`;
    li.firstChild.textContent = e.name;
    li.title = e.name;
    if (path === state.file) li.classList.add('sel');
    li.onclick = () => { location.hash = '#/' + path; };
    ul.append(li);
  }
  $('count').textContent = `${shown} of ${state.entries.length} entries`;
}

async function route() {
  const path = decodeURIComponent(location.hash.replace(/^#\/?/, '')).replace(/\/+$/, '');
  const parts = path ? path.split('/') : [];
  const last = parts[parts.length - 1] || '';
  const isFile = /\.[A-Za-z0-9]{1,5}$/.test(last) && !last.endsWith('/');
  const dir = isFile ? parts.slice(0, -1).join('/') : path;
  if (dir !== state.dir) {
    try {
      state.entries = await listDir(dir);
    } catch (err) {
      // maybe a folder whose name looks like a file: retry as a folder
      if (isFile) {
        try { state.entries = await listDir(path); state.dir = path; state.file = null; finishRoute(); return; } catch { /* fall through */ }
      }
      state.entries = [];
      msg(String(err.message || err));
    }
    state.dir = dir;
    $('filter').value = '';
    renderCrumbs(dir);
  }
  state.file = isFile ? path : null;
  finishRoute();
}

function finishRoute() {
  renderList();
  document.title = (state.file || state.dir || 'assets').split('/').pop() + ' · asset-server';
  const f = state.file;
  if (!f) {
    if (!view.root && $('other').hidden) msg('Pick a .glb / .gltf, image, audio or text file.');
    return;
  }
  const entry = state.entries.find((e) => e.name === f.split('/').pop());
  const size = entry?.size;
  if (MODEL.test(f)) showModel(f, size);
  else showOther(f, size);
}

$('filter').oninput = renderList;
addEventListener('hashchange', route);
resize();
route();
