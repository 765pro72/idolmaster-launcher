import * as T from 'three';
import {GLTFLoader} from 'three/addons/loaders/GLTFLoader.js';
import {dress} from './garment.js';

const el = id => document.getElementById(id);
const canvas = el('out');
const tell = obj => window.chrome.webview.postMessage(JSON.stringify(obj));
let renderer;
try {
  renderer = new T.WebGLRenderer({canvas, alpha:true, antialias:true, powerPreference:'low-power'});
} catch (_) {
  tell({event:'error',message:'WebGL 2 不可用'});
  throw new Error('WebGL unavailable');
}
const scene = new T.Scene();
const key=new T.DirectionalLight(0xfffcf8,1.21);
const rim=new T.DirectionalLight(0xffefda,.54);
key.position.set(-.72,1.42,1.3);
rim.position.set(1.3,.95,-1.4);
scene.add(new T.HemisphereLight(0xfffefd,0xf6e3eb,2.25),key,rim);
const camera = new T.OrthographicCamera(-1,1,1,-1,.02,35);
const textureLoader = new T.TextureLoader();
let ticket=0, current=null;
let yaw=0, pitch=0, speed=0, zoom=1, desired=1, close=false;
const reduced=window.matchMedia('(prefers-reduced-motion: reduce)');
const clamp=T.MathUtils.clamp;

