// Build from an existing offline node_modules tree. No CDN is used at runtime.
const path = require("node:path");
const fs = require("node:fs");
const deps = path.resolve(process.argv[2]);
const output = path.resolve(process.argv[3]);
const load = name=>require(path.join(deps, name));
if (load("three/package.json").version !== "0.187.0" || load("esbuild/package.json").version !== "0.28.2")
  throw Error("Expected three 0.187.0 and esbuild 0.28.2");
load("esbuild").buildSync({
  entryPoints:[path.join(__dirname,"stage.js")],outfile:path.join(output,"stage.js"),
  bundle:true,minify:true,format:"iife",target:"es2020",legalComments:"eof",
  alias:{"three/addons":path.join(deps,"three","examples","jsm"),three:path.join(deps,"three","build","three.module.js")},nodePaths:[deps]
});
fs.copyFileSync(path.join(deps,"three","LICENSE"),path.join(output,"three-LICENSE.txt"));
fs.copyFileSync(path.join(__dirname,"index.html"),path.join(output,"index.html"));
