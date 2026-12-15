/* ANDI(앤디, AI News Desk Intelligence): '지금 브리핑' 칸의 3D 앵커 봇.
   모델은 "cute robot"(victory_mirosya, CC-BY-4.0)이고, 헤드셋·붐 마이크·넥타이·LED 얼굴은 여기서 코드로 덧붙인다.
   색은 무대 요소의 CSS 변수(--andi-*)에서 읽는다. 밝은/어두운 화면 값은 style.css 한 곳에서 바뀌고, 테마가 바뀌면 다시 칠한다.
   화면 밖·숨은 탭·다른 메뉴에서는 그리지 않고, '동작 줄이기' 설정이면 움직이지 않는 한 장만 그린다. */
import {
  CanvasTexture, CatmullRomCurve3, CircleGeometry, Color, CylinderGeometry, DirectionalLight, ExtrudeGeometry, Group,
  HemisphereLight, Mesh, MeshBasicMaterial, MeshPhysicalMaterial, MeshStandardMaterial, PerspectiveCamera, Scene,
  Shape, SphereGeometry, SRGBColorSpace, TorusGeometry, TubeGeometry, Vector3, WebGLRenderer,
} from "three";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

// 모델 좌표(얼굴이 +X, 위가 +Y): 몸통은 중심 (0, 1.23, 0), 반지름 0.856인 공이고 얼굴 화면은 x=0.47의 원판이다
const BODY_Y = 1.23;
const FACE = { x: 0.4712, r: 0.53 };
const FRAME_MS = 1000 / 30; // 30fps면 충분하다
const TAU = Math.PI * 2;

/* 상태마다 얼굴에 띄우는 영어(5×7 점 글꼴, 한 줄 4자 이하라야 작은 얼굴에서도 읽힌다) */
const WORDS = {
  hello: ["HI!"],
  tuning: ["TUNE", "IN"],
  onair: ["ON", "AIR"],
  quiet: ["NO", "NEWS"],
  standby: ["SOON"],
  late: ["LATE"],
  fresh: ["NEW!"], // 새 브리핑이 왔는데 아직 듣지 않음
};
const GLYPHS = {
  A: "01110 10001 10001 11111 10001 10001 10001", B: "11110 10001 10001 11110 10001 10001 11110",
  C: "01110 10001 10000 10000 10000 10001 01110", D: "11100 10010 10001 10001 10001 10010 11100",
  E: "11111 10000 10000 11110 10000 10000 11111", F: "11111 10000 10000 11110 10000 10000 10000",
  G: "01110 10001 10000 10111 10001 10001 01111", H: "10001 10001 10001 11111 10001 10001 10001",
  I: "01110 00100 00100 00100 00100 00100 01110", K: "10001 10010 10100 11000 10100 10010 10001",
  L: "10000 10000 10000 10000 10000 10000 11111", M: "10001 11011 10101 10101 10001 10001 10001",
  N: "10001 10001 11001 10101 10011 10001 10001", O: "01110 10001 10001 10001 10001 10001 01110",
  P: "11110 10001 10001 11110 10000 10000 10000", R: "11110 10001 10001 11110 10100 10010 10001",
  S: "01111 10000 10000 01110 00001 00001 11110", T: "11111 00100 00100 00100 00100 00100 00100",
  U: "10001 10001 10001 10001 10001 10001 01110", V: "10001 10001 10001 10001 10001 01010 00100",
  W: "10001 10001 10001 10101 10101 10101 01010", Y: "10001 10001 01010 00100 00100 00100 00100",
  Z: "11111 00001 00010 00100 01000 10000 11111", "!": "00100 00100 00100 00100 00100 00000 00100",
  "?": "01110 10001 00001 00010 00100 00000 00100", " ": "00000 00000 00000 00000 00000 00000 00000",
};
const glyph = (ch) => (GLYPHS[ch] || GLYPHS["?"]).split(" ");

/* 색 이름 → CSS 변수와 기본값(변수가 없을 때). 값은 style.css의 .andi-stage에서 정한다 */
const PALETTE = {
  body: ["--andi-body", "#dbe5f1"], trim: ["--andi-trim", "#2f3a48"], tie: ["--andi-tie", "#285388"],
  screen: ["--andi-screen", "#0e1520"], led: ["--andi-led", "#9fd0ff"], glow: ["--andi-glow", "#5f9ee8"],
  rim: ["--andi-rim", "#9fc3ef"], ground: ["--andi-ground", "#9aa6b5"], light: ["--andi-light", "1"],
  shadow: ["--andi-shadow", "#1c2a3d"], shadowA: ["--andi-shadow-a", "0.2"],
};

const rand = (a, b) => a + Math.random() * (b - a);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const ease = (k, dt) => 1 - Math.exp(-k * dt);
const smooth = (x) => { const v = clamp(x, 0, 1); return v * v * (3 - 2 * v); };
// a~b초 동안 0에서 1로 올라 머물다가 다시 0으로(r: 오르내리는 몫)
function hold(e, a, b, r = 0.35) {
  const s = (e - a) / (b - a);
  if (s <= 0 || s >= 1) return 0;
  return s < r ? smooth(s / r) : s > 1 - r ? smooth((1 - s) / r) : 1;
}
const angDiff = (a, b) => Math.atan2(Math.sin(a - b), Math.cos(a - b)); // b에서 a로 가는 가장 짧은 각
const HOME = -Math.PI / 2; // 이 방향이면 얼굴(+X)이 카메라를 본다

/* 발 묶음(신발 껍데기·밑창 두 메시)은 한 덩어리라, 왼발·오른발 섬으로 나눠 따로 디딜 수 있게 한다.
   두 섬은 모델 z ≈ -0.28, +0.22에 떨어져 있다. 위치는 turn 기준으로 구워 넣고, 각 발의 바닥 가운데를 축으로 둔다. */
