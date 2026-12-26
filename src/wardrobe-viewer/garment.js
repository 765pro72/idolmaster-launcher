// This is intentionally a reader for our own exporter's ASCII triangle
// stream only. Never load a path, script or external resource from an FBX.
import * as T from 'three';

function expect(ok, label) {
  if (!ok) throw new Error('Invalid local garment · ' + label);
}
function numbers(text, key) {
  const start = text.indexOf('\n' + key + ': *');
  if (start < 0) return [];
  const countEnd = text.indexOf(' {', start);
  const n = Number(text.slice(start + key.length + 4, countEnd));
  const from = text.indexOf('a:', countEnd);
  const end = text.indexOf('\n}', from);
  expect(Number.isInteger(n) && n >= 0 && n <= 4000000 && from > start && end > from, key);
  const list = JSON.parse('[' + text.slice(from + 2, end) + ']');
  expect(list.length === n, key + ' count');
  return list;
}
function objects(source) {
  expect(source.startsWith('; FBX 7.4.0') && source.includes('Creator: "Actors Unity source"'), 'exporter');
  const table = new Map();
  const marker = /^(Model|Geometry|Material|Texture|Deformer): (\d+), "[^"\n]*?::([^"\n]*)", "([^"\n]*)" \{/gm;
  let match, last;
  while ((match = marker.exec(source))) {
    if (last) last.end = match.index;
    last = { kind:match[1], id:Number(match[2]), name:match[3], type:match[4],
      start:marker.lastIndex, end:source.length, children:[] };
    table.set(last.id, last);
  }
  const pos = source.lastIndexOf('\nConnections: {');
  expect(last && pos > last.start && table.size < 50000, 'connections');
  last.end = pos;
  for (const [,a,b] of source.slice(pos).matchAll(/^C: "(?:OO|OP)",(\d+),(\d+)/gm)) {
    const item = table.get(+a), parent = table.get(+b);
    if (item && parent) {
      parent.children.push(item);
      if (parent.kind === 'Model' && item.kind === 'Model') item.parent = parent;
    }
  }
  return table;
}
const texturePattern = /^[a-zA-Z0-9_ .@()+-]{1,168}\.png$/i;
function textureRef(source, material) {
  const tex = material.children.find(t => t.kind === 'Texture');
  expect(tex, 'missing color');
  const name = /^FileName: "([^"\n]+)"/m.exec(source.slice(tex.start, tex.end))?.[1];
  expect(texturePattern.test(name) && !name.includes('..'), 'local texture');
  return name;
}
function materialFor(texture, mesh) {
  const cut = !/^(face|bodyskin.*|eyesclera_[rl]|mouth_inner|teeth|tongue)$/i.test(mesh);
  const double = /hair|lash|brow|lace|frill|ribbon|skirt|acc|trans|veil|coat|fur/i.test(mesh);
  const Shader=/^(face|faceline|mouth.*|eyelash.*|eyesclera.*|eyebrow.*|tongue|teeth)$/i.test(mesh)
    ? T.MeshBasicMaterial : T.MeshLambertMaterial;
  return new Shader({
    map:texture, side:double ? T.DoubleSide : T.FrontSide,
    alphaTest:cut ? 0.28 : 0, toneMapped:false
  });
}
function boneFor(cluster, rig, model) {
  let node = cluster.children.find(c => c.kind === 'Model');
  for (let depth=0; node && depth<80; depth++, node=node.parent) {
    const i = rig.get(node.name);
    if (i !== undefined) return i;
  }
  // A garment may own secondary bones outside a given actor's hairstyle.
  // The original parent always wins. Use a region only for disconnected chains.
  const role = (model + ' ' + cluster.name).toLowerCase();
  const fallback = /hair|head|acce|eye|lip|hat|face|brow|lash|ear|mouth/.test(role) ? 'Head'
    : /skirt|hem|hip|waist|tail|pants/.test(role) ? 'Hips' : 'Spine2';
  return rig.get(fallback);
}

