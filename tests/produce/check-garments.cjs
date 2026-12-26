// Validate every registered garment against its local companion skeleton.
// No WebGL is created here. ViewportCheck exercises the actual renderer.
const path=require('node:path'), fs=require('node:fs'), Module=require('node:module');
const {Worker,isMainThread,parentPort,workerData}=require('node:worker_threads');
const [desk,modules,nthreads='3']=process.argv.slice(2);
if (isMainThread) {
  const workers=Math.min(8,Math.max(1,Number(nthreads)|0));
  const tasks=JSON.parse(fs.readFileSync(path.join(desk,'local-wardrobe.json'),'utf8')).outfits.filter(x=>x.status==='ready');
  let finished=0, errors=0;
  const src=path.join(__dirname,'../../src/wardrobe-viewer/garment.js');
  const code=require(path.resolve(modules,'esbuild')).buildSync({entryPoints:[src],bundle:true,minify:false,
    external:['three'],format:'cjs',platform:'node',write:false}).outputFiles[0].text;
  for (let w=0;w<workers;w++) {
    const worker=new Worker(__filename,{workerData:{code,desk,modules:path.resolve(modules),
      jobs:tasks.filter((_,i)=>i%workers===w).map(x=>[x.module,x.card.id,x.character])}});
    worker.on('message',({name,why})=>{
      if(why){console.log('FAIL',name,why);errors++;}
      if(++finished%100===0) console.log('Checked',finished);
      if(finished===tasks.length){console.log('Checked',finished,'errors',errors);process.exitCode=errors?1:0;}
    });
  }
} else {
  const {code,desk,modules,jobs}=workerData;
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
  for(const item of roster) {
    const glb=fs.readFileSync(source(item.id).replace(/\.fbx$/,'.glb'));
    const meta=JSON.parse(glb.subarray(20,20+glb.readUInt32LE(12)).toString());
    if(!meta.animations.some(a=>a.name==='stand'))throw Error('missing stand');
    const bones=meta.skins[0].joints.map(j=>{const bone=new T.Bone();bone.name=meta.nodes[j].name;return bone;});
    actors.set(item.character,{skeleton:new T.Skeleton(bones),bindMatrix:new T.Matrix4()});
  }
  async function check(){
    for(const [name,id,char] of jobs) {
      try {
        const full=source(id);
        const read=async n=>{
          if(!fs.existsSync(path.join(path.dirname(full),n)))throw Error(n+' not found');
          return new T.Texture();
        };
        let parts=0;
        await api.exports.dress(fs.readFileSync(full,'utf8'),actors.get(char),read,mesh=>{
          mesh.geometry.computeBoundingBox();
          if (!Number.isFinite(mesh.geometry.boundingBox.max.y))throw Error('nonfinite');
          parts++;
          mesh.geometry.dispose();
          mesh.material.forEach(m=>m.dispose());
        });
        if(!parts)throw Error('no parts');
        parentPort.postMessage({name});
      }catch(e){parentPort.postMessage({name,why:String(e).slice(0,172)});}
    }
  }
  check();
}
