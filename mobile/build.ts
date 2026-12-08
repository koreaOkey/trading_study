// bun run build.ts → dist/ (index.html with content-hashed app.js / styles.css).
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";

const out = "dist";
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
const result = await Bun.build({
  entrypoints: ["src/main.ts"],
  target: "browser",
  format: "iife",
  minify: true,
  sourcemap: "none",
  conditions: ["production"],
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
});
if (!result.success) {
  for (const log of result.logs) console.error(log);
  process.exit(1);
}
const js = await result.outputs[0]!.text();
const css = readFileSync("src/styles.css", "utf8");
const hash = (text: string) => new Bun.CryptoHasher("sha1").update(text).digest("hex").slice(0, 10);
const jsName = `app.${hash(js)}.js`;
const cssName = `styles.${hash(css)}.css`;
writeFileSync(`${out}/${jsName}`, js);
writeFileSync(`${out}/${cssName}`, css);
writeFileSync(
  `${out}/index.html`,
  readFileSync("index.html", "utf8").replace("__JS__", jsName).replace("__CSS__", cssName),
);
cpSync("public", out, { recursive: true });
// Lightweight Charts is Apache-2.0: ship its license/notice with the bundle.
cpSync("node_modules/lightweight-charts/LICENSE", `${out}/LICENSE-lightweight-charts.txt`);
console.log(`dist/${jsName} ${(js.length / 1024).toFixed(0)} KiB, dist/${cssName}`);
