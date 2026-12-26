// Two folders of models side by side under one camera: old on the left, new on the right, same scale and light.
//   compare.html?a=<folder>&b=<folder>#<file.glb>[@view]      folders below /assets/; lists the files both have
//   &shot=1 hides the controls. window.compareReady turns true once both are drawn; compareView('top') moves the camera.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const $ = (id) => document.getElementById(id);
const q = new URLSearchParams(location.search);
const dirs = [q.get('a') || '', q.get('b') || ''].map((d) => d.replace(/^\/|\/$/g, ''));
const enc = (p) => p.split('/').map(encodeURIComponent).join('/');
const VIEWS = { game: [-0.55, 0.95, 0.75], front: [0, 0.18, 1], left: [-1, 0.18, 0], back: [0.6, 0.45, -0.8], close: [-0.7, 0.4, 0.65], top: [0, 1, 0.001] };
if (q.get('shot')) document.body.classList.add('shot');

const renderer = new THREE.WebGLRenderer({ canvas: $('cv'), antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.setScissorTest(true);
const env = new THREE.PMREMGenerator(renderer).fromScene(new RoomEnvironment(), 0.04).texture;
const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 5000);
const controls = new OrbitControls(camera, renderer.domElement);
const loader = new GLTFLoader();
const sides = [0, 1].map(() => {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x3a3d42);
  scene.environment = env;
  scene.environmentIntensity = 0.7;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x444444, 0.5));
  const sun = new THREE.DirectionalLight(0xffffff, 2.2);
  sun.position.set(-3, 6, 4);
  scene.add(sun);
  return { scene, root: null, mixer: null, grid: null };
});
let box = new THREE.Box3(), files = [], token = 0;

function drop(s) {
  if (!s.root) return;
  s.scene.remove(s.root);
  s.root.traverse((o) => {
    o.geometry?.dispose();
    for (const m of [].concat(o.material || [])) { for (const v of Object.values(m)) if (v?.isTexture) v.dispose(); m.dispose(); }
  });
  s.root = s.mixer = null;
}

function setView(name) {
  const size = box.getSize(new THREE.Vector3()), c = box.getCenter(new THREE.Vector3());
  const r = Math.max(size.length() / 2, 0.01);
  const half = Math.min(camera.fov / 2, THREE.MathUtils.radToDeg(Math.atan(Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * camera.aspect)));
  const dist = r / Math.sin(THREE.MathUtils.degToRad(half)) * (name === 'close' ? 0.58 : 0.8);
  camera.near = dist / 200; camera.far = dist * 50; camera.updateProjectionMatrix();
  camera.position.copy(c).add(new THREE.Vector3(...(VIEWS[name] || VIEWS.game)).normalize().multiplyScalar(dist));
  controls.target.copy(c);
  controls.update();
  draw();
}
window.compareView = setView;

async function show(file, view) {
  const t = ++token;
  window.compareReady = false;
  document.title = file + ' · compare';
  const got = await Promise.all(dirs.map((d) => loader.loadAsync(`/assets/${enc(d)}/${enc(file)}?t=${Date.now()}`).catch((e) => ({ error: e }))));
  if (t !== token) return;
  got.forEach((g, i) => {
    const s = sides[i], tag = $(i ? 'tb' : 'ta');
    drop(s);
    tag.querySelector('b').textContent = `${i ? 'after' : 'before'} · ${file.replace(/\.glb$/, '')}`;
    if (g.error) { tag.querySelector('span').textContent = 'missing'; return; }
    s.root = g.scene;
    s.scene.add(g.scene);
    if (g.animations.length) {
      const c = g.animations.find((a) => /idle/i.test(a.name)) || g.animations[0];
      s.mixer = new THREE.AnimationMixer(g.scene);
      s.mixer.clipAction(c).play();
      s.mixer.setTime(0);
    }
    g.scene.updateMatrixWorld(true);
    let tris = 0;
    g.scene.traverse((o) => { if (o.isMesh) { const G = o.geometry; tris += (G.index ? G.index.count : G.attributes.position.count) / 3; } });
    const b = new THREE.Box3().setFromObject(g.scene, true), z = b.getSize(new THREE.Vector3());
    if (!i || got[0].error) box = b;
    tag.querySelector('span').textContent = `${Math.round(tris).toLocaleString()} triangles · ${z.x.toFixed(1)} × ${z.y.toFixed(1)} × ${z.z.toFixed(1)} m · ${g.animations.map((a) => a.name).join(', ') || 'static'}`;
  });
  for (const s of sides) {
    if (s.grid) s.scene.remove(s.grid);
    const z = box.getSize(new THREE.Vector3());
    s.grid = new THREE.GridHelper(Math.ceil(Math.max(z.x, z.z)) * 2, Math.ceil(Math.max(z.x, z.z)) * 2, 0x5a5f68, 0x4a4e56);
    s.grid.position.y = box.min.y;
    s.scene.add(s.grid);
  }
  wire();
  setView(view);
  window.compareReady = true;
}

function wire() {
  for (const s of sides) s.root?.traverse((o) => { if (o.isMesh) for (const m of [].concat(o.material)) m.wireframe = $('wire').checked; });
}

function draw() {
  const w = innerWidth, h = innerHeight;
  sides.forEach((s, i) => {
    renderer.setViewport(i * w / 2, 0, w / 2, h);
    renderer.setScissor(i * w / 2, 0, w / 2, h);
    renderer.render(s.scene, camera);
  });
}

function resize() {
  renderer.setSize(innerWidth, innerHeight, false);
  camera.aspect = innerWidth / 2 / innerHeight;
  camera.updateProjectionMatrix();
}
addEventListener('resize', resize);
resize();

const clock = new THREE.Clock();
if (!q.get('shot')) {
  renderer.setAnimationLoop(() => {
    const dt = clock.getDelta();
    for (const s of sides) s.mixer?.update(dt);
    controls.update();
    draw();
  });
}

const names = async (d) => {
  const r = await fetch(`/api/ls/${enc(d)}/`, { cache: 'no-store' });
  return r.ok ? (await r.json()).map((e) => e.name).filter((n) => /\.glb$/i.test(n)) : [];
};
function go(step) {
  const i = files.indexOf($('pick').value);
  location.hash = '#' + files[(i + step + files.length) % files.length];
}
function route() {
  const [f, v] = decodeURIComponent(location.hash.slice(1)).split('@');
  const file = f || files[0];
  if (!file) { $('ta').querySelector('span').textContent = 'the two folders share no .glb'; return; }
  $('pick').value = file;
  show(file, v || 'game');
}
for (const v of Object.keys(VIEWS)) {
  const b = document.createElement('button');
  b.textContent = v;
  b.onclick = () => setView(v);
  $('views').append(b, ' ');
}
$('prev').onclick = () => go(-1);
$('next').onclick = () => go(1);
$('pick').onchange = () => { location.hash = '#' + $('pick').value; };
$('wire').onchange = wire;
addEventListener('keydown', (e) => { if (e.key === 'ArrowLeft') go(-1); if (e.key === 'ArrowRight') go(1); });
addEventListener('hashchange', route);

const [a, b] = await Promise.all(dirs.map(names));
files = b.filter((n) => a.includes(n)).sort();
for (const f of files) $('pick').append(new Option(f.replace(/\.glb$/, ''), f));
route();