function splitFeet(node) {
  if (!node) return [];
  const halves = [[], []];
  const box = [[Infinity, Infinity, Infinity, -Infinity, -Infinity], [Infinity, Infinity, Infinity, -Infinity, -Infinity]];
  node.updateMatrixWorld(true);
  node.traverse((o) => {
    if (!o.isMesh) return;
    const g = o.geometry.clone().applyMatrix4(o.matrixWorld);
    const pos = g.attributes.position;
    const idx = g.index ? g.index.array : Array.from({ length: pos.count }, (_, i) => i);
    const sides = [[], []];
    for (let i = 0; i + 2 < idx.length; i += 3) {
      const tri = [idx[i], idx[i + 1], idx[i + 2]];
      const k = (pos.getZ(tri[0]) + pos.getZ(tri[1]) + pos.getZ(tri[2])) / 3 < -0.03 ? 0 : 1;
      sides[k].push(...tri);
      for (const v of tri) {
        const b = box[k];
        b[0] = Math.min(b[0], pos.getX(v)); b[3] = Math.max(b[3], pos.getX(v));
        b[1] = Math.min(b[1], pos.getY(v));
        b[2] = Math.min(b[2], pos.getZ(v)); b[4] = Math.max(b[4], pos.getZ(v));
      }
    }
    sides.forEach((s, k) => {
      if (!s.length) return;
      const part = g.clone();
      part.setIndex(s);
      halves[k].push(new Mesh(part, o.material));
    });
    g.dispose();
    o.geometry.dispose();
  });
  node.parent?.remove(node);
  return halves.filter((h) => h.length).map((meshes, k) => {
    const b = box[k];
    const foot = new Group();
    foot.position.set((b[0] + b[3]) / 2, b[1], (b[2] + b[4]) / 2);
    foot.userData.rest = foot.position.clone();
    const xz = [];
    for (const m of meshes) {
      m.geometry.translate(-foot.position.x, -foot.position.y, -foot.position.z);
      foot.add(m);
      const pos = m.geometry.attributes.position, used = new Set(m.geometry.index.array);
      for (const v of used) xz.push(pos.getX(v), pos.getZ(v));
    }
    foot.userData.xz = Float32Array.from(xz); // 몸을 돌릴 때 발끝이 카메라 쪽으로 얼마나 나오는지 재는 데 쓴다
    return foot;
  });
}

/* 얼굴(256×256 캔버스): 화면 바탕, 눈, 점 글자, 지지직 화면을 그린다. 캔버스 1px = 원판 0.53/128 */
function makeFace() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 256;
  const ctx = canvas.getContext("2d");
  const tex = new CanvasTexture(canvas);
  tex.colorSpace = SRGBColorSpace;

  function backdrop(c) {
    ctx.clearRect(0, 0, 256, 256);
    ctx.save();
    ctx.beginPath(); ctx.arc(128, 128, 128, 0, TAU); ctx.clip();
    ctx.fillStyle = c.screen; ctx.fillRect(0, 0, 256, 256);
    const g = ctx.createRadialGradient(128, 136, 10, 128, 128, 132); // 화면 가운데가 살짝 밝은 모니터
    g.addColorStop(0, withAlpha(c.led, 0.1)); g.addColorStop(1, withAlpha(c.led, 0));
    ctx.fillStyle = g; ctx.fillRect(0, 0, 256, 256);
    ctx.fillStyle = withAlpha("#000000", 0.18); // 방송 모니터 주사선
    for (let y = 1; y < 256; y += 4) ctx.fillRect(0, y, 256, 1.4);
    ctx.restore();
  }
  function gloss() { // 왼쪽 위 유리 반사
    ctx.save();
    ctx.beginPath(); ctx.arc(128, 128, 128, 0, TAU); ctx.clip();
    ctx.strokeStyle = "rgba(255,255,255,0.10)"; ctx.lineWidth = 10; ctx.lineCap = "round";
    ctx.beginPath(); ctx.arc(128, 128, 104, Math.PI * 1.08, Math.PI * 1.42); ctx.stroke();
    ctx.restore();
  }
  function eyes(c, e) {
    ctx.save();
    ctx.shadowColor = c.led; ctx.shadowBlur = 16;
    ctx.fillStyle = c.led; ctx.strokeStyle = c.led;
    const cx = 128 + e.x * 22, cy = 130 + e.y * 16;
    for (const side of [-1, 1]) {
      const x = cx + side * 36;
      if (e.happy > 0.5) { // ^ ^ 웃는 눈
        ctx.lineWidth = 15; ctx.lineCap = "round"; ctx.lineJoin = "round";
        ctx.beginPath(); ctx.moveTo(x - 20, cy + 10); ctx.lineTo(x, cy - 14); ctx.lineTo(x + 20, cy + 10); ctx.stroke();
        continue;
      }
      const w = 40 * (1 + 0.06 * e.wide);
      const full = 80 * (1 + 0.1 * e.wide) * e.lid;
      const hgt = Math.max(7, full * (1 - 0.92 * e.blink));
      pill(ctx, x - w / 2, cy - hgt / 2 + (80 - full) * 0.3, w, hgt);
      ctx.fill();
    }
    ctx.restore();
  }
  function text(c, lines) {
    const width = Math.max(...lines.map((l) => l.length)) * 6 - 1;
    const height = lines.length * 7 + (lines.length - 1) * 3;
    const p = Math.min(204 / width, 180 / height, Math.sqrt((224 * 224) / (width * width + height * height)));
    const x0 = 128 - (width * p) / 2, y0 = 130 - (height * p) / 2;
    ctx.save();
    ctx.fillStyle = withAlpha(c.led, 0.09); // 꺼진 LED 칸
    for (let r = 0; r < height; r++) for (let q = 0; q < width; q++) dot(ctx, x0 + (q + 0.5) * p, y0 + (r + 0.5) * p, p * 0.36);
    ctx.fillStyle = c.led; ctx.shadowColor = c.led; ctx.shadowBlur = p * 1.1;
    lines.forEach((line, li) => {
      const off = ((width - (line.length * 6 - 1)) / 2) | 0;
      [...line].forEach((ch, ci) => {
        glyph(ch).forEach((row, r) => {
          for (let q = 0; q < 5; q++) {
            if (row[q] !== "1") continue;
            dot(ctx, x0 + (off + ci * 6 + q + 0.5) * p, y0 + (li * 10 + r + 0.5) * p, p * 0.42);
          }
        });
      });
    });
    ctx.restore();
  }
  function noise(c) {
    ctx.save();
    for (let i = 0; i < 520; i++) {
      ctx.fillStyle = withAlpha(c.led, Math.random() * 0.7);
      ctx.fillRect(Math.random() * 256, Math.random() * 256, 5, 2 + Math.random() * 3);
    }
    ctx.restore();
  }
  function content(c, f) {
    if (f.mode === "text") text(c, f.lines);
    else if (f.mode === "noise") noise(c);
    else eyes(c, f.eyes);
  }
  /* f: { mode, lines, eyes, prev: 앞 화면(바뀌는 중일 때), wipe: 0~1 } */
  function draw(c, f) {
    backdrop(c);
    ctx.save();
    ctx.beginPath(); ctx.arc(128, 128, 128, 0, TAU); ctx.clip();
    if (f.prev && f.wipe < 1) { // 위에서 아래로 훑으며 새 화면으로
      const edge = f.wipe * 256;
      ctx.save(); ctx.beginPath(); ctx.rect(0, 0, 256, edge); ctx.clip(); content(c, f); ctx.restore();
      ctx.save(); ctx.beginPath(); ctx.rect(0, edge, 256, 256 - edge); ctx.clip(); content(c, f.prev); ctx.restore();
      ctx.fillStyle = withAlpha(c.led, 0.55); ctx.fillRect(0, edge - 1.5, 256, 3);
    } else content(c, f);
    ctx.restore();
    gloss();
    tex.needsUpdate = true;
  }
  return { tex, draw, dispose: () => tex.dispose() };
}