export async function dress(source, actor, readTexture, register) {
  const objectsById = objects(source), textures = new Map(), meshes = [];
  const rig = new Map(actor.skeleton.bones.map((b,i) => [b.name, i]));
  expect(rig.has('LeftArm') && rig.has('Head') && rig.has('Hips'), 'actor skeleton');
  for (const obj of objectsById.values()) {
    if (obj.kind !== 'Model' || obj.type !== 'Mesh') continue;
    const geo = obj.children.find(c => c.kind === 'Geometry' && c.type === 'Mesh');
    if (!geo) continue;
    const maps = obj.children.filter(c => c.kind === 'Material').map(c => textureRef(source,c));
    expect(maps.length > 0, 'materials');
    for (const name of maps) {
      if (!textures.has(name)) textures.set(name,readTexture(name));
    }
    meshes.push({obj, geo, maps});
  }
  expect(meshes.length && meshes.length < 320, 'meshes');
  const images = new Map();
  await Promise.all(Array.from(textures,async ([name,p]) => {
    const tex = await p;
    tex.colorSpace = T.SRGBColorSpace;
    tex.flipY = false;
    tex.wrapS = tex.wrapT = T.RepeatWrapping;
    tex.anisotropy = 4;
    images.set(name,tex);
  }));
  const margins = [[],[]];
  for (const {obj,geo,maps} of meshes) {
    const spec = source.slice(geo.start, geo.end);
    const xyz = new Float32Array(numbers(spec,'Vertices'));
    const normals = new Float32Array(numbers(spec,'Normals'));
    const uv = new Float32Array(numbers(spec,'UV'));
    const tris = numbers(spec,'PolygonVertexIndex');
    const mat = numbers(spec,'Materials');
    const count = xyz.length/3;
    expect(count > 0 && count*2 === uv.length && tris.length === mat.length*3 && tris.length, 'dimensions');
    const geometry = new T.BufferGeometry();
    const joints = new Uint16Array(4*count);
    const weights = new Float32Array(4*count);
    const used = new Uint8Array(count);
    const skin = geo.children.find(c => c.kind === 'Deformer' && c.type === 'Skin');
    expect(skin, 'skin');
    // Standalone headpieces occasionally re-use a name such as Ribbon_L_A0
    // from a sleeve. A name-only lookup would move half the hat to the arm.
    // Preserve the entire piece on its own authored head attachment.
    const headPiece = maps.some(name=>/^acce_/i.test(name)) &&
      skin.children.some(c=>/^acce(?:_|$)/i.test(c.name)) &&
      !skin.children.some(c=>/^(?:Spine|LeftArm|RightArm|Hips|Neck|LeftLeg|RightLeg)/.test(c.name));
    for (const cluster of skin.children) {
      if (cluster.type !== 'Cluster') continue;
      const body = source.slice(cluster.start, cluster.end);
      const idx = numbers(body, 'Indexes'), val = numbers(body,'Weights');
      expect(idx.length === val.length, 'cluster weights');
      const bone = headPiece ? rig.get('Head') : boneFor(cluster,rig,geo.name);
      for (let i=0;i<idx.length;i++) {
        const v=idx[i], w=val[i];
        if (w<=0) continue;
        expect(Number.isInteger(v) && v>=0 && v<count && w<=1.001 && bone!==undefined, 'bone index');
        const start = v*4;
        let slot = 0;
        while (slot<used[v] && joints[start+slot]!==bone) slot++;
        expect(slot<4, 'four influences');
        if (slot===used[v]) used[v]++;
        joints[start+slot]=bone;
        weights[start+slot]+=w;
      }
    }
    // Unity's SCSP export is +Z forward with the character's left at -X.
    // The companion glTF uses +X left and a top-origin UV coordinate.
    for (let i=0;i<count;i++) {
      xyz[i*3] = -xyz[i*3];
      normals[i*3] = -normals[i*3];
      uv[i*2+1] = 1-uv[i*2+1];
      expect(used[i] > 0, 'unweighted vertex');
      const x=xyz[i*3], y=xyz[i*3+1], z=xyz[i*3+2];
      if (!headPiece && y>.72 && y<.955 && Math.abs(x)<.39 && Math.abs(z)<.14)
        margins[x<0 ? 0 : 1].push(Math.abs(x));
    }
    let group=0;
    for (let i=0;i<mat.length;i++) {
      const k=i*3;
      expect(tris[k]>=0 && tris[k+1]>=0 && tris[k+2]<0 && mat[i]>=0 && mat[i]<maps.length, 'triangle');
      tris[k+2] = -1-tris[k+2];
      expect(Math.max(tris[k],tris[k+1],tris[k+2])<count, 'vertex index');
      if (mat[i]!==mat[i+1]) {
        geometry.addGroup(group*3,(i+1-group)*3,mat[i]);
        group=i+1;
      }
    }
    geometry.setAttribute('position',new T.BufferAttribute(xyz,3));
    if (normals.length===xyz.length) geometry.setAttribute('normal',new T.BufferAttribute(normals,3));
    geometry.setAttribute('uv',new T.BufferAttribute(uv,2));
    geometry.setAttribute('skinIndex',new T.BufferAttribute(joints,4));
    geometry.setAttribute('skinWeight',new T.BufferAttribute(weights,4));
    geometry.setIndex(tris);
    if (!geometry.hasAttribute('normal')) geometry.computeVertexNormals();
    const materials=maps.map(name=>materialFor(images.get(name),obj.name));
    const item = new T.SkinnedMesh(geometry,materials);
    item.name = 'outfit_' + obj.name;
    item.frustumCulled = false;
    item.bind(actor.skeleton,actor.bindMatrix);
    item.normalizeSkinWeights();
    register(item);
  }
  // A few stray frills should not determine where the hands rest.
  return margins.map(xs=>{
    if (xs.length<30) return 0;
    xs.sort((a,b)=>a-b);
    return Math.min(.34,xs[Math.floor(xs.length*.985)]+.034);
  });
}
