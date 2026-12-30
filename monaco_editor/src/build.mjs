// Builds ../static from the official monaco-editor package. Run: npm ci && npm run build
import { build } from "esbuild";
import { copyFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

// Monaco carries its own older copy of DOMPurify. Use the patched one from package.json instead.
let swapped = 0;
const patchedDomPurify = {
  name: "patched-dompurify",
  setup(b) {
    b.onResolve({ filter: /dompurify\/dompurify\.js$/ }, () => {
      swapped++;
      return { path: fileURLToPath(import.meta.resolve("dompurify")) };
    });
  },
};

const shared = { bundle: true, minify: true, format: "iife", target: "es2022", logLevel: "info",
  legalComments: "none" };
await build({ ...shared, entryPoints: { editor: "main.js" }, outdir: "../static",
  loader: { ".ttf": "dataurl" }, plugins: [patchedDomPurify] });
await build({ ...shared, entryPoints: { "editor.worker": "node_modules/monaco-editor/esm/vs/editor/editor.worker.js" },
  outdir: "../static" });
if (!swapped) throw new Error("Monaco's DOMPurify copy was not replaced. Check its new location.");
copyFileSync("node_modules/monaco-editor/LICENSE", "../static/LICENSE.monaco-editor.txt");
copyFileSync("node_modules/monaco-editor/ThirdPartyNotices.txt", "../static/ThirdPartyNotices.monaco-editor.txt");