function pill(ctx, x, y, w, h) {
  const r = Math.min(w, h) / 2;
  ctx.beginPath();
  ctx.moveTo(x + r, y); ctx.lineTo(x + w - r, y); ctx.arc(x + w - r, y + r, r, -Math.PI / 2, 0);
  ctx.lineTo(x + w, y + h - r); ctx.arc(x + w - r, y + h - r, r, 0, Math.PI / 2);
  ctx.lineTo(x + r, y + h); ctx.arc(x + r, y + h - r, r, Math.PI / 2, Math.PI);
  ctx.lineTo(x, y + r); ctx.arc(x + r, y + r, r, Math.PI, Math.PI * 1.5);
  ctx.closePath();
}
function dot(ctx, x, y, r) { ctx.beginPath(); ctx.arc(x, y, r, 0, TAU); ctx.fill(); }
function withAlpha(css, a) {
  const c = new Color(css);
  return `rgba(${Math.round(c.r * 255)},${Math.round(c.g * 255)},${Math.round(c.b * 255)},${a})`;
}

/* 넥타이: 매듭과 날을 앞에서 본 모양(가로 = 모델 Z, 세로 = 모델 Y)으로 그려 살짝 두께를 준다 */
function tieGeometry() {
  const knot = new Shape();
  knot.moveTo(-0.085, 0.05); knot.lineTo(0.085, 0.05); knot.lineTo(0.05, -0.05); knot.lineTo(-0.05, -0.05); knot.closePath();
  const blade = new Shape();
  blade.moveTo(-0.045, -0.045); blade.lineTo(0.045, -0.045); blade.lineTo(0.085, -0.25);
  blade.lineTo(0, -0.33); blade.lineTo(-0.085, -0.25); blade.closePath();
  const opt = { depth: 0.025, bevelEnabled: true, bevelThickness: 0.012, bevelSize: 0.012, bevelSegments: 2, curveSegments: 4 };
  return { knot: new ExtrudeGeometry(knot, opt), blade: new ExtrudeGeometry(blade, opt) };
}

