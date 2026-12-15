// 대체 그림 만들기: 실제 style.css의 색으로 앤디를 밝은/어두운 화면에서 한 장씩 렌더링해 webp로 저장한다.
// Playwright(크로미움)가 필요하다. 파일은 디스크에서 바로 넘겨 주므로 서버를 띄우지 않는다.
import { createRequire } from "node:module";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const here = path.dirname(fileURLToPath(import.meta.url));
const staticDir = path.resolve(here, "../../newsradar/static");
const files = {
  "/style.css": ["text/css", path.join(staticDir, "style.css")],
  "/andi/andi.js": ["text/javascript", path.join(staticDir, "andi/andi.js")],
  "/andi/andi.glb": ["model/gltf-binary", path.join(staticDir, "andi/andi.glb")],
};
const page = (theme) => `<!doctype html><html data-theme="${theme}"><head><meta charset="utf-8">
<link rel="stylesheet" href="/style.css"></head><body><div class="viz-root">
<div class="andi-stage" id="stage" style="width:300px;height:400px"></div></div>
<script type="module">
import { mount } from "/andi/andi.js";
const ctl = await mount(document.getElementById("stage"), { src: "/andi/andi.glb", still: true, capture: true });
window.SHOT = ctl.snapshot("image/webp", 0.9);
</script></body></html>`;

const browser = await chromium.launch();
for (const theme of ["light", "dark"]) {
  const p = await browser.newPage({ viewport: { width: 400, height: 500 }, deviceScaleFactor: 1 });
  await p.route("http://andi.local/**", (route) => {
    const u = new URL(route.request().url());
    if (u.pathname === "/") return route.fulfill({ contentType: "text/html", body: page(theme) });
    const f = files[u.pathname];
    return f ? route.fulfill({ contentType: f[0], body: readFileSync(f[1]) }) : route.fulfill({ status: 404, body: "" });
  });
  await p.goto("http://andi.local/");
  const url = await p.waitForFunction(() => window.SHOT, null, { timeout: 30000 }).then((h) => h.jsonValue());
  const out = path.join(staticDir, `andi/andi-${theme}.webp`);
  writeFileSync(out, Buffer.from(url.split(",")[1], "base64"));
  console.log(out, readFileSync(out).length, "bytes");
  await p.close();
}
await browser.close();