function release(model) {
  if (!model) return;
  model.mixer?.stopAllAction();
  model.mixer?.uncacheRoot(model.mixer.getRoot());
  model.root.removeFromParent();
  const geometries=new Set(), materials=new Set(), textures=new Set(), bones=new Set();
  model.root.traverse(x=>{
    if (x.geometry) geometries.add(x.geometry);
    if (x.skeleton) bones.add(x.skeleton);
    for (const m of [x.material].flat()) if (m) materials.add(m);
  });
  for (const m of materials) {
    for (const t of Object.values(m)) if (t?.isTexture) textures.add(t);
    m.dispose();
  }
  for (const i of geometries) i.dispose();
  for (const t of new Set([...textures,...model.extra])) {
    t.source.data?.close?.();
    t.dispose();
  }
  for (const s of bones) s.dispose();
}
function prepare(mesh) {
  const old = mesh.material;
  const original = old.map;
  if (original) original.anisotropy = 4;
  const Shader=/face|mouth|eyelash|eyesclera|eyebrow|tongue|teeth/i.test(mesh.name)
    ? T.MeshBasicMaterial : T.MeshLambertMaterial;
  mesh.material = new Shader({
    map:original, color:old.color, side:old.side,
    alphaTest:old.alphaTest || (old.transparent ? .25 : 0),
    toneMapped:false
  });
  old.dispose();
  mesh.frustumCulled=false;
}
function armClearance(model) {
  if (!model.margins) return;
  const bones=model.actor.skeleton.bones;
  const rigs=[];
  for (const [side,sign,index] of [['Left',1,1],['Right',-1,0]]) {
    const find=part=>bones.find(n=>n.name===side+part);
    const arm=find('Arm'),hand=find('Hand');
    if (!arm || !hand || model.margins[index]<=.198) continue;
    rigs.push({arm,hand,sign,width:model.margins[index],initial:arm.quaternion.clone(),
      parent:new T.Quaternion(),local:new T.Quaternion(),shoulder:new T.Vector3(),wrist:new T.Vector3()});
  }
  model.arms=rigs;
}
const forward=new T.Vector3(0,0,1);
function fitHands(model) {
  if (!model.arms?.length) return;
  model.root.updateMatrixWorld(true);
  for (const r of model.arms) {
    const a=r.shoulder.setFromMatrixPosition(r.arm.matrixWorld);
    const h=r.wrist.setFromMatrixPosition(r.hand.matrixWorld);
    r.initial.copy(r.arm.quaternion);
    // Blend out above the waist. Folded arms, hand waves and other
    // intentional gestures retain the character's own animation.
    const influence=T.MathUtils.smoothstep(a.y-h.y,.20,.36)*
      (1-T.MathUtils.smoothstep(Math.abs(h.z),.15,.27));
    const clearance=Math.max(0,r.width-r.sign*h.x);
    const delta=clamp(clearance/Math.max(a.y-h.y,.22),0,.32)*influence;
    if (delta===0) continue;
    r.arm.parent.getWorldQuaternion(r.parent);
    r.local.setFromAxisAngle(forward,r.sign*delta);
    r.local.multiply(r.parent).premultiply(r.parent.invert());
    r.arm.quaternion.premultiply(r.local);
  }
}
function begin(model) {
  const {mixer, clips}=model;
  const idle = clips.get('stand');
  if (!idle) throw new Error('Missing local stand animation');
  model.idle=mixer.clipAction(idle);
  model.idle.play();
  mixer.setTime(.35);
  armClearance(model);
  fitHands(model);
  model.root.updateMatrixWorld(true);
  model.actor.skeleton.update();
  // Frame the model from real skinned vertices at rest, including shoes and hats.
  const bounds=new T.Box3();
  model.root.traverseVisible(obj=>{
    if (obj.isSkinnedMesh) {obj.computeBoundingBox();bounds.union(obj.boundingBox);}
  });
  if (!Number.isFinite(bounds.max.y) || bounds.max.y - bounds.min.y < .6 ||
      bounds.max.y - bounds.min.y > 3) throw new Error('Invalid posed height');
  model.top=bounds.max.y;
  model.floor=bounds.min.y;
  model.height=model.top-model.floor;
}
function viewButtons() {
  el('all').setAttribute('aria-pressed',String(!close));
  el('bust').setAttribute('aria-pressed',String(close));
}
function frame(half) {
  close=half;
  desired=close ? 1.93 : 1;
  viewButtons();
}
function home() {
  yaw=0; pitch=0; speed=0;
  frame(false);
}
function portrait(model) {
  // Render directly from the posed geometry, so the clothing list shows
  // the garment rather than the same static head on every item.
  const size=176, side=model.height*(model.garment ? .61 : .34);
  const center=model.floor+model.height*(model.garment ? .586 : .853);
  const cam=new T.OrthographicCamera(-side/2,side/2,side/2,-side/2,.02,35);
  cam.position.set(0,center,5);
  cam.lookAt(0,center,0);
  const previous = new T.Vector2();
  renderer.getSize(previous);
  const ratio=renderer.getPixelRatio(), rotation=model.root.rotation.y;
  let url;
  try {
    renderer.setPixelRatio(1);
    renderer.setSize(size,size,false);
    model.root.rotation.y=model.garment ? -.085 : .055;
    renderer.render(scene,cam);
    url=canvas.toDataURL('image/png');
  } finally {
    model.root.rotation.y=rotation;
    renderer.setPixelRatio(ratio);
    renderer.setSize(previous.x,previous.y,false);
  }
  return url;
}
function clearMessage() {
  document.body.classList.remove('waiting');
  el('note').textContent='';
}
async function show(data) {
  const job=++ticket;
  if (data.colors) {
    for (const key of ['paper','ink','sub','red','line','hint'])
      document.documentElement.style.setProperty('--'+key,data.colors[key]);
  }
  if (current && data.id===current.id) {tell({event:'ready',id:current.id});return;}
  const first=!current;
  const changeKind = first || current.garment!==data.garment;
  release(current);current=null;
  document.body.classList.add('waiting');
  el('note').textContent=data.id ? '正在试穿…' : '';
  if (!data.id) return;
  const model={root:new T.Group(), extra:[], id:data.id, garment:data.garment};
  try {
    const prefix='./model/'+data.id+'/';
    const [g, text] = await Promise.all([
      new GLTFLoader().loadAsync(prefix+'actor.glb'),
      data.garment ? fetch(prefix+'garment.fbx').then(r=>{if(!r.ok) throw Error('outfit');return r.text();}) : ''
    ]);
    model.root.add(g.scene);
    if (job!==ticket) { release(model);return; }
    const original=[];
    g.scene.traverse(n=>{if(n.isSkinnedMesh)original.push(n);});
    if (!original.length) throw Error('No skin');
    model.actor=original[0];
    model.clips=new Map(g.animations.map(c=>[c.name,c]));
    if (data.garment) {
      for (const m of original) m.visible=false;
      model.margins=await dress(text,model.actor,async name=>{
        const tex=await textureLoader.loadAsync(prefix+encodeURIComponent(name));
        model.extra.push(tex);
        return tex;
      },mesh=>g.scene.add(mesh));
    } else {
      for (const m of original) prepare(m);
    }
    if (job!==ticket) { release(model);return; }
    model.mixer=new T.AnimationMixer(g.scene);
    begin(model);
    if (changeKind) {
      frame(!data.garment);
      zoom=desired;
    }
    scene.add(model.root);
    current=model;
    el('wave').hidden=!model.clips.has('wave');
    el('happy').hidden=!model.clips.has('happy');
    clearMessage();
    if (data.icon) {
      try { tell({event:'icon',id:data.id,image:portrait(model)}); }
      catch (_) { /* A missing thumbnail does not disable interactive fitting. */ }
    }
    draw(0);
    tell({event:'ready',id:data.id, height:model.height, clips:[...model.clips.keys()]});
  } catch(err) {
    if (current===model) current=null;
    release(model);
    if (job!==ticket) return;
    el('note').textContent='无法载入本地动作';
    tell({event:'error',id:data.id,message:String(err?.message||err?.type||err).slice(0,140)});
  }
}
function react(key) {
  const m=current;
  if (!m || !m.clips.has(key) || m.action) return;
  m.action=m.mixer.clipAction(m.clips.get(key));
  m.action.reset().setLoop(T.LoopOnce,1);
  m.action.clampWhenFinished=true;
  m.action.play();
  m.action.crossFadeFrom(m.idle,.18,false);
  m.returning=false;
}
function draw(dt) {
  if (current) {
    const {root, mixer, action, idle, height, floor}=current;
    // Work in character space, independent of the user's viewing angle.
    root.rotation.y=0;
    for (const r of current.arms||[]) r.arm.quaternion.copy(r.initial);
    if (!reduced.matches || action) mixer.update(dt);
    fitHands(current);
    if (action) {
      if (!current.returning && action.time>=action.getClip().duration-.23) {
        idle.reset().play().crossFadeFrom(action,.22,false);
        current.returning=true;current.left=.23;
      }
      if (current.returning && (current.left-=dt)<=0) {
        action.stop();current.action=null;
      }
    }
    zoom+=(desired-zoom)*(1-Math.exp(-dt*16));
    yaw+=speed*dt;
    speed*=Math.exp(-dt*7);
    const aspect=innerWidth/Math.max(1,innerHeight);
    const span=height*1.135/zoom;
    const focus=floor+height*(.51+.53*(1-1/zoom));
    camera.top=span/2;camera.bottom=-span/2;
    camera.left=-span*aspect/2;camera.right=span*aspect/2;
    camera.position.set(0,focus+Math.sin(pitch)*5,Math.cos(pitch)*5);
    camera.lookAt(0,focus,0);
    camera.updateProjectionMatrix();
    root.rotation.y=yaw;
    el('shadow').style.opacity=String(clamp(1-(zoom-1)*9,0,1));
  }
  renderer.render(scene,camera);
}
let last=performance.now();
function loop(now) {
  const dt=clamp((now-last)*.001,0,.065);
  last=now;
  if (!document.hidden && current) draw(dt);
  requestAnimationFrame(loop);
}
function resize() {
  renderer.setPixelRatio(clamp(devicePixelRatio*1.5,1,2.25));
  renderer.setSize(innerWidth||1,innerHeight||1,false);
  draw(0);
}
let pointer;
canvas.addEventListener('pointerdown',e=>{
  if (e.button!==0) return;
  canvas.setPointerCapture(e.pointerId);
  pointer={x:e.clientX,y:e.clientY,t:e.timeStamp,dist:0,id:e.pointerId};
  speed=0;
});
canvas.addEventListener('pointermove',e=>{
  if (!pointer || e.pointerId!==pointer.id) return;
  const dx=e.clientX-pointer.x, dy=e.clientY-pointer.y;
  pointer.dist+=Math.abs(dx)+Math.abs(dy);
  yaw+=dx*.012;
  pitch=clamp(pitch+dy*.005,-.13,.38);
  speed=clamp(dx*12/Math.max(8,e.timeStamp-pointer.t),-3,3);
  pointer.x=e.clientX;pointer.y=e.clientY;pointer.t=e.timeStamp;
});
canvas.addEventListener('pointerup',e=>{
  if (!pointer || e.pointerId!==pointer.id) return;
  if (pointer.dist<4 && e.detail<2) frame(!close);
  if (e.timeStamp-pointer.t>70) speed=0;
  pointer=null;
});
canvas.addEventListener('pointercancel',()=>{pointer=null;speed=0;});
canvas.addEventListener('dblclick',home);
function magnify(amount) {
  desired=clamp(desired*Math.exp(amount),.92,2.9);
  close=desired>1.35;viewButtons();
}
canvas.addEventListener('wheel',e=>{e.preventDefault();magnify(-e.deltaY*.0012);},{passive:false});
canvas.addEventListener('keydown',e=>{
  const keys={ArrowLeft:()=>yaw-=.18,ArrowRight:()=>yaw+=.18,ArrowUp:()=>magnify(.12),
    ArrowDown:()=>magnify(-.12),'+':()=>magnify(.12),'-':()=>magnify(-.12),Home:home,' ':()=>react('wave')};
  if (Object.hasOwn(keys,e.key)) {e.preventDefault();keys[e.key]();}
});
el('all').onclick=()=>frame(false);
el('bust').onclick=()=>frame(true);
el('home').onclick=home;
el('wave').onclick=()=>react('wave');
el('happy').onclick=()=>react('happy');
window.addEventListener('resize',resize);
window.chrome.webview.addEventListener('message',event=>show(event.data));
canvas.addEventListener('webglcontextlost',e=>{
  e.preventDefault();
  tell({event:'error',id:current?.id,message:'WebGL 上下文已重置'});
});
resize();
requestAnimationFrame(loop);
tell({event:'loaded'});