export async function mount(stage, options = {}) {
  const still = Boolean(options.still);
  const reduced = still || matchMedia("(prefers-reduced-motion: reduce)").matches;
  const canvas = document.createElement("canvas");
  canvas.className = "andi-canvas";
  const renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "low-power",
    preserveDrawingBuffer: Boolean(options.capture) });
  renderer.setClearColor(0x000000, 0);
  renderer.outputColorSpace = SRGBColorSpace;

  const scene = new Scene();
  const camera = new PerspectiveCamera(24, 1, 0.1, 30);
  const hemi = new HemisphereLight(0xffffff, 0x888888, 1.1);
  const key = new DirectionalLight(0xffffff, 2.0);
  key.position.set(2.5, 4.2, 5);
  const rim = new DirectionalLight(0xffffff, 1.3);
  rim.position.set(-4, 2.5, -3.5);
  scene.add(hemi, key, rim);

  let gltf;
  try {
    gltf = await new GLTFLoader().loadAsync(String(options.src || new URL("andi.glb", import.meta.url)));
  } catch (err) {
    renderer.dispose();
    throw err;
  }
  const model = gltf.scene;
  model.updateMatrixWorld(true);

  // 몸(머리) 묶음은 숨쉬고 고개를 돌리고, 발은 바닥에 둔다. turn 묶음째로 무대 위를 걸어 다닌다
  const turn = new Group();
  const pivot = new Group();
  const head = new Group();
  pivot.position.set(0, BODY_Y, 0);
  head.position.set(0, -BODY_Y, 0);
  pivot.rotation.order = "YZX";
  pivot.add(head);
  head.add(model);
  turn.add(pivot);
  turn.updateMatrixWorld(true);
  const soles = splitFeet(model.getObjectByName("Cube002_1"));
  soles.forEach((f) => turn.add(f));
  const frontReach = soles.length ? feetReach(HOME) : 0; // 정면으로 섰을 때 발끝이 나온 곳
  turn.rotation.y = HOME; // 얼굴(+X)이 카메라를 보게
  scene.add(turn);

  const mats = {
    body: new MeshPhysicalMaterial({ roughness: 0.34, metalness: 0, clearcoat: 0.7, clearcoatRoughness: 0.22 }),
    trim: new MeshStandardMaterial({ roughness: 0.45, metalness: 0.15 }),
    tie: new MeshPhysicalMaterial({ roughness: 0.5, metalness: 0, sheen: 0.6, sheenRoughness: 0.6 }),
    glow: new MeshBasicMaterial(),
    face: null,
  };
  const oldMats = new Set();
  turn.traverse((o) => { // 발은 이미 모델에서 떼어 turn에 붙였으니 turn 전체를 돈다
    if (!o.isMesh) return;
    oldMats.add(o.material);
    const name = o.material.name;
    if (name === "BODY") o.material = mats.body;
    else if (name === "GLOW") o.material = mats.glow;
    else if (name === "Material.001") o.material = mats.trim; // 발바닥
    else if (name === "EYES" || name === "SCREEN") o.visible = false; // 눈과 화면은 LED 얼굴이 대신한다
  });
  oldMats.forEach((m) => m.dispose());

  // LED 얼굴
  const face = makeFace();
  mats.face = new MeshBasicMaterial({ map: face.tex });
  const faceMesh = new Mesh(new CircleGeometry(FACE.r, 64), mats.face);
  faceMesh.position.set(FACE.x, BODY_Y, 0);
  faceMesh.rotation.y = Math.PI / 2;
  head.add(faceMesh);

  // 헤드셋: 머리 위 밴드, 양쪽 귀덮개(왼쪽은 원래 귀 원판을 감싼다), 오른쪽에서 입가로 오는 붐 마이크
  const geoms = [];
  const keep = (g) => { geoms.push(g); return g; };
  const band = new Mesh(keep(new TorusGeometry(0.9, 0.042, 12, 56, Math.PI)), mats.trim);
  band.position.set(-0.02, BODY_Y, 0);
  band.rotation.y = Math.PI / 2;
  head.add(band);
  const cupGeo = keep(new CylinderGeometry(0.2, 0.2, 0.11, 32));
  const ringGeo = keep(new TorusGeometry(0.205, 0.045, 10, 36));
  const ring = new Mesh(ringGeo, mats.trim); // 원래 귀 원판(+Z) 둘레
  ring.position.set(0.005, BODY_Y, 0.86);
  head.add(ring);
  const cup = new Mesh(cupGeo, mats.trim); // 반대쪽(-Z) 귀덮개
  cup.rotation.x = Math.PI / 2;
  cup.position.set(0.005, BODY_Y, -0.875);
  head.add(cup);
  const cupLight = new Mesh(keep(new CircleGeometry(0.13, 28)), mats.glow);
  cupLight.position.set(0.005, BODY_Y, -0.932);
  cupLight.rotation.y = Math.PI;
  head.add(cupLight);
  const boom = new CatmullRomCurve3([
    new Vector3(0.12, 1.12, -0.93), new Vector3(0.42, 0.88, -0.86), new Vector3(0.64, 0.66, -0.6), new Vector3(0.74, 0.55, -0.34),
  ]);
  head.add(new Mesh(keep(new TubeGeometry(boom, 24, 0.022, 8, false)), mats.trim));
  const micTip = new Mesh(keep(new SphereGeometry(0.05, 18, 12)), mats.glow);
  micTip.position.set(0.745, 0.545, -0.325);
  head.add(micTip);

  // 넥타이: 얼굴 아래 턱에 매듭, 몸통과 발 사이로 늘어진다
  const tg = tieGeometry();
  keep(tg.knot); keep(tg.blade);
  const tie = new Group();
  tie.add(new Mesh(tg.knot, mats.tie), new Mesh(tg.blade, mats.tie));
  tie.position.set(0.47, 0.47, 0);
  tie.rotation.set(0, Math.PI / 2, 0);
  tie.rotation.order = "YXZ";
  tie.rotateX(-0.12);
  head.add(tie);

  // 바닥 그림자: 뛰어오르면 작고 옅어진다
  const shadowCanvas = document.createElement("canvas");
  shadowCanvas.width = shadowCanvas.height = 64;
  const sctx = shadowCanvas.getContext("2d");
  const sg = sctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  sg.addColorStop(0, "rgba(255,255,255,1)"); sg.addColorStop(0.55, "rgba(255,255,255,0.55)"); sg.addColorStop(1, "rgba(255,255,255,0)");
  sctx.fillStyle = sg; sctx.fillRect(0, 0, 64, 64);
  const shadowTex = new CanvasTexture(shadowCanvas);
  mats.shadow = new MeshBasicMaterial({ map: shadowTex, transparent: true, depthWrite: false });
  const shadow = new Mesh(keep(new CircleGeometry(0.62, 32)), mats.shadow);
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = 0.004;
  shadow.renderOrder = -1;
  turn.add(shadow);

  // 색: CSS 변수에서 읽어 칠한다(테마가 바뀌면 다시)
  let colors = {};
  let shadowAlpha = 0.2;
  function applyColors() {
    const cs = getComputedStyle(stage);
    for (const [k, [name, fb]] of Object.entries(PALETTE)) colors[k] = cs.getPropertyValue(name).trim() || fb;
    const lit = clamp(Number.parseFloat(colors.light) || 1, 0.4, 1.6);
    mats.body.color.set(colors.body);
    mats.trim.color.set(colors.trim);
    mats.tie.color.set(colors.tie);
    mats.tie.sheenColor = new Color(colors.tie).lerp(new Color("#ffffff"), 0.35);
    mats.glow.color.set(colors.glow);
    mats.shadow.color.set(colors.shadow);
    shadowAlpha = clamp(Number.parseFloat(colors.shadowA) || 0.2, 0, 1);
    mats.shadow.opacity = shadowAlpha;
    hemi.groundColor.set(colors.ground);
    hemi.intensity = 1.1 * lit;
    key.intensity = 2.0 * lit;
    rim.color.set(colors.rim);
    rim.intensity = 1.3 * lit;
    dirty = true;
  }

  // 카메라: 발끝부터 헤드셋 위까지(점프할 여유 포함) 무대에 꼭 맞게
  const view = { d: 6, half: 0.21 };
  function fit(w, h) {
    camera.aspect = w / h;
    const half = Math.tan((camera.fov * Math.PI) / 360);
    const needH = 1.2 / half; // 높이 2.4의 절반
    const needW = 1.02 / (half * camera.aspect);
    const d = Math.max(needH, needW) * 1.02;
    view.d = d; view.half = half;
    const lookY = 1.12;
    camera.position.set(0, lookY + d * Math.sin(0.1), d * Math.cos(0.1));
    camera.lookAt(0, lookY, 0);
    camera.updateProjectionMatrix();
  }
  function resize() {
    const w = Math.max(1, stage.clientWidth), h = Math.max(1, stage.clientHeight);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(w, h, false);
    fit(w, h);
    dirty = true;
  }

  // ---- 움직임 상태 ----
  const now0 = performance.now() / 1000;
  const live = {
    state: null, queue: [], show: null, prev: null, wipeAt: -1, nextWordAt: Infinity,
    blinkAt: now0 + rand(1.5, 3.5), blinkT: -1, doubleBlink: false,
    gaze: { x: 0, y: 0 }, target: { x: 0, y: 0 }, eyes: { x: 0, y: 0 }, pointerAt: -1e9, glanceAt: now0 + 2,
    hover: 0, hoverTarget: 0, happyUntil: 0, talkUntil: 0, hopAt: -1, lid: 1, lookUntil: 0, look: { x: 0, y: 0 },
  };
  // 혼자 있을 때 몸짓. walk: 무대 바닥 위 자리(x 오른쪽+, z 카메라 쪽+)와 몸 방향, 걸을 길(plan)
  const walk = { x: 0, z: 0, yaw: HOME, plan: [], amt: 0, speed: 0, phase: 0, fast: false };
  const act = { name: null, at: 0, dur: 0, stopAt: -1, cues: [], last: null, nextAt: now0 + rand(8, 12) };
  const pose = { y: 0, sq: 0, rx: 0, ry: 0, rz: 0, gaze: null, tap: [0, 0] };
  const pointer = { x: 0, y: 0 };
  let dirty = true;

  function wordFace(name) {
    return name === "late" ? { mode: "noise" } : { mode: "text", lines: WORDS[name] || WORDS.onair };
  }
  function showNext(t) {
    const item = live.queue.shift();
    live.prev = live.show || { mode: "eyes", eyes: eyeState() };
    live.show = item ? { ...item, until: t + item.dur } : null;
    live.wipeAt = t;
    dirty = true;
  }
  function eyeState() {
    const happy = live.happyUntil > performance.now() / 1000 ? 1 : 0;
    return { x: live.eyes.x, y: live.eyes.y, blink: blinkAmount(), happy, wide: live.hover, lid: live.lid };
  }
  function blinkAmount() {
    if (live.blinkT < 0) return 0;
    const u = (performance.now() / 1000 - live.blinkT) / 0.2; // 원래 모델 깜빡임 곡선을 0.2초로
    return u >= 1 ? 0 : Math.sin(Math.PI * u);
  }
  function hop(t) { if (!reduced) live.hopAt = t; }

  function setState(name) {
    if (!WORDS[name] || name === live.state) return;
    const first = live.state === null;
    live.state = name;
    if (reduced) { dirty = true; render(); return; }
    const t = performance.now() / 1000;
    settle(t);
    live.queue = [];
    if (first) live.queue.push({ mode: "text", lines: WORDS.hello, dur: 1.3 });
    if (name === "late") live.queue.push({ mode: "noise", dur: 0.5 });
    live.queue.push({ ...wordFace(name === "late" ? "late_text" : name), lines: WORDS[name], mode: "text", dur: 3.2 });
    showNext(t);
    hop(t);
    live.nextWordAt = t + rand(15, 22);
  }
  function poke() { // 무대를 누르면: 깡충 뛰고 웃는다(걷던 중이면 가운데로 돌아온다)
    const t = performance.now() / 1000;
    settle(t);
    hop(t);
    live.happyUntil = t + 1.2;
    if (live.show) { live.queue = []; live.show = null; live.prev = null; }
    dirty = true;
    if (reduced) render();
  }
  function talk(seconds) {
    const t = performance.now() / 1000;
    live.talkUntil = t + seconds;
    if (seconds > 0) settle(t);
  }
  // 잠깐 화면의 어느 쪽을 본다(x: 오른쪽 +, y: 아래 +, -1~1)
  function look(x, y, seconds = 1.2) {
    live.look = { x: clamp(x, -1, 1), y: clamp(y, -1, 1) };
    live.lookUntil = performance.now() / 1000 + seconds;
  }

  // ---- 한 장 그리기 ----
  function faceSpec(t) {
    if (reduced) return live.state && !still ? { mode: "text", lines: WORDS[live.state] } : { mode: "eyes", eyes: eyeState() };
    const cur = live.show || { mode: "eyes", eyes: eyeState() };
    if (cur.mode === "eyes") cur.eyes = eyeState();
    const wipe = live.wipeAt < 0 ? 1 : clamp((t - live.wipeAt) / 0.28, 0, 1);
    const prev = live.prev && live.prev.mode === "eyes" ? { mode: "eyes", eyes: eyeState() } : live.prev;
    return { ...cur, prev: wipe < 1 ? prev : null, wipe };
  }
  function render() {
    face.draw(colors, faceSpec(performance.now() / 1000));
    renderer.render(scene, camera);
    dirty = false;
  }

  // ---- 혼자 있을 때 몸짓 ----
  // 무대 폭에 꼭 맞춰 찍기 때문에 옆으로는 여유가 거의 없다. 그래서 산책은 무대 안쪽(뒤)으로 걸어 들어갔다가 나온다.
  // 깊이 z에서 몸(헤드셋 귀덮개까지 반폭 약 0.95)이 무대 옆 가장자리에 닿지 않고 움직일 수 있는 가로 폭
  function roomX(z) { return Math.max(0, (view.d - z) * view.half * camera.aspect * 0.97 - 1.0); }
  // 발(바닥 높이)이 카메라 쪽으로 가장 많이 나온 곳의 z. 무대 아래 가장자리는 정면으로 선 발끝에 맞춰 찍혀 있다
  function feetReach(yaw) {
    const c = Math.cos(yaw), s = Math.sin(yaw);
    let reach = -Infinity;
    for (const f of soles) {
      const xz = f.userData.xz;
      for (let i = 0; i < xz.length; i += 2) {
        const z = -(f.position.x + xz[i]) * s + (f.position.z + xz[i + 1]) * c;
        if (z > reach) reach = z;
      }
    }
    return reach;
  }
  const away = () => Math.hypot(walk.x, walk.z) > 0.01 || Math.abs(angDiff(HOME, walk.yaw)) > 0.01;
  function strollPlan() {
    const side = Math.random() < 0.5 ? -1 : 1;
    const wide = roomX(0) > 0.4; // 가로로 넓은 무대면 옆으로도 거닌다
    const z1 = -rand(0.75, 1.1);
    const p1 = { x: side * Math.min(roomX(z1), wide ? 1.3 : 0.6) * rand(0.75, 1), z: z1 };
    const plan = [p1, { yaw: HOME }, { wait: rand(1.4, 2.4) }]; // 안쪽에서 돌아서서 잠깐 둘러본다
    const z2 = -rand(0.3, 0.7);
    const p2 = { x: -side * Math.min(roomX(z2), 1.1) * rand(0.6, 1), z: z2 };
    if (Math.abs(p2.x - p1.x) > 0.5) plan.push(p2);
    plan.push({ x: 0, z: 0 }, { yaw: HOME });
    return plan;
  }
  // 말을 하거나 눌리면 하던 몸짓을 그치고, 걷던 중이면 가운데(책상)로 서둘러 돌아온다
  function settle(t) {
    act.nextAt = Math.max(act.nextAt, t + rand(10, 16));
    if (act.name && act.name !== "stroll" && act.stopAt < 0) act.stopAt = t;
    if (walk.plan.length || away()) {
      walk.plan = [{ x: 0, z: 0 }, { yaw: HOME }];
      walk.fast = true;
      act.name = "stroll"; act.cues = []; act.stopAt = -1;
    }
  }
  function startAct(t) {
    const bag = [["stroll", 4], ["stretch", 3], ["look", 2], ["hum", 2]].filter(([n]) => n !== act.last);
    let r = Math.random() * bag.reduce((sum, [, w]) => sum + w, 0);
    let name = bag[0][0];
    for (const [n, w] of bag) { r -= w; if (r < 0) { name = n; break; } }
    Object.assign(act, { name, at: t, stopAt: -1, cues: [] });
    if (name === "stroll") { walk.plan = strollPlan(); walk.fast = false; act.dur = Infinity; }
    else if (name === "stretch") { // 몸 풀기: 옆구리 왼쪽·오른쪽, 기지개, 부르르, 허리 돌리기, 깡충
      act.dur = 6.9;
      act.cues = [[3.0, (n) => { live.happyUntil = n + 1.7; }], [6.4, (n) => { hop(n); live.happyUntil = n + 0.9; }]];
    } else if (name === "look") { // 두리번: 왼쪽, 오른쪽, 위를 보고 갸웃
      act.dur = 3.8;
      act.cues = [[0, () => look(-0.9, 0.05, 1.0)], [1.15, () => look(0.9, 0.1, 1.1)], [2.45, () => look(0.15, -0.6, 0.9)]];
    } else { // 흥얼: 눈웃음으로 좌우로 흔들며 발장단
      act.dur = 4.6;
      act.cues = [[0, (n) => { live.happyUntil = n + 4.3; }]];
    }
  }
  function endAct(t) {
    act.last = act.name;
    act.name = null;
    act.nextAt = t + rand(9, 16);
    walk.fast = false;
  }
  // 걸을 길을 한 마디씩: 그 자리로 몸을 돌려(제자리걸음) 걸어가거나, 서서 기다리거나, 정한 쪽으로 돈다
  function walkStep(dt) {
    const seg = walk.plan[0];
    let go = 0, stepping = false;
    if (seg && seg.wait != null) {
      seg.wait -= dt;
      if (seg.wait <= 0) walk.plan.shift();
    } else if (seg) {
      let want = seg.yaw ?? walk.yaw, dx = 0, dz = 0, dist = 0;
      if (seg.yaw == null) {
        const lim = roomX(seg.z);
        dx = clamp(seg.x, -lim, lim) - walk.x; dz = seg.z - walk.z; dist = Math.hypot(dx, dz);
        if (dist > 0.012) want = Math.atan2(-dz, dx);
      }
      const diff = angDiff(want, walk.yaw);
      const turnMax = (walk.fast ? 3.6 : 2.4) * dt;
      walk.yaw += clamp(diff, -turnMax, turnMax);
      stepping = Math.abs(diff) > 0.015 || dist > 0.012;
      if (dist > 0.012) {
        // 안쪽(뒤)으로 갈 때는 돌아서면서 벌써 물러난다: 제자리에서 등을 돌리면 헤드셋 끝이 무대 옆에 닿는다
        const turning = clamp(1 - Math.abs(diff) / 0.7, dz < -0.05 ? 0.4 : 0, 1);
        go = (walk.fast ? 0.8 : 0.42) * turning * clamp(dist / 0.12 + 0.3, 0, 1);
        walk.speed += (go - walk.speed) * ease(8, dt);
        const s = Math.min(dist, walk.speed * dt);
        walk.x += (dx / dist) * s; walk.z += (dz / dist) * s;
      } else if (seg.yaw == null || Math.abs(diff) < 0.015) {
        if (seg.yaw == null) { walk.x += dx; walk.z += dz; }
        walk.plan.shift();
      }
    }
    if (!go) walk.speed += (0 - walk.speed) * ease(8, dt);
    walk.yaw = angDiff(walk.yaw, 0);
    const lim = roomX(walk.z) + 0.02; // 무대 크기가 바뀌면 안쪽으로 살짝 당긴다
    if (Math.abs(walk.x) > lim) walk.x += (clamp(walk.x, -lim, lim) - walk.x) * ease(6, dt);
    walk.amt += ((stepping ? 1 : 0) - walk.amt) * ease(stepping ? 9 : 5, dt);
    if (walk.amt > 0.01) walk.phase = (walk.phase + dt * (walk.fast ? 1.55 : 1.15)) % 1; // 한 바퀴에 두 걸음
  }
  // 지금 몸짓이 몸·발에 더할 양(pose)을 정한다
  function moves(t, dt, talking) {
    pose.y = pose.sq = pose.rx = pose.ry = pose.rz = 0;
    pose.tap[0] = pose.tap[1] = 0;
    pose.gaze = null;
    if (!act.name && t >= act.nextAt) {
      if (live.state && !talking && live.hopAt < 0 && !live.hoverTarget && t >= live.lookUntil) startAct(t);
      else act.nextAt = t + 1.5;
    }
    walkStep(dt);
    if (walk.amt > 0.3) pose.gaze = { x: 0, y: 0.25 }; // 걸을 때는 발치 앞을 본다
    if (!act.name) return;
    const e = t - act.at;
    while (act.cues.length && e >= act.cues[0][0]) act.cues.shift()[1](t);
    if (act.name === "stroll") {
      if (!walk.plan.length && walk.amt < 0.04 && walk.speed < 0.01) endAct(t);
      return;
    }
    let k = act.stopAt >= 0 ? 1 - (t - act.stopAt) / 0.35 : 1;
    if (k <= 0 || e >= act.dur) { endAct(t); return; }
    k *= smooth(e / 0.4) * smooth((act.dur - e) / 0.4);
    if (act.name === "stretch") {
      const l = hold(e, 0.2, 1.5), r = hold(e, 1.6, 2.9), up = hold(e, 3.0, 4.5, 0.3), tw = hold(e, 5.0, 6.4, 0.15);
      pose.rx = 0.2 * (l - r); // 옆구리 늘이기: 기운 반대쪽 발을 살짝 든다
      pose.tap[0] = 0.03 * l; pose.tap[1] = 0.03 * r;
      pose.y = 0.075 * up; pose.sq = 0.07 * up; pose.rz = 0.08 * up; // 기지개: 길쭉해지며 위를 본다
      if (up > 0.05) pose.gaze = { x: 0, y: -0.7 };
      if (e > 4.5 && e < 4.95) pose.rx += 0.03 * Math.sin(e * 55) * (1 - (e - 4.5) / 0.45); // 부르르
      pose.ry = 0.34 * Math.sin((TAU * (e - 5.0)) / 0.7) * tw; // 허리 돌리기
    } else if (act.name === "look") {
      pose.ry = 0.15 * live.gaze.x; // 고개를 더 크게 돌린다
      pose.rx = 0.12 * hold(e, 2.35, 3.6);
    } else {
      const w = Math.sin((TAU * e) / 1.1);
      pose.rx = 0.1 * w;
      pose.y = 0.016 * Math.abs(w);
      pose.rz = 0.035 * Math.sin((TAU * e) / 0.55);
      pose.tap[0] = 0.035 * Math.max(0, w); pose.tap[1] = 0.035 * Math.max(0, -w);
    }
    pose.y *= k; pose.sq *= k; pose.rx *= k; pose.ry *= k; pose.rz *= k;
    pose.tap[0] *= k; pose.tap[1] *= k;
  }

  function step(t, dt) {
    // 얼굴 순서: 글자를 띄웠다가 눈으로 돌아오고, 가끔 상태 글자를 다시 띄운다
    if (live.show && t >= live.show.until) showNext(t);
    if (!live.show && live.queue.length) showNext(t);
    if (!live.show && live.state && t >= live.nextWordAt) {
      live.queue.push({ mode: "text", lines: WORDS[live.state], dur: 2.6 });
      live.nextWordAt = t + rand(16, 26);
    }
    // 깜빡임(가끔 두 번)
    if (t >= live.blinkAt) {
      live.blinkT = t;
      live.doubleBlink = !live.doubleBlink && Math.random() < 0.25;
      live.blinkAt = t + (live.doubleBlink ? 0.28 : rand(2.4, 5.8));
    }
    // 몸짓(산책·몸 풀기 등)
    const talking = t < live.talkUntil;
    moves(t, dt, talking);
    // 시선: 커서가 움직이면 커서를, 가만히 있으면 이따금 여기저기(브리핑 줄 쪽, 보는 사람)를 본다
    if (pose.gaze) {
      live.target.x = pose.gaze.x;
      live.target.y = pose.gaze.y;
    } else if (t < live.lookUntil) {
      live.target.x = live.look.x;
      live.target.y = live.look.y;
    } else if (t - live.pointerAt < 3.5) {
      const r = stage.getBoundingClientRect();
      const cx = r.left + r.width / 2, cy = r.top + r.height * 0.45;
      live.target.x = clamp((pointer.x - cx) / Math.max(240, window.innerWidth * 0.35), -1, 1);
      live.target.y = clamp((pointer.y - cy) / Math.max(200, window.innerHeight * 0.4), -1, 1);
    } else if (t >= live.glanceAt) {
      const spots = [[0, 0], [0, 0], [0.55, 0.45], [0.8, 0.1], [-0.5, -0.2], [0.3, 0.8], [-0.2, 0.35]];
      const [x, y] = spots[(Math.random() * spots.length) | 0];
      live.target.x = x + rand(-0.1, 0.1);
      live.target.y = y + rand(-0.1, 0.1);
      live.glanceAt = t + rand(1.6, 4.2);
    }
    live.gaze.x += (live.target.x - live.gaze.x) * ease(4, dt);
    live.gaze.y += (live.target.y - live.gaze.y) * ease(4, dt);
    live.eyes.x += (live.target.x - live.eyes.x) * ease(12, dt);
    live.eyes.y += (live.target.y - live.eyes.y) * ease(12, dt);
    live.hover += (live.hoverTarget - live.hover) * ease(8, dt);
    // 조용할 때는 가끔 졸린 눈
    const sleepy = live.state === "quiet" && Math.sin(t * 0.35) > 0.6 ? 0.55 : 1;
    live.lid += (sleepy - live.lid) * ease(3, dt);
    if (talking) live.eyes.y += Math.sin(t * 18) * 0.04;

    // 몸: 숨쉬기, 고개 돌리기·끄덕임·갸웃, 점프
    const breath = Math.sin((t * TAU) / 3.4);
    let y = 0.016 * breath, sq = 0.008 * breath;
    if (live.hopAt >= 0) {
      const u = (t - live.hopAt) / 0.56;
      if (u >= 1) live.hopAt = -1;
      else if (u < 0.14) sq += -0.07 * Math.sin((Math.PI * u) / 0.14);
      else if (u < 0.86) { const v = (u - 0.14) / 0.72; y += 0.1 * Math.sin(Math.PI * v); sq += 0.03 * Math.sin(Math.PI * v); }
      else sq += -0.05 * Math.sin((Math.PI * (u - 0.86)) / 0.14);
    }
    const lift = clamp(y / 0.1, 0, 1); // 그림자는 점프만 따른다
    // 걸음: 한 바퀴(phase 0~1)에 두 걸음. 디딘 발 쪽으로 뒤뚱, 걸음마다 살짝 솟고, 걷는 쪽으로 몸을 숙인다
    const wa = walk.amt, ph = walk.phase;
    y += pose.y + 0.02 * wa * Math.abs(Math.sin(TAU * ph));
    sq += pose.sq;
    pivot.position.y = BODY_Y + y;
    shadow.scale.set(0.82 * (1 - 0.25 * lift), 1.3 * (1 - 0.25 * lift), 1);
    mats.shadow.opacity = shadowAlpha * (1 - 0.45 * lift);
    pivot.scale.set(1 - sq * 0.5, 1 + sq, 1 - sq * 0.5);
    const gz = 1 - 0.85 * wa; // 걷는 동안에는 커서 쪽으로 고개를 덜 돌린다
    pivot.rotation.y = live.gaze.x * 0.42 * gz + pose.ry;
    pivot.rotation.z = -live.gaze.y * 0.2 * gz + (talking ? Math.sin(t * 9) * 0.025 : 0) + pose.rz
      - 0.07 * clamp(walk.speed / 0.42, 0, 1);
    pivot.rotation.x = 0.05 * Math.sin(t * 0.6) - live.gaze.x * 0.06 * gz + pose.rx + 0.06 * wa * Math.sin(TAU * ph);
    turn.rotation.y = walk.yaw;
    // 발: 든 발은 앞으로 내딛고(발끝을 들며), 디딘 발은 몸이 나아가는 만큼 뒤로 민다
    const stride = (walk.speed / (walk.fast ? 1.55 : 1.15)) * 0.5;
    soles.forEach((f, k) => {
      const p = (ph + k * 0.5) % 1;
      const s = p < 0.5 ? p * 2 : p * 2 - 1;
      const up = p < 0.5 ? Math.sin(Math.PI * s) : 0;
      const fwd = p < 0.5 ? -Math.cos(Math.PI * s) : Math.cos(Math.PI * s);
      const rest = f.userData.rest;
      f.position.set(rest.x + fwd * stride * 0.5, rest.y + up * 0.06 * wa + pose.tap[k], rest.z);
      f.rotation.z = 0.18 * up * wa + 1.5 * pose.tap[k];
    });
    // 몸을 비스듬히 돌리거나 발을 앞으로 내디디면 발끝이 무대 아래로 나간다: 그만큼 한 발 물러선 자리에 그린다
    const zr = soles.length ? Math.min(walk.z, frontReach - feetReach(walk.yaw)) : walk.z;
    turn.position.set(walk.x, 0, zr);
    // 방송 중이면 마이크 끝과 귀 불빛이 천천히 숨쉰다
    const pulse = live.state === "onair" || live.state === "fresh" ? 0.78 + 0.22 * Math.sin(t * TAU * 0.9) : 0.6;
    mats.glow.color.set(colors.glow).multiplyScalar(talking ? 1.15 : pulse + 0.25);
  }

  // ---- 돌리기: 보일 때만 ----
  let visible = true, raf = 0, last = 0, lastT = performance.now() / 1000, stopped = false;
  function frame(ms) {
    raf = 0;
    if (stopped || reduced || !visible || document.hidden) return;
    raf = requestAnimationFrame(frame);
    if (ms - last < FRAME_MS - 2) return;
    last = ms;
    const t = ms / 1000;
    const dt = Math.min(0.1, t - lastT);
    lastT = t;
    step(t, dt);
    render();
  }
  function wake() {
    if (reduced) { if (dirty && visible) render(); return; }
    if (!raf && visible && !document.hidden && !stopped) { lastT = performance.now() / 1000; raf = requestAnimationFrame(frame); }
  }

  const io = new IntersectionObserver((entries) => { visible = entries.some((e) => e.isIntersecting); wake(); });
  io.observe(stage);
  const ro = new ResizeObserver(() => { resize(); if (reduced) render(); });
  ro.observe(stage);
  const onVis = () => wake();
  const onMove = (e) => { pointer.x = e.clientX; pointer.y = e.clientY; live.pointerAt = performance.now() / 1000; };
  const onEnter = () => { live.hoverTarget = 1; };
  const onLeave = () => { live.hoverTarget = 0; };
  const onClick = () => poke();
  document.addEventListener("visibilitychange", onVis);
  if (!reduced) window.addEventListener("pointermove", onMove, { passive: true });
  stage.addEventListener("pointerenter", onEnter);
  stage.addEventListener("pointerleave", onLeave);
  stage.addEventListener("click", onClick);
  const darkQuery = matchMedia("(prefers-color-scheme: dark)");
  const onTheme = () => { applyColors(); if (reduced) render(); };
  darkQuery.addEventListener("change", onTheme);
  const mo = new MutationObserver(onTheme);
  mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class"] });
  const onLost = (e) => { e.preventDefault(); stage.classList.remove("is-live"); stopped = true; };
  canvas.addEventListener("webglcontextlost", onLost);

  applyColors();
  resize();
  stage.appendChild(canvas);
  render();
  stage.classList.add("is-live");
  wake();

  return {
    setState,
    poke,
    talk,
    look,
    get state() { return live.state; },
    snapshot: (type = "image/webp", quality = 0.92) => { render(); return canvas.toDataURL(type, quality); },
    destroy() {
      stopped = true;
      if (raf) cancelAnimationFrame(raf);
      io.disconnect(); ro.disconnect(); mo.disconnect();
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("pointermove", onMove);
      stage.removeEventListener("pointerenter", onEnter);
      stage.removeEventListener("pointerleave", onLeave);
      stage.removeEventListener("click", onClick);
      darkQuery.removeEventListener("change", onTheme);
      canvas.removeEventListener("webglcontextlost", onLost);
      geoms.forEach((g) => g.dispose());
      model.traverse((o) => { if (o.isMesh) o.geometry.dispose(); });
      soles.forEach((f) => f.traverse((o) => { if (o.isMesh) o.geometry.dispose(); }));
      faceMesh.geometry.dispose();
      Object.values(mats).forEach((m) => m && m.dispose());
      face.dispose();
      shadowTex.dispose();
      renderer.dispose();
      stage.classList.remove("is-live");
      canvas.remove();
    },
  };
}
