// Validate every registered garment against its local companion skeleton.
// No WebGL is created here. ViewportCheck exercises the actual renderer.
const path=require('node:path'), fs=require('node:fs'), Module=require('node:module');
const {Worker,isMainThread,parentPort,workerData}=require('node:worker_threads');
// Optional manifest arguments allow checking a staged refresh without
// replacing the two installed indexes during a running session.
const [desk,modules,nthreads='3',selectedMode='preview',wardrobeIndex,liveIndex]=process.argv.slice(2);
const mode=isMainThread ? selectedMode : workerData.mode;
if (!['preview','live'].includes(mode)) throw Error('Expected preview or live');
if (isMainThread) {
  const workers=Math.min(8,Math.max(1,Number(nthreads)|0));
  const tasks=JSON.parse(fs.readFileSync(wardrobeIndex || path.join(desk,'local-wardrobe.json'),'utf8')).outfits.filter(x=>x.status==='ready');
  if (!tasks.length) throw Error('No ready garments to check');
  if (new Set(tasks.map(row=>row.module)).size!==tasks.length) throw Error('Duplicate garment');
  let finished=0, errors=0;
  process.exitCode=1;
  const src=path.join(__dirname,'../../src/wardrobe-viewer/garment.js');
  const code=require(path.resolve(modules,'esbuild')).buildSync({entryPoints:[src],bundle:true,minify:false,
    external:['three'],format:'cjs',platform:'node',write:false}).outputFiles[0].text;
  for (let w=0;w<workers;w++) {
    const worker=new Worker(__filename,{workerData:{code,desk,mode,liveIndex,modules:path.resolve(modules),
      jobs:tasks.filter((_,i)=>i%workers===w).map(x=>[x.module,x.card.id,x.character,
        !!x.modelOnly && x.styleOwner===x.character])}});
    worker.on('message',({name,why})=>{
      if(why){console.log('FAIL',name,why);errors++;}
      if(++finished%100===0) console.log('Checked',finished);
      if(finished===tasks.length){console.log('Checked',finished,'errors',errors,'mode',mode);process.exitCode=errors?1:0;}
    });
  }
} else {
  const {code,desk,modules,jobs,liveIndex}=workerData;
  process.env.NODE_PATH=modules;
  Module._initPaths();
  const api=new Module('wardrobeTest',module);
  api.filename=__filename;
  api.paths=module.paths;
  api._compile(code,__filename);
  const T=require('three');
  const roster=JSON.parse(fs.readFileSync(path.join(desk,'local-scsp.json'),'utf8')).cards;
  function source(id){return JSON.parse(fs.readFileSync(path.join(desk,'External',id+'.json'),'utf8')).source;}
  const actors=new Map();
  const library=path.resolve(desk,'..','LiveLibrary');
  const mapping=mode==='live' ? JSON.parse(fs.readFileSync(liveIndex || path.join(library,'live-cards.json'),'utf8')).mapping : null;
  function outfit(id, char, name) {
    if (!mapping) return source(id);
    const key=mapping[id];
    if (!/^rig_[a-f0-9]{16}$/.test(key)) throw Error('no LIVE mapping');
    const card=JSON.parse(fs.readFileSync(path.join(library,'External',key+'.json'),'utf8'));
    const model=path.join(library,'ExternalModels',key.slice(4),'SCSP.fbx');
    if (card.localOriginal!==id || card.localModule!==name || card.game!=='SCSP' ||
        !Number.isInteger(card.localSlots) || card.localSlots<0 || card.localSlots>15 ||
        card.localLighting.stage.recipe!=='stage-surfaces-4' ||
        card.localModules[0]!=='m_head_'+String(char).padStart(2,'0') ||
        path.resolve(card.source)!==model) throw Error('wrong LIVE model');
    return model;
  }
  for(const item of roster) {
    const glb=fs.readFileSync(source(item.id).replace(/\.fbx$/,'.glb'));
    const meta=JSON.parse(glb.subarray(20,20+glb.readUInt32LE(12)).toString());
    if(!meta.animations.some(a=>a.name==='stand'))throw Error('missing stand');
    const bones=meta.skins[0].joints.map(j=>{const bone=new T.Bone();bone.name=meta.nodes[j].name;return bone;});
    actors.set(item.character,{skeleton:new T.Skeleton(bones),bindMatrix:new T.Matrix4()});
  }
  async function check(){
    for(const [name,id,char,guest] of jobs) {
      try {
        const full=outfit(id,char,name);
        const read=async n=>{
          if(!fs.existsSync(path.join(path.dirname(full),n)))throw Error(n+' not found');
          return new T.Texture();
        };
        let parts=0;
        const names=new Map();
        if (!actors.has(char) && !guest)
          throw Error('Missing companion skeleton '+char);
        await api.exports.dress(fs.readFileSync(full,'utf8'),actors.get(char)||actors.get(1),read,mesh=>{
          const role=mesh.name.toLowerCase().replace(/^outfit_/,'');
          names.set(role,(names.get(role)||0)+1);
          mesh.geometry.computeBoundingBox();
          if (!Number.isFinite(mesh.geometry.boundingBox.max.y))throw Error('nonfinite');
          parts++;
          mesh.geometry.dispose();
          mesh.material.forEach(m=>m.dispose());
        });
        if(!parts)throw Error('no parts');
        for(const role of ['face','teeth','tongue','mouthline','faceline']) {
          if(names.get(role)!==1)throw Error('Missing or duplicate '+role);
        }
        parentPort.postMessage({name});
      }catch(e){parentPort.postMessage({name,why:String(e).slice(0,172)});}
    }
  }
  check();
}
