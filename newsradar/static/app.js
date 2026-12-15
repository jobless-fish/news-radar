// news-radar 대시보드(화면 이름 NewsRom : ANDI). 외부 라이브러리 없이 표와 SVG를 직접 그린다.
// 개요의 AI 브리핑 앵커 앤디(3D)만 andi/andi.js(three.js 포함)를 무대가 보일 때 따로 받는다.
// 기사 제목·링크·오류 문구는 밖에서 온 데이터라 textContent로만 넣고, 링크는 서버가 거른 http/https만 쓴다.
// 화면은 왼쪽 메뉴로 고른다: 개요(한 화면에 전체 흐름), HOT 이슈, 카테고리 HOT, 이슈 흐름, 언론사별 보도, 수집 상태.

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";
const KST_OFFSET = 9 * 3600; // 한국은 일광 절약 시간이 없어 늘 UTC+9
const HOUR = 3600;
// 정적 사이트: news-radar site가 넣은 meta가 있으면 API 대신 미리 만든 JSON 파일을 읽는다.
// 값은 수집 간격(초). 지난 시각 보기는 없다.
const STATIC_META = document.querySelector('meta[name="newsradar-static"]');
const STATIC = STATIC_META ? Number(STATIC_META.content) || 900 : 0;
const AI_EVERY = Number(document.querySelector('meta[name="newsradar-ai-every"]')?.content) || 0;
// 상시 서버용 정적 파일: 수집은 서버의 run이 계속 하고, 화면 파일은 STATIC초마다 다시 만든다
const LIVE = Boolean(document.querySelector('meta[name="newsradar-live"]'));
const REFRESH_MS = STATIC && !LIVE ? 120_000 : 60_000;
const num = new Intl.NumberFormat("ko-KR");
const UNCLASSIFIED = "분류 없음";
// 카테고리 순서와 색 번호는 고정: 순위가 바뀌어도 색은 카테고리를 따라간다 (c1~c7, 분류 없음은 c0)
const CAT_ORDER = ["정치", "경제", "사회", "국제", "IT·과학", "문화·연예", "스포츠"];
const catClass = (c) => `c${CAT_ORDER.indexOf(c) + 1}`;
// HOT 이슈의 상세 상자: 순위표를 다시 그릴 때마다 고른 묶음 아래로 옮겨 붙인다
const hotDetail = $("hot-detail");
const hotStory = $("hot-story");

const VIEWS = {
  overview: { title: "개요" },
  hot: { title: "HOT 이슈" },
  category: { title: "카테고리 HOT" },
  flow: { title: "이슈 흐름" },
  outlets: { title: "언론사별 보도" },
  feeds: { title: "수집 상태" },
};

const state = {
  view: "overview",
  live: true,
  at: null,
  hours: 6,
  selected: null,
  autoSelected: true,
  hotOpen: true, // HOT 이슈에서 고른 묶음의 상세를 펼쳤는지
  reveal: false, // 고른 줄을 HOT 순위표 칸 안에서 보이게 옮겨야 하는지
  storyPending: null,
  only: "all", // HOT 이슈: all | issue
  cat: null, // HOT 이슈: 고른 카테고리
  data: null,
  story: null,
  latest: null, // 실시간으로 받은 가장 최근 기준 시각 (슬라이더 오른쪽 끝)
  tables: { timeline: false, activity: false, category: false },
  seq: 0,
  storySeq: 0,
  error: null,
};

/* ---------- 요소 만들기 ---------- */

function setAttrs(el, attrs) {
  if (!attrs) return;
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "text") el.textContent = String(v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
}
function addKids(el, kids) {
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : String(c)); // 문자열은 글자로만 들어간다
  }
  return el;
}
const h = (tag, attrs, ...kids) => {
  const el = document.createElement(tag);
  setAttrs(el, attrs);
  return addKids(el, kids);
};
const s = (tag, attrs, ...kids) => {
  const el = document.createElementNS(SVG_NS, tag);
  setAttrs(el, attrs);
  return addKids(el, kids);
};

/* ---------- 시각과 숫자 ---------- */

const pad = (n) => String(n).padStart(2, "0");
function kst(t) {
  const d = new Date((t + KST_OFFSET) * 1000);
  return { mo: d.getUTCMonth() + 1, d: d.getUTCDate(), h: d.getUTCHours(), mi: d.getUTCMinutes() };
}
const hm = (t) => (t == null ? "–" : `${pad(kst(t).h)}:${pad(kst(t).mi)}`);
const day = (t) => `${kst(t).mo}월 ${kst(t).d}일`;
const full = (t) => (t == null ? "–" : `${day(t)} ${hm(t)}`);
const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
function dur(sec) {
  if (sec == null) return "–";
  if (sec < 60) return `${Math.round(sec)}초`;
  const min = Math.round(sec / 60);
  if (min < 60) return `${min}분`;
  const hh = Math.floor(min / 60);
  const mm = min % 60;
  return mm ? `${hh}시간 ${mm}분` : `${hh}시간`;
}
function ago(t, now) {
  if (t == null) return "기록 없음";
  const d = now - t;
  return d < 60 ? "방금" : `${dur(d)} 전`;
}

// 눈금: KST 정각·정분에 맞춘다. 폭에 따라 5분부터 6시간까지 고른다.
const STEPS = [300, 600, 900, 1800, 3600, 7200, 10800, 21600];
function timeTicks(t0, t1, width) {
  const want = Math.max(2, Math.floor(width / 72));
  const step = STEPS.find((st) => (t1 - t0) / st <= want) ?? STEPS[STEPS.length - 1];
  const out = [];
  for (let t = Math.ceil((t0 + KST_OFFSET) / step) * step - KST_OFFSET; t <= t1; t += step) out.push(t);
  return out;
}
function tickLabel(t) {
  const k = kst(t);
  return k.h === 0 && k.mi === 0 ? `${k.mo}/${k.d}` : hm(t);
}

/* ---------- 말풍선: 값이 먼저, 설명은 뒤 ---------- */

const tip = $("tip");
function showTip(lines, x, y) {
  const shown = lines.filter(Boolean);
  if (!shown.length) {
    hideTip();
    return;
  }
  tip.replaceChildren(...shown.map(([cls, text]) => h("div", { class: cls, text })));
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  let left = x + 14;
  let top = y + 14;
  if (left + r.width > innerWidth - 8) left = x - r.width - 14;
  if (top + r.height > innerHeight - 8) top = y - r.height - 14;
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.max(8, top)}px`;
}
function hideTip() {
  tip.hidden = true;
}
// 마우스를 올리거나 키보드로 초점을 옮기면 같은 내용을 보여 준다
function bindTip(el, linesFor) {
  el.addEventListener("pointermove", (e) => showTip(linesFor(e), e.clientX, e.clientY));
  el.addEventListener("pointerleave", hideTip);
  el.addEventListener("focus", () => {
    const r = el.getBoundingClientRect();
    showTip(linesFor(null), r.left + r.width / 2, r.top + r.height / 2);
  });
  el.addEventListener("blur", hideTip);
}
const V = (text) => ["tip-value", text];
const T = (text) => ["tip-title", text];
const L = (text) => ["tip-label", text];

/* ---------- 불러오기 ---------- */

async function getJSON(url) {
  const res = await fetch(url, { cache: "no-store" });
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function load() {
  const seq = ++state.seq;
  document.body.classList.add("loading"); // 새 값이 올 때까지 이전 화면을 흐리게 둔다
  const q = new URLSearchParams({ hours: state.hours });
  if (!state.live && state.at != null) q.set("at", state.at);
  try {
    const data = await getJSON(STATIC ? `data/overview-${state.hours}.json` : `/api/overview?${q}`);
    if (data == null) throw new Error("데이터 파일이 없습니다");
    if (seq !== state.seq) return;
    state.error = null;
    state.data = data;
    state.at = data.at;
    if (state.live) state.latest = data.at;
    const ids = new Set([
      ...data.board.rows.map((r) => r.story_id),
      ...data.timeline.stories.map((r) => r.story_id),
      ...(data.categories?.rows ?? []).flatMap((r) => r.top.map((t) => t.story_id)),
    ]);
    if (state.selected == null || (!ids.has(state.selected) && state.autoSelected)) {
      state.selected = data.board.rows[0]?.story_id ?? data.timeline.stories.at(-1)?.story_id ?? null;
      state.autoSelected = true;
    }
    if (state.story?.story_id !== state.selected) state.storyPending = state.selected;
    renderAll();
    await loadStory();
  } catch (e) {
    if (seq !== state.seq) return;
    state.error = e.message || String(e);
    renderBanner();
  } finally {
    if (seq === state.seq) document.body.classList.remove("loading");
  }
}

async function loadStory() {
  const seq = ++state.storySeq;
  const id = state.selected;
  if (id == null || !state.data) {
    state.story = null;
  } else if (state.story?.story_id !== id || state.story?.at !== state.data.at) {
    state.storyPending = id;
    try {
      const story = await getJSON(STATIC
        ? `data/story/${encodeURIComponent(id)}.json`
        : `/api/story/${encodeURIComponent(id)}?at=${state.data.at}`);
      if (seq !== state.storySeq) return;
      state.story = story;
    } catch {
      if (seq !== state.storySeq) return;
      state.story = null;
    }
    state.storyPending = null;
  }
  renderStories();
}

function select(id, view, over = {}) {
  const same = id === state.selected && !state.autoSelected;
  state.hotOpen = (view ?? state.view) === "hot" && same && state.view === "hot" ? !state.hotOpen : true;
  state.selected = id;
  state.autoSelected = false;
  state.reveal = true;
  if (view && view !== state.view) {
    go(view, over);
  } else {
    writeHash();
    renderSelection();
  }
  revealSelected();
  loadStory();
}

/* ---------- 주소에 보기 상태를 남겨 그대로 공유할 수 있게 ---------- */

function hashFor(over = {}) {
  const st = { ...state, ...over };
  const q = new URLSearchParams();
  if (st.view !== "overview") q.set("v", st.view);
  if (!st.live && st.at != null) q.set("at", st.at);
  if (st.hours !== 6) q.set("hours", st.hours);
  if (st.selected != null && !st.autoSelected) q.set("story", st.selected);
  if (st.view === "hot" && st.only !== "all") q.set("only", st.only);
  if (st.view === "hot" && st.cat) q.set("cat", st.cat);
  const hash = q.toString();
  return hash ? `#${hash}` : location.pathname + location.search;
}
// 돌아오면 다시 불러와야 하는지(범위·기준 시각이 바뀌었는지) 알려 준다
function readHash() {
  const before = `${state.hours}|${state.live}|${state.at}`;
  const q = new URLSearchParams(location.hash.slice(1));
  state.view = VIEWS[q.get("v")] ? q.get("v") : "overview";
  const hours = Number(q.get("hours"));
  state.hours = [3, 6, 12, 24].includes(hours) ? hours : 6;
  const at = Number(q.get("at"));
  if (!STATIC && Number.isInteger(at) && at > 0) {
    state.live = false;
    state.at = at;
  } else {
    state.live = true;
  }
  const story = Number(q.get("story"));
  if (Number.isInteger(story) && story > 0) {
    state.reveal = state.reveal || state.selected !== story;
    state.selected = story;
    state.autoSelected = false;
  }
  state.only = q.get("only") === "issue" ? "issue" : "all";
  state.cat = q.get("cat") || null;
  return before !== `${state.hours}|${state.live}|${state.at}`;
}
function writeHash() {
  history.replaceState(null, "", hashFor());
}
function go(view, over = {}) {
  Object.assign(state, over, { view });
  history.pushState(null, "", hashFor());
  hideTip();
  renderAll();
  for (const el of [$("main"), ...document.querySelectorAll("main .scroll")]) el.scrollTop = 0; // 새 화면은 맨 위부터
  renderStories();
  $("main").focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

// HOT 순위표는 카드 안에서 스크롤된다: 고른 줄과 펼친 상세가 보이도록 그 칸만 옮긴다
function revealSelected() {
  const box = $("hot-board");
  if (state.view !== "hot" || box.scrollHeight <= box.clientHeight + 1) return;
  if (hotDetail.classList.contains("loose") && !hotDetail.hidden) {
    box.scrollTop = 0;
    return;
  }
  const row = box.querySelector(":scope > table > tbody > tr.selected");
  if (!row) return;
  const head = box.querySelector(":scope > table > thead")?.getBoundingClientRect().height ?? 0;
  const b = box.getBoundingClientRect();
  const r = row.getBoundingClientRect();
  const top = b.top + head;
  // 상세를 펼쳤으면 그 줄을 칸 맨 위로(상세는 칸 높이만큼 길다), 접었으면 줄만 보이게
  const end = hotDetail.hidden ? r.bottom : hotDetail.getBoundingClientRect().bottom;
  if (r.top < top || end > b.bottom) box.scrollTop += hotDetail.hidden && r.top >= top ? end - b.bottom + 4 : r.top - top - 2;
}

// 3·6·12·24시간이 바꾸는 것: 그래프의 가로(시간) 범위뿐. 순위와 숫자 칸은 늘 최근 1시간
const RANGE_HELP = {
  overview: (n) => [`아래 '카테고리 흐름' 그래프를 지난 ${n}시간으로 그립니다.`,
    "요약 숫자·HOT 이슈 TOP 5·카테고리 비중은 늘 최근 1시간 기준입니다."],
  hot: (n) => [`'화제도 추이' 칸의 작은 그래프를 지난 ${n}시간으로 그립니다.`,
    "순위·출처 수·화제도는 늘 최근 1시간 기준입니다."],
  category: (n) => [`카드마다 있는 기사 수 막대를 지난 ${n}시간으로 그립니다.`,
    "화제도 비중·이슈·묶음 수는 늘 최근 1시간 기준입니다."],
  flow: (n) => [`지난 ${n}시간 동안 이슈였던 구간을 그립니다.`],
  outlets: (n) => [`지난 ${n}시간을 정시마다 나눠 언론사별 기사 수를 셉니다.`],
};
function rangeHelp() {
  return RANGE_HELP[state.view]?.(state.hours) ?? [];
}

/* ---------- 그리기 ---------- */

function renderAll() {
  if (state.data) noteBrief();
  renderChrome();
  renderBanner();
  if (!state.data) return;
  renderView();
}

function renderChrome() {
  const v = VIEWS[state.view];
  document.title = pageTitle();
  $("page-title").textContent = v.title;
  for (const sec of document.querySelectorAll(".view")) sec.hidden = sec.dataset.view !== state.view;
  $("foot").hidden = state.view === "overview"; // 개요는 한 화면에 들어오게: 판정 규칙은 '지금 이슈' 칸에 마우스를 올리면 보인다
  $("brand-link").href = hashFor({ view: "overview" }); // 이름·로고는 언제나 개요로
  $("now-hot").hidden = state.view !== "overview" || !state.data;
  for (const a of document.querySelectorAll("#nav a[data-view]")) {
    a.href = hashFor({ view: a.dataset.view });
    if (a.dataset.view === state.view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  for (const a of document.querySelectorAll("[data-go]")) a.href = hashFor({ view: a.dataset.go });
  for (const b of document.querySelectorAll("[data-hours]")) {
    b.setAttribute("aria-pressed", String(Number(b.dataset.hours) === state.hours));
  }
  $("hours-filter").hidden = !RANGE_HELP[state.view];
  $("hours-help").textContent = rangeHelp().join(" ");
  const d = state.data;
  if (!d) return;
  const asof = `${full(d.at)} 기준`;
  $("asof").textContent = asof;
  const late = STATIC && Math.floor(Date.now() / 1000) - d.at > staleAfter();
  const aiEvery = AI_EVERY && d.ai?.seen ? ` · AI 요약 ${Math.round(AI_EVERY / 60)}분마다` : "";
  const mode = LIVE ? `실시간 수집 · 화면 ${Math.round(STATIC / 60)}분마다 갱신${aiEvery}`
    : STATIC ? `자동 갱신 데모 · ${Math.round(STATIC / 60)}분마다 수집${aiEvery}`
    : state.live ? "실시간 · 1분마다 갱신" : "지난 시각 보기";
  $("mode").textContent = mode;
  $("mobile-asof").textContent = `${asof} · ${mode}`;
  $("status-dot").className = `status-dot${!state.live ? " replay" : late ? " late" : ""}`;
  $("now").setAttribute("aria-pressed", String(state.live));
  $("replay-note").hidden = state.live;
  const slider = $("at");
  const first = d.bounds.first ?? d.at;
  const max = Math.max(state.latest ?? 0, d.bounds.last ?? 0, d.at);
  slider.min = String(first - (first % 300));
  slider.max = String(max);
  slider.value = String(d.at);
  $("at-out").textContent = full(d.at);
  const p = d.params;
  $("rule").textContent = ruleText(p);
  const issues = d.summary.issues;
  $("nav-hot").textContent = issues;
  $("nav-hot").hidden = !issues;
  $("nav-hot").title = `이슈 ${issues}개`;
  const bad = d.feeds.filter((f) => f.enabled && f.state !== "ok").length;
  $("nav-feeds").textContent = bad;
  $("nav-feeds").hidden = !bad;
  $("nav-feeds").title = `정상이 아닌 피드 ${bad}곳`;
}

function renderView() {
  const v = state.view;
  if (v === "overview") {
    renderKpis();
    renderBrief();
    renderTop5();
    renderWave();
  } else if (v === "hot") {
    renderHotFilters();
    renderHotBoard();
  } else if (v === "category") {
    renderCategories();
  } else if (v === "flow") {
    renderTimeline($("flow-timeline"), $("flow-sub"), { table: state.tables.timeline });
  } else if (v === "outlets") {
    renderActivity();
  } else if (v === "feeds") {
    renderFeeds();
  }
}

// 고른 묶음이 바뀌었을 때: 강조만 다시
function renderSelection() {
  if (!state.data) return;
  if (state.view === "hot") {
    renderHotBoard();
  } else if (state.view === "flow") {
    renderTimeline($("flow-timeline"), $("flow-sub"), { table: state.tables.timeline });
  }
}
function renderStories() {
  if (!state.data) return;
  if (state.view === "hot" && !hotDetail.hidden) renderStory(hotStory);
  if (state.reveal && !state.storyPending) {
    state.reveal = false;
    revealSelected();
  }
}

function staleAfter() {
  if (LIVE) return Math.max(5 * STATIC, 600); // 서버 타이머는 제때 돈다: 10분 넘게 그대로면 알린다
  return Math.max(3 * STATIC, 1800); // 주기 실행(run --once)은 몇 분씩 늦을 수 있다
}

function renderBanner() {
  const banner = $("banner");
  const d = state.data;
  if (state.error) {
    banner.replaceChildren(STATIC
      ? `데이터 파일을 받지 못했습니다 (${state.error}). 잠시 뒤 다시 시도합니다.`
      : `서버에서 데이터를 받지 못했습니다 (${state.error}). 1분 뒤 다시 시도합니다.`);
    banner.hidden = false;
    return;
  }
  if (d && STATIC) { // 정적 데모: 페이지를 마지막으로 만든 지 오래되면 알린다
    const now = Math.floor(Date.now() / 1000);
    banner.replaceChildren(`${LIVE ? "화면 갱신이 멈춰 있습니다" : "자동 수집이 늦어지고 있습니다"}. 마지막 갱신은 ${full(d.at)}(${ago(d.at, now)})입니다.`);
    banner.hidden = now - d.at <= staleAfter();
    return;
  }
  if (d && state.live && !d.summary.collecting) {
    const last = d.summary.last_fetch_at;
    const kids = [
      last
        ? `수집기가 멈춰 있습니다. 마지막 수집은 ${full(last)}(${ago(last, d.at)})입니다. `
        : "아직 수집 기록이 없습니다. ",
      "news-radar run을 실행하면 다시 쌓입니다.",
    ];
    if (d.bounds.last) {
      kids.push(" ", h("button", {
        type: "button", class: "btn", text: "마지막 수집 시각으로 보기",
        onclick: () => goTo(d.bounds.last),
      }));
    }
    banner.replaceChildren(...kids);
    banner.hidden = false;
    return;
  }
  banner.hidden = true;
}

function goTo(at) {
  state.live = false;
  state.at = at;
  writeHash();
  load();
}

/* ---------- 개요 ---------- */

// 요약 줄: "지금 이슈 13개"처럼 이름과 숫자를 한 줄에. 누르면 그 화면으로 간다
const ruleText = (p) => `${Math.round(p.share * 100)}%(최소 ${p.min_outlets}곳)`;
function kpi(label, value, unit, view, over, tip) {
  return h("a", { class: "kpi", href: hashFor({ view, ...over }), title: tip,
    onclick: (e) => { e.preventDefault(); go(view, over); } },
  h("span", { class: "kpi-label", text: label }),
  h("span", { class: "kpi-value" }, value, unit ? h("small", { text: unit }) : null));
}
// 수집 신호등: 모두 정상이면 초록(숫자 없이), 과반이 정상이면 노랑, 그 아래면 빨강. 색만이 아니라 켜진 자리와 글자로도 알린다
function signal(m) {
  const ok = m.feeds_ok;
  const n = m.feeds_enabled;
  const level = n && ok === n ? "good" : ok * 2 > n ? "warn" : "bad";
  const word = { good: "모두 정상", warn: "일부 피드 이상", bad: "절반 넘는 피드 이상" }[level];
  const text = level === "good" ? `피드 ${n}곳 모두 정상` : `피드 ${n}곳 가운데 ${ok}곳 정상`;
  return h("a", { class: `signal ${level}`, href: hashFor({ view: "feeds" }), title: text,
    "aria-label": `수집 상태: ${text}. 누르면 수집 상태 화면`,
    onclick: (e) => { e.preventDefault(); go("feeds"); } },
  "수집",
  h("span", { class: "lamps", "aria-hidden": "true" },
    h("i", { class: "lamp r" }), h("i", { class: "lamp y" }), h("i", { class: "lamp g" })),
  level === "good" ? null : h("b", { text: `${ok}/${n}` }),
  level === "good" ? null : h("span", { class: "sr-only", text: word }));
}
function renderKpis() {
  const m = state.data.summary;
  const word = state.live ? "지금" : "그때";
  $("kpis").replaceChildren(
    kpi(`${word} 이슈`, num.format(m.issues), "개", "hot", { only: "issue", cat: null },
      `최근 1시간에 기사를 낸 언론사 가운데 ${ruleText(state.data.params)} 이상이 다룬 묶음`),
    kpi("활동 언론사", num.format(m.active_outlets), "곳", "outlets", undefined, "최근 1시간에 기사를 낸 언론사 수"),
    kpi("1시간 새 기사", num.format(m.new_articles_1h), "건", "outlets", undefined, "기사 시각이 최근 1시간인 기사 수"),
    kpi("수집 지연", dur(m.lag_p50_s), null, "feeds", undefined,
      "최근 1시간에 처음 본 기사의 수집 지연 중앙값: 기사 시각부터 수집기가 처음 본 때까지"),
    signal(m),
  );
}

/* ---------- 앤디(ANDI) 브리핑 무대와 머리말 NOW HOT ----------
   대본은 인사(늘 자기소개로 시작) → 브리핑 줄 하나씩 → 맺음. 앤디나 말풍선을 누르면(키보드는 ‹ ›) 다음 줄로 넘어가고,
   저절로 넘어가지는 않는다. 머리말(NOW HOT)은 브리핑 줄의 첫 문장을(브리핑이 없으면 HOT 이슈 제목을) 혼자 돌려 보이다가,
   대본을 넘기면 그 줄로 맞춘다. 보고 있는 동안 새 브리핑이 오면 개요 메뉴에 NEW, 탭 제목 앞에 (새 브리핑)을 붙이고
   앤디 얼굴에 NEW!를 띄운다. 새 브리핑의 첫 줄로 넘어가면 알림을 끈다.
   3D 앤디(andi/andi.js, three.js 포함)는 무대가 보일 때 쉬는 틈에 받는다. 못 받으면 같은 모습의 그림을 그대로 둔다. */
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)");
const desk = {
  storyKey: "", sayKey: "", flipKey: "",
  script: [], // [{ say, flip: 줄 번호 | null }]
  flips: [], // [{ n, text }]
  brief: false, mood: null,
  i: 0, f: 0, flipElapsed: 0,
  hover: false, typer: 0,
  briefAt: undefined, // 이 창에서 지금 시각으로 본 마지막 브리핑의 작성 시각(undefined: 아직 못 받음)
  fresh: false, // 보는 동안 새 브리핑이 왔고 아직 듣지 않았다
  ctl: null, loading: false, failed: false,
};
// 브리핑 한 줄은 두 문장까지다. 머리말 플립에는 첫 문장만, 말풍선에는 줄 전체를 보인다
const firstSentence = (text) => text.match(/^.+?[.!?](?=\s)/)?.[0] ?? text;
const flipTime = (text) => Math.min(9, Math.max(5, 2 + text.length * 0.08)); // 머리말 한 줄을 두는 시간(초)

function pageTitle() {
  return `${desk.fresh ? "(새 브리핑) " : ""}NewsRom : ANDI · ${VIEWS[state.view].title}`;
}

// 데이터를 받을 때마다(어느 화면이든): 지금 시각으로 보는 중에 브리핑이 바뀌었으면 새 브리핑 알림을 켠다
function noteBrief() {
  const ai = state.data?.ai;
  const at = ai?.seen ? ai.briefing?.created_at ?? null : null;
  if (state.live) {
    if (at && desk.briefAt !== undefined && at !== desk.briefAt) desk.fresh = true;
    desk.briefAt = at;
  }
  if (!at) desk.fresh = false;
  showFresh();
}
function showFresh() {
  $("nav-overview").hidden = !desk.fresh;
  document.title = pageTitle();
}

function renderBrief() {
  const d = state.data;
  const ai = d.ai;
  const show = Boolean(ai && ai.seen);
  $("ov-brief-card").hidden = !show;
  $("ov-grid").classList.toggle("no-brief", !show);
  const b = show ? ai.briefing : null;
  const issueMin = d.board.issue_min;
  const winH = d.params.window_s / 3600;
  const win = winH >= 1 ? `${Math.round(winH)}시간` : `${Math.round(d.params.window_s / 60)}분`;
  const late = STATIC && Math.floor(Date.now() / 1000) - d.at > staleAfter();

  // 머리말에서 넘길 줄: 브리핑이 있으면 그 줄, 없으면 HOT 이슈 제목(AI 이름이 있으면 그 이름)
  const top = d.board.rows.slice(0, 5);
  const flips = b ? b.lines.map((text, i) => ({ n: `${i + 1}/${b.lines.length}`, text: firstSentence(text) }))
    : top.length ? top.map((r, i) => ({ n: `${i + 1}위`, text: labelOf(r.story_id)?.name ?? r.title }))
    : [{ n: "", text: `지금은 ${issueMin}곳 이상이 함께 다룬 이슈가 없습니다` }];
  const flipKey = flips.map((x) => x.text).join("\n");
  if (flipKey !== desk.flipKey) {
    desk.flipKey = flipKey;
    desk.flips = flips;
    desk.f = 0;
    desk.flipElapsed = 0;
    showFlip(false);
  }
  desk.brief = Boolean(b);
  if (!show) {
    desk.script = [];
    desk.storyKey = desk.sayKey = "";
    return;
  }

  const excluded = ai.excluded_outlets.length ? `, ${ai.excluded_outlets.join("·")} 제외` : "";
  const issues = d.summary.issues;
  const mood = late ? "late" : b ? (desk.fresh ? "fresh" : "onair") : issues ? "standby" : "quiet";
  const hello = "안녕하세요, AI 뉴스 데스크 앤디입니다.";
  const count = b ? `최근 ${win} 동안 ${issueMin}곳 이상의 언론사가 함께 다룬 이슈 ${num.format(b.story_ids.length)}건` : "";
  let news;
  if (late) {
    news = b ? `기사 수집이 늦어지고 있어, 마지막으로 받은 ${hm(d.at)} 기준 브리핑을 전해 드립니다.`
      : "기사 수집이 늦어지고 있습니다. 새 소식이 들어오는 대로 전해 드리겠습니다.";
  } else if (b && desk.fresh) {
    news = `새 브리핑이 도착했습니다. ${count}입니다.`;
  } else if (b) {
    news = `${count}을 전해 드립니다.`;
  } else if (issues) {
    news = "새 브리핑을 준비하고 있습니다. 그동안 위쪽 NOW HOT에서 지금 뜨는 이슈를 차례로 보여 드립니다.";
  } else {
    news = `지금은 ${issueMin}곳 이상의 언론사가 함께 다룬 이슈가 없습니다. 새 기사가 모이는 대로 전해 드리겠습니다.`;
  }
  const hint = b ? " 저나 말풍선을 누르면 다음 소식으로 넘어갑니다." : "";
  const outro = b ? `이상 앤디였습니다. ${hm(b.created_at)} 브리핑입니다. ` +
    "다음 정리 때 새 브리핑이 나오면 개요에 알림을 띄워 불러 드릴게요." : "";
  const script = [{ say: `${hello} ${news}${hint}`, flip: null }];
  if (b) {
    b.lines.forEach((line, i) => script.push({ say: line, flip: i }));
    script.push({ say: outro, flip: null });
  }

  $("ov-brief-sub").textContent = b
    ? `${hm(b.created_at)} 작성 · 이슈 ${num.format(b.story_ids.length)}개 · ${b.model_name} · 제목만 사용${excluded}`
    : `기사 제목만 보고 씁니다${excluded}`;
  // 말풍선은 화면 읽기 프로그램에 숨기고, 대본 전체를 글로 둔다
  $("andi-sr").textContent = `앤디: ${hello} ${news}` +
    (b ? ` ${b.lines.map((line, i) => `${i + 1}. ${line}`).join(" ")} ${outro}` : "");
  $("andi-prev").hidden = $("andi-next").hidden = !b;
  const tip = b ? "누르면 다음 소식으로 넘어갑니다" : "";
  $("andi-stage").title = b ? `앤디를 ${tip}` : "앤디를 누르면 인사합니다";
  $("andi-bubble").title = tip;

  // 새 브리핑이거나 앤디의 상태가 바뀌면 인사부터. 1분마다 같은 브리핑을 다시 받으면 읽던 줄을 지킨다
  const storyKey = b ? `b${b.created_at}` : mood;
  if (storyKey !== desk.storyKey) {
    desk.storyKey = storyKey;
    desk.i = 0;
  }
  desk.i = Math.min(desk.i, script.length - 1);
  desk.script = script;
  const sayKey = script.map((x) => x.say).join("\n");
  if (sayKey !== desk.sayKey) {
    desk.sayKey = sayKey;
    showScript();
  }
  if (mood !== desk.mood) {
    desk.mood = mood;
    if (desk.ctl) desk.ctl.setState(mood);
  }
  ensureAndi();
}

// 머리말: 줄 하나를 위에서 아래로 넘기듯 바꾼다
function showFlip(animate = true) {
  const box = $("now-flip");
  const it = desk.flips[desk.f];
  const motion = animate && !REDUCED.matches;
  for (const old of [...box.children]) {
    if (!motion) { old.remove(); continue; }
    old.className = "out";
    setTimeout(() => old.remove(), 400);
  }
  if (!it) return;
  box.title = it.text;
  box.append(h("span", { class: motion ? "in" : null },
    it.n ? h("span", { class: "flip-n", text: it.n }) : null, h("span", { class: "flip-t", text: it.text })));
}

// 말풍선 한 마디: 문장마다 새 줄(블록)에서 시작하고, 문장 안에서는 줄 길이를 고르게 나눈다(text-wrap: balance).
// 아직 치지 않은 글자도 숨긴 채 자리를 잡아 두어, 타자 치는 동안 줄바꿈이 흔들리지 않는다
function sayNode(cls, text) {
  const sents = text.split(/(?<=[.!?])\s+(?=\S)/);
  return h("p", { class: cls }, sents.map((t) => h("span", { class: "sent" },
    h("span", { class: "t" }), h("span", { class: "r", text: t }))));
}
// 앞에서부터 n글자만 보이게(문장 사이 공백은 세지 않는다). 커서는 지금 치는 문장의 끝에 둔다
function typeTo(p, n, caret) {
  let left = n;
  let at = null; // 커서를 둘 문장(아직 덜 친 첫 문장, 다 쳤으면 마지막 문장)
  for (const sent of p.children) {
    const t = sent.querySelector(".t");
    const r = sent.querySelector(".r");
    const all = t.textContent + r.textContent;
    const k = Math.max(0, Math.min(all.length, left));
    t.textContent = all.slice(0, k);
    r.textContent = all.slice(k);
    left -= all.length;
    if (!at && k < all.length) at = t;
  }
  if (caret) (at ?? p.lastElementChild?.querySelector(".t"))?.after(caret);
}

// 말풍선: 대본의 모든 마디를 같은 칸에 숨겨 겹쳐 두어(높이 고정) 지금 마디만 타자 치듯 보인다
function showScript() {
  const it = desk.script[desk.i];
  if (!it) return;
  clearInterval(desk.typer);
  const say = sayNode("say", it.say);
  $("andi-bubble").replaceChildren(...desk.script.map((x) => sayNode("ghost", x.say)), say);
  if (it.flip != null && desk.brief && desk.f !== it.flip) { // 머리말도 지금 읽는 줄로
    desk.f = it.flip;
    desk.flipElapsed = 0;
    showFlip();
  }
  if (desk.ctl) {
    if (it.flip != null) desk.ctl.look(0.45, -0.9, 0.8); // 넘어간 머리말을 한번 보고 읽는다
    desk.ctl.talk(REDUCED.matches ? 0 : it.say.length / 32 + 0.4);
  }
  const total = it.say.replace(/(?<=[.!?])\s+(?=\S)/g, "").length;
  if (REDUCED.matches) {
    typeTo(say, total);
    return;
  }
  const caret = h("span", { class: "caret" });
  let n = 0;
  typeTo(say, 0, caret);
  desk.typer = setInterval(() => {
    n += 2;
    typeTo(say, n, caret);
    if (n >= total) {
      clearInterval(desk.typer);
      caret.remove();
    }
  }, 60);
}

// 머리말만 저절로 돈다: 개요를 보고 있고, 마우스가 머리말 위에 없을 때
function deskTick() {
  if (!state.data || state.view !== "overview" || document.hidden || desk.hover || REDUCED.matches) return;
  if (desk.flips.length < 2) return;
  desk.flipElapsed += 0.25;
  if (desk.flipElapsed < flipTime(desk.flips[desk.f]?.text ?? "")) return;
  desk.f = (desk.f + 1) % desk.flips.length;
  desk.flipElapsed = 0;
  showFlip();
}
// 대본 넘기기(앤디·말풍선을 누르거나 ‹ ›). 맺음 다음은 인사로 돌아간다. 브리핑이 없으면 머리말을 넘긴다
function deskStep(dir) {
  const n = desk.script.length;
  if (n < 2) {
    if (desk.flips.length < 2) return;
    desk.f = (desk.f + dir + desk.flips.length) % desk.flips.length;
    desk.flipElapsed = 0;
    showFlip();
    return;
  }
  desk.i = (desk.i + dir + n) % n;
  if (desk.fresh && desk.i > 0) { // 새 브리핑을 듣기 시작했다: 알림을 끄고, 인사말을 평소대로 다시 짜며 이 줄을 띄운다
    desk.fresh = false;
    showFresh();
    desk.sayKey = "";
    renderBrief();
    return;
  }
  showScript();
}

function ensureAndi() {
  if (desk.ctl || desk.loading || desk.failed) return;
  const conn = navigator.connection;
  if (conn && (conn.saveData || /2g/.test(conn.effectiveType || ""))) { // 데이터 절약: 그림만
    desk.failed = true;
    return;
  }
  try {
    const gl = document.createElement("canvas").getContext("webgl2");
    if (!gl) throw new Error("WebGL2 없음");
    gl.getExtension("WEBGL_lose_context")?.loseContext();
  } catch {
    desk.failed = true;
    return;
  }
  desk.loading = true;
  const start = () => import("./andi/andi.js")
    .then((m) => m.mount($("andi-stage"), { src: new URL("andi/andi.glb", import.meta.url).href }))
    .then((ctl) => {
      desk.ctl = ctl;
      desk.loading = false;
      if (desk.mood) ctl.setState(desk.mood);
    })
    .catch(() => { // 3D를 못 띄우면 같은 모습의 그림을 그대로 둔다
      desk.loading = false;
      desk.failed = true;
    });
  if ("requestIdleCallback" in window) requestIdleCallback(start, { timeout: 2000 });
  else setTimeout(start, 300);
}

function setupDesk() {
  const flip = $("now-flip");
  flip.addEventListener("mouseenter", () => { desk.hover = true; });
  flip.addEventListener("mouseleave", () => { desk.hover = false; });
  // 앤디(무대)나 말풍선을 누르면 다음 줄. 무대를 누르면 앤디는 andi.js에서 한번 뛰어오른다
  for (const el of [$("andi-stage"), $("andi-bubble")]) {
    el.addEventListener("click", () => {
      if (window.getSelection()?.toString()) return; // 글을 고르던 중이면 넘기지 않는다
      deskStep(1);
    });
  }
  $("andi-prev").addEventListener("click", () => deskStep(-1));
  $("andi-next").addEventListener("click", () => deskStep(1));
  setInterval(deskTick, 250);

  // ANDI 이름 풀이(작은 i): 누르면 열어 두고, 밖을 누르거나 Esc로 닫는다. 마우스를 올리면 CSS로 잠깐 보인다
  const about = $("andi-about-wrap");
  const aboutBtn = $("andi-about-btn");
  const setAbout = (on) => {
    about.classList.toggle("open", on);
    aboutBtn.setAttribute("aria-expanded", String(on));
  };
  aboutBtn.addEventListener("click", () => setAbout(!about.classList.contains("open")));
  document.addEventListener("click", (e) => { if (!about.contains(e.target)) setAbout(false); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") setAbout(false); });
}

// HOT 이슈 TOP 5: 제목만. 누르면 HOT 이슈 화면에서 그 묶음을 펼친다
function renderTop5() {
  const d = state.data;
  const rows = d.board.rows.slice(0, 5);
  $("ov-hot-sub").textContent = `최근 ${Math.round(d.params.window_s / 60)}분 화제도 순`;
  if (!rows.length) {
    $("ov-hot").replaceChildren(h("p", { class: "empty", text: "두 곳 이상이 다룬 묶음이 아직 없습니다." }));
    return;
  }
  const open = (id) => select(id, "hot", { cat: null, only: "all" });
  $("ov-hot").replaceChildren(h("ol", { class: "top5" }, rows.map((r, i) => {
    const cat = r.category ?? UNCLASSIFIED;
    return h("li", { onclick: (e) => { if (!e.target.closest("button")) open(r.story_id); } },
      h("span", { class: "rk", text: i + 1 }),
      h("div", { class: "t5-body" },
        pickButton(r, "hot", { cat: null, only: "all" }),
        // 세로가 넉넉한 화면에서만 보이는 한 줄: 분야, 언론사 수, 기사 수, 첫 기사 시각
        h("p", { class: "t5-meta" }, h("i", { class: `swatch ${catClass(cat)}` }),
          `${cat} · 언론사 ${r.outlets}곳 · 기사 ${r.articles}건 · 첫 기사 ${hm(r.first_at)}`)));
  })));
}

/* 카테고리 흐름: 카테고리별 기사 수를 위아래로 쌓은 파도(가운데 기준).
   두께가 그 시각의 기사 수다. 수집 시작 전 칸과 아직 진행 중인 마지막 칸은 그리지 않는다. */
function renderWave() {
  const d = state.data;
  const c = d.categories;
  const box = $("ov-wave");
  if (!c) {
    box.replaceChildren(h("p", { class: "empty", text: "카테고리 정보가 없습니다." }));
    return;
  }
  const bs = c.bucket_s;
  const first = d.bounds.first ?? -Infinity;
  const idx = c.buckets.map((b, i) => i).filter((i) => c.buckets[i] >= first && c.buckets[i] + bs <= c.until);
  const per = `${Math.round(bs / 60)}분마다`;
  if (idx.length < 3) {
    $("ov-wave-sub").textContent = `언론사가 붙인 분류로 센 기사 수, ${per}`;
    $("ov-wave-legend").replaceChildren();
    box.replaceChildren(h("p", { class: "empty", text: `수집 기록이 더 쌓이면 그립니다${d.bounds.first ? ` (수집 시작 ${hm(d.bounds.first)})` : ""}.` }));
    return;
  }
  const byName = Object.fromEntries(c.rows.map((r) => [r.category, r]));
  const layers = [...CAT_ORDER, UNCLASSIFIED].filter((name) => byName[name])
    .map((name) => ({ name, cls: name === UNCLASSIFIED ? "c0" : catClass(name), v: idx.map((i) => byName[name].series[i]) }))
    .filter((l) => l.v.some((x) => x > 0));
  const totals = idx.map((_, k) => layers.reduce((sum, l) => sum + l.v[k], 0));
  const t0 = c.buckets[idx[0]];
  const t1 = c.buckets[idx.at(-1)] + bs;
  // 범례는 제목 줄 오른쪽에 붙여 세로 공간을 아낀다
  $("ov-wave-legend").replaceChildren(...layers.map((l) => h("span", {}, h("i", { class: `swatch ${l.cls}` }), l.name)));
  $("ov-wave-sub").textContent = `언론사가 붙인 분류로 센 기사 수, ${per} · ${hm(t0)}–${hm(t1)}` +
    (d.bounds.first > c.buckets[0] ? ` (수집 시작 ${hm(d.bounds.first)})` : "");
  box.replaceChildren();
  const W = Math.max(300, box.clientWidth);
  const narrow = innerWidth <= 860;
  // 개요가 한 화면에 들어오도록 남은 높이만큼 그린다 (너무 낮거나 높지 않게)
  const axisH = 22;
  const top = box.getBoundingClientRect().top + scrollY + $("main").scrollTop;
  const px = (el, prop) => parseFloat(getComputedStyle(el)[prop]) || 0;
  const card = box.closest(".card");
  const below = px(card, "paddingBottom") + px(card, "borderBottomWidth") + px(box.closest(".main-col"), "paddingBottom") + 2;
  const H = narrow ? 180 : Math.round(Math.min(640, Math.max(72, innerHeight - top - axisH - below)));
  const maxT = Math.max(...totals, 1);
  const scale = (H - 8) / maxT;
  const xs = idx.map((_, k) => (idx.length === 1 ? W / 2 : (k / (idx.length - 1)) * W));
  // 위에서부터 쌓는다: 가운데 기준이라 맨 위 경계는 (H - 전체 두께) / 2
  const bounds = layers.map(() => ({ top: [], bot: [] }));
  idx.forEach((_, k) => {
    let y = H / 2 - (totals[k] * scale) / 2;
    layers.forEach((l, j) => {
      bounds[j].top.push(y);
      y += l.v[k] * scale;
      bounds[j].bot.push(y);
    });
  });
  // 점 사이는 가로로 눕힌 S자 곡선. 모든 경계가 같은 모양을 쓰므로 층이 서로 넘지 않는다
  const curve = (ys, rev) => {
    const pts = ys.map((y, k) => [xs[k], y]);
    if (rev) pts.reverse();
    let dd = `${rev ? "L" : "M"}${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
    for (let k = 1; k < pts.length; k++) {
      const [xa, ya] = pts[k - 1];
      const [xb, yb] = pts[k];
      const xm = ((xa + xb) / 2).toFixed(1);
      dd += ` C${xm},${ya.toFixed(1)} ${xm},${yb.toFixed(1)} ${xb.toFixed(1)},${yb.toFixed(1)}`;
    }
    return dd;
  };
  const svg = s("svg", { width: W, height: H + axisH, viewBox: `0 0 ${W} ${H + axisH}`, role: "img", tabindex: 0,
    "aria-label": `카테고리별 기사 수 흐름, ${hm(t0)}부터 ${hm(t1)}까지 ${per}. 방향키로 시각을 옮기면 값을 읽어 줍니다` });
  layers.forEach((l, j) => {
    svg.append(s("path", { class: `layer ${l.cls}`, d: `${curve(bounds[j].top, false)} ${curve(bounds[j].bot, true)} Z` }));
  });
  // 두꺼운 층에는 이름을 안에 적는다 (가장 두꺼운 곳, 양 끝은 피해서)
  layers.forEach((l, j) => {
    let best = -1;
    for (let k = 1; k < idx.length - 1; k++) if (best < 0 || l.v[k] > l.v[best]) best = k;
    if (best < 0 || l.v[best] * scale < 16) return;
    const label = s("text", { class: `inlabel ${l.cls}`, x: xs[best], y: (bounds[j].top[best] + bounds[j].bot[best]) / 2 + 4,
      "text-anchor": "middle", text: l.name });
    svg.append(label);
  });
  for (const t of timeTicks(t0, t1, W)) {
    const x = ((t - t0) / (t1 - t0)) * W;
    svg.append(s("text", { x, y: H + 16, "text-anchor": x < 20 ? "start" : x > W - 20 ? "end" : "middle", text: tickLabel(t) }));
  }
  const cross = s("line", { class: "crosshair", x1: 0, x2: 0, y1: 0, y2: H, visibility: "hidden" });
  const hit = s("rect", { class: "hit", x: 0, y: 0, width: W, height: H });
  svg.append(cross, hit);
  let cur = idx.length - 1;
  const linesAt = (k) => {
    const b = c.buckets[idx[k]];
    return [
      V(`기사 ${num.format(totals[k])}건`),
      L(`${hm(b)}–${hm(b + bs)}`),
      ...layers.filter((l) => l.v[k] > 0).map((l) => L(`${l.name} ${num.format(l.v[k])}건`)),
    ];
  };
  const show = (k, cx, cy) => {
    cur = k;
    cross.setAttribute("x1", xs[k]);
    cross.setAttribute("x2", xs[k]);
    cross.setAttribute("visibility", "visible");
    showTip(linesAt(k), cx, cy);
  };
  const nearest = (clientX) => {
    const r = svg.getBoundingClientRect();
    const x = ((clientX - r.left) / r.width) * W;
    return Math.max(0, Math.min(idx.length - 1, Math.round((x / W) * (idx.length - 1))));
  };
  hit.addEventListener("pointermove", (e) => show(nearest(e.clientX), e.clientX, e.clientY));
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  hit.addEventListener("click", () => go("category"));
  const showAtCur = () => {
    const r = svg.getBoundingClientRect();
    show(cur, r.left + (xs[cur] / W) * r.width, r.top + r.height / 3);
  };
  svg.addEventListener("focus", showAtCur);
  svg.addEventListener("blur", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  svg.addEventListener("keydown", (e) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (e.key === "Enter") go("category");
    if (!step) return;
    e.preventDefault();
    cur = Math.max(0, Math.min(idx.length - 1, cur + step));
    showAtCur();
  });
  box.append(svg);
}

/* ---------- HOT 이슈 ---------- */

function hotRows() {
  return state.data.board.rows.filter((r) => (state.only !== "issue" || r.is_issue)
    && (!state.cat || (r.category ?? UNCLASSIFIED) === state.cat));
}
function renderHotFilters() {
  const rows = state.data.board.rows;
  const counts = {};
  for (const r of rows) {
    const c = r.category ?? UNCLASSIFIED;
    counts[c] = (counts[c] ?? 0) + 1;
  }
  const order = [...(state.data.categories?.rows ?? []).map((r) => r.category)];
  const chip = (label, pressed, n, onclick) => h("button", { type: "button", class: "fchip", "aria-pressed": String(pressed),
    disabled: n === 0 && !pressed, onclick }, label, n != null ? h("span", { class: "n", text: n }) : null);
  const set = (over) => { Object.assign(state, over); writeHash(); renderHotFilters(); renderHotBoard(); };
  $("hot-filters").replaceChildren(
    h("div", { class: "chips", role: "group", "aria-label": "판정" },
      h("span", { class: "label", text: "보기" }),
      chip("전체", state.only === "all", rows.length, () => set({ only: "all" })),
      chip("★ 이슈만", state.only === "issue", rows.filter((r) => r.is_issue).length, () => set({ only: "issue" }))),
    h("div", { class: "chips", role: "group", "aria-label": "카테고리" },
      h("span", { class: "label", text: "카테고리" }),
      chip("모두", !state.cat, null, () => set({ cat: null })),
      order.map((c) => chip(c, state.cat === c, counts[c] ?? 0, () => set({ cat: state.cat === c ? null : c })))),
  );
}
function renderHotBoard() {
  const d = state.data;
  const b = d.board;
  const win = Math.round(d.params.window_s / 60);
  $("hot-board-sub").textContent =
    `최근 ${win}분 기사로 계산 · 활동 언론사 ${b.active_outlets}곳의 ${Math.round(d.params.share * 100)}%` +
    ` → 이슈 기준 ${b.issue_min}곳 · 화제도는 ${Math.round(d.params.half_life_s / 60)}분마다 절반`;
  const rows = hotRows();
  const box = $("hot-board");
  hotDetail.hidden = !(state.hotOpen && state.selected != null);
  hotDetail.classList.remove("loose");
  if (!rows.length && b.rows.length) {
    box.replaceChildren(h("p", { class: "empty", text: "이 조건에 맞는 묶음이 없습니다." }));
  } else {
    renderBoard(box, rows, { detail: hotDetail });
  }
  // 고른 묶음이 이 목록에 없으면(순위 밖, 거르기로 빠짐) 상세를 표 위에 둔다
  if (!hotDetail.hidden && !box.contains(hotDetail)) {
    hotDetail.classList.add("loose");
    box.prepend(hotDetail);
  }
  if (!hotDetail.hidden) renderStory(hotStory);
}

// 화제도 순위표 (HOT 이슈 화면)
function renderBoard(box, rows, { detail = null } = {}) {
  const d = state.data;
  const b = d.board;
  const win = Math.round(d.params.window_s / 60);
  if (!b.rows.length) {
    box.replaceChildren(h("p", { class: "empty", text: `최근 ${win}분 안에 두 곳 이상이 다룬 묶음이 없습니다.` }));
    return;
  }
  const rankOf = new Map(b.rows.map((r, i) => [r.story_id, i + 1]));
  const scaleMax = Math.max(b.active_outlets, b.issue_min + 1, ...b.rows.map((r) => r.sources));
  const pc = (v) => `${(v / scaleMax) * 100}%`;
  const ref = pc(b.issue_min);
  const head = h("thead", {}, h("tr", {},
    h("th", { class: "c-rank", scope: "col", text: "순위" }),
    h("th", { class: "c-issue", scope: "col", text: "판정" }),
    h("th", { scope: "col", text: "묶음" }),
    h("th", { class: "c-bar", scope: "col" },
      h("span", { text: "다룬 출처 수" }),
      h("span", { class: "refhead" }, refLabel(ref, `이슈 기준 ${b.issue_min}곳`))),
    h("th", { class: "c-trend", scope: "col", text: "화제도 추이" }),
    h("th", { class: "c-heat", scope: "col", text: "화제도" }),
    h("th", { class: "c-arts", scope: "col", text: "기사" }),
    h("th", { class: "c-first", scope: "col", text: "첫 기사" }),
  ));
  const body = h("tbody");
  for (const r of rows) {
    const chips = [
      r.is_issue ? h("span", { class: "chip issue-chip", text: "★ 이슈" }) : null,
      r.category ? h("span", { class: "chip cat", text: r.category }) : null,
      r.is_new ? chip("새 묶음") : null,
      r.simultaneous ? chip(`동시 공개 ${r.simultaneous}곳`) : null,
      r.photo_only ? chip(`사진만 ${r.photo_only}곳`) : null,
    ];
    const bar = h("div", { class: `bar${r.is_issue ? " issue" : ""}` });
    bar.style.width = pc(r.sources);
    const val = h("span", { class: "barval", text: r.sources });
    val.style.left = pc(r.sources);
    const line = h("div", { class: "refline", "aria-hidden": "true" });
    line.style.left = ref;
    const barcell = h("div", { class: "barcell", tabindex: 0,
      "aria-label": `출처 ${r.sources}곳, 이슈 기준 ${b.issue_min}곳` }, bar, line, val);
    bindTip(barcell, () => [
      V(`출처 ${r.sources}곳${r.is_issue ? " · 이슈" : ""}`),
      L(`언론사 ${r.outlets}곳${r.simultaneous ? `, 정각 직후 동시 공개 ${r.simultaneous}곳은 하나로` : ""}`),
      L(`새로 다룬 언론사 ${r.new_outlets}곳 · 기사 ${r.articles}건`),
      r.photo_only ? L(`사진 기사만 낸 ${r.photo_only}곳은 세지 않음`) : null,
      L(`이슈 기준 ${b.issue_min}곳`),
    ]);
    const open = detail && !detail.hidden && r.story_id === state.selected;
    const tr = h("tr", { class: r.story_id === state.selected ? "selected" : null,
      "aria-expanded": detail ? String(Boolean(open)) : null,
      onclick: (e) => { if (!e.target.closest("button")) select(r.story_id); } },
    h("td", { class: "c-rank num", text: rankOf.get(r.story_id) }),
    h("td", { class: "c-issue" }, r.is_issue ? h("span", { class: "issue-mark", text: "이슈" }) : null),
    h("td", {},
      pickButton(r),
      h("div", { class: "meta" }, chips, r.outlet_names.join(" · "))),
    h("td", { class: "c-bar" }, barcell),
    h("td", { class: "c-trend" }, trendCell(r)),
    h("td", { class: "c-heat num", text: r.heat.toFixed(1) }),
    h("td", { class: "c-arts num", text: r.articles }),
    h("td", { class: "c-first num", text: hm(r.first_at) }),
    );
    body.append(tr);
    if (open) body.append(h("tr", { class: "detail" }, h("td", { colspan: 8 }, detail)));
  }
  box.replaceChildren(h("table", { class: "board" }, head, body));
  // 좁은 화면에서는 몇 칸을 숨기므로, 상세 줄은 보이는 칸 수만큼만 차지해야 표가 찌그러지지 않는다
  const dtd = body.querySelector("tr.detail > td");
  if (dtd) dtd.colSpan = [...head.querySelectorAll("th")].filter((th) => getComputedStyle(th).display !== "none").length;
}

// 판정 기록으로 본 화제도 추이(최근 3시간)와 1시간 전 대비
function trendCell(r) {
  const at = state.data.at;
  const pts = [...(r.history ?? []).filter((p) => p[0] < at), [at, r.heat, r.sources, r.is_issue ? 1 : 0]];
  const t0 = at - Math.min(3 * HOUR, state.data.hours * HOUR);
  const shown = pts.filter((p) => p[0] >= t0);
  const hourAgo = [...pts].reverse().find((p) => p[0] <= at - HOUR && p[0] >= at - HOUR - 1200);
  const recorded = (r.history ?? []).length > 0;
  let delta = null;
  if (hourAgo) {
    const dv = r.heat - hourAgo[1];
    delta = h("span", { class: `delta${dv > 0.05 ? " up" : ""}`, text: `${dv > 0.05 ? "▲" : dv < -0.05 ? "▼" : "·"}${Math.abs(dv).toFixed(1)}` });
  } else if (recorded && r.first_at > at - HOUR) {
    delta = h("span", { class: "delta up", text: "새로" });
  }
  if (shown.length < 3 || at - shown[0][0] < 1200) {
    return h("div", { class: "trend-cell" }, h("span", { class: "delta", text: "기록 쌓는 중" }), delta);
  }
  const W = 56;
  const H = 22;
  const max = Math.max(...shown.map((p) => p[1]), 0.1);
  const x = (t) => ((t - t0) / (at - t0)) * W;
  const y = (v) => H - 2 - (v / max) * (H - 4);
  const svg = s("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: 0,
    "aria-label": `화제도 추이: ${shown.map((p) => `${hm(p[0])} ${p[1].toFixed(1)}`).join(", ")}` },
  s("polyline", { class: `spark${r.is_issue ? "" : " muted"}`,
    points: shown.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ") }),
  s("circle", { class: "dot", cx: x(at), cy: y(r.heat), r: 2.5 }));
  bindTip(svg, () => [
    V(`화제도 ${r.heat.toFixed(1)} · 출처 ${r.sources}곳`),
    hourAgo ? L(`1시간 전(${hm(hourAgo[0])}) 화제도 ${hourAgo[1].toFixed(1)} · 출처 ${hourAgo[2]}곳`) : L("1시간 전 기록 없음"),
    L(`판정 기록 ${shown.length - 1}번 · ${hm(t0)}부터`),
  ]);
  return h("div", { class: "trend-cell" }, svg, delta);
}

function chip(text) {
  return h("span", { class: "chip", text });
}

/* ---------- AI 이름·요약 ---------- */

// 이 기준 시각까지 저장된 AI 이름. 없으면 대표 제목을 그대로 쓴다.
function labelOf(id) {
  const ai = state.data && state.data.ai;
  return ai && ai.labels ? ai.labels[id] ?? null : null;
}
function aiBadge() {
  return h("span", { class: "ai-badge", title: "AI가 기사 제목만 보고 붙인 이름", text: "AI" });
}
function pickButton(r, view, over) {
  const lb = labelOf(r.story_id);
  const text = h("span", { class: "pick-text", text: lb ? lb.name : r.title });
  const btn = h("button", { type: "button", class: "pick", "aria-label": lb ? `${lb.name} (AI 이름, 대표 제목: ${r.title})` : null,
    "aria-pressed": String(r.story_id === state.selected), onclick: () => select(r.story_id, view, over) },
  text, lb ? aiBadge() : null);
  bindTip(btn, () => titleTip(text, lb, r.title));
  return btn;
}
// 말줄임으로 잘린 제목만 말풍선에 전부 보인다. AI 이름이면 대표 제목도 함께
function titleTip(textEl, lb, title) {
  if (lb) return [T(lb.name), L(`대표 제목: ${title}`)];
  return textEl.scrollWidth > textEl.clientWidth + 1 ? [T(title)] : [];
}
function labelBody(lb, title) {
  return h("div", { class: "ai-label" },
    h("p", { class: "ai-summary", text: lb.summary }),
    lb.angle ? h("p", { class: "ai-angle", text: `언론사별 차이: ${lb.angle}` }) : null,
    lb.mixed ? h("p", { class: "ai-warn", text: "제목 가운데 다른 사건이 섞여 있을 수 있습니다." }) : null,
    h("p", { class: "ai-note", text: `AI 요약 · 제목 ${num.format(lb.titles_n)}건(언론사 ${num.format(lb.outlets_n)}곳) 기준 · ` +
      `${hm(lb.created_at)} · ${lb.model_name}` }),
    h("p", { class: "ai-note", text: `대표 제목: ${title}` }));
}
function refLabel(left, text) {
  const el = h("span", { text });
  el.style.left = left;
  return el;
}

/* 언론사별 확산: 언론사마다 한 줄, 기사 시각에 점, 수집기가 본 시각까지 선 */
function renderStory(box) {
  const st = state.story;
  if (!state.data || !box) return;
  if (!st || st.story_id !== state.selected) {
    const msg = state.selected == null
      ? "이 시각에는 두 곳 이상이 다룬 묶음이 없습니다."
      : state.storyPending === state.selected || st ? "불러오는 중"
        : STATIC ? "이 묶음의 자세한 기록은 이 데모에 없습니다." : "이 묶음은 이 시각에 아직 수집되지 않았습니다.";
    box.replaceChildren(h("p", { class: "empty", text: msg }));
    return;
  }
  const arts = st.articles;
  const counted = arts.filter((a) => a.datable && !a.photo);
  const outlets = new Set(counted.map((a) => a.outlet));
  const firstT = counted.length ? Math.min(...counted.map((a) => a.t)) : null;
  const lb = st.label;
  const head = h("div", { class: "story-head" },
    h("h3", {}, lb ? lb.name : st.title, lb ? aiBadge() : null),
    lb ? labelBody(lb, st.title) : null,
    h("p", { class: "facts" },
      st.category ? h("span", { class: "chip cat", text: st.category }) : null,
      `언론사 ${outlets.size}곳 · 기사 ${arts.length}건 · 첫 기사 ${full(firstT)}` +
      (st.first_flagged_at ? ` · 이슈 판정 ${hm(st.first_flagged_at)}` : "")));
  const legend = h("div", { class: "legend" },
    h("span", {}, h("i", { class: "key-dot" }), "기사 시각"),
    h("span", {}, h("i", { class: "key-ring" }), "사진·시각 모름 (안 셈)"),
    h("span", {}, h("i", { class: "key-line" }), "수집기가 볼 때까지"),
    st.first_flagged_at ? h("span", {}, h("i", { class: "key-dash" }), "이슈 판정") : null);

  const width = Math.max(280, box.clientWidth || 480);
  const left = 78;
  const right = 14;
  const top = st.first_flagged_at ? 22 : 8;
  const lane = 26;
  const H = top + st.outlets.length * lane + 26;
  const times = arts.flatMap((a) => [a.t, a.first_seen_at]);
  if (st.first_flagged_at) times.push(st.first_flagged_at);
  let t0 = Math.min(...times);
  let t1 = Math.max(...times);
  if (t1 - t0 < 600) { t0 -= 300; t1 += 300; }
  const padT = (t1 - t0) * 0.03;
  t0 -= padT;
  t1 += padT;
  const x = (t) => left + ((t - t0) / (t1 - t0)) * (width - left - right);
  const laneY = (o) => top + st.outlets.indexOf(o) * lane + lane / 2;
  const bottom = top + st.outlets.length * lane;

  const svg = s("svg", { width, height: H, viewBox: `0 0 ${width} ${H}`, role: "group",
    "aria-label": "언론사별 기사 시각" });
  for (const t of timeTicks(t0, t1, width - left - right)) {
    svg.append(s("line", { class: "grid-line", x1: x(t), x2: x(t), y1: top, y2: bottom }),
      s("text", { x: x(t), y: bottom + 16, "text-anchor": "middle", text: tickLabel(t) }));
  }
  svg.append(s("line", { class: "axis-line", x1: left, x2: width - right, y1: bottom, y2: bottom }));
  for (const o of st.outlets) {
    svg.append(s("text", { class: "lane-label", x: left - 10, y: laneY(o) + 4, "text-anchor": "end", text: o }));
  }
  if (st.first_flagged_at) {
    const fx = x(st.first_flagged_at);
    svg.append(s("line", { class: "ref", x1: fx, x2: fx, y1: top - 4, y2: bottom }),
      s("text", { class: "ref-label", x: fx, y: 13, "text-anchor": fx > width - 120 ? "end" : "middle",
        text: `이슈 판정 ${hm(st.first_flagged_at)}` }));
  }
  const marks = s("g");
  const hits = s("g");
  for (const a of arts) {
    const y = laneY(a.outlet);
    const ok = a.datable && !a.photo;
    if (a.datable && a.first_seen_at - a.t >= 60) {
      marks.append(s("line", { class: "lag", x1: x(a.t), x2: x(a.first_seen_at), y1: y, y2: y }),
        s("line", { class: "lag", x1: x(a.first_seen_at), x2: x(a.first_seen_at), y1: y - 4, y2: y + 4 }));
    }
    const dot = s("circle", { class: `dot${ok ? "" : " uncounted"}`, cx: x(a.t), cy: y, r: ok ? 5 : 4 });
    marks.append(dot);
    const hit = s("circle", { class: "hit", cx: x(a.t), cy: y, r: 12, tabindex: 0,
      "aria-label": `${a.outlet} ${hm(a.t)} ${a.title}` });
    hit.addEventListener("pointerenter", () => dot.classList.add("hover"));
    hit.addEventListener("pointerleave", () => dot.classList.remove("hover"));
    bindTip(hit, () => [
      V(`${hm(a.t)} ${a.outlet}`),
      T(a.title),
      a.datable ? L(`수집 ${hm(a.first_seen_at)} · 지연 ${dur(Math.max(0, a.first_seen_at - a.t))}`)
        : L("첫 수집 때 피드에 있던 기사라 시각을 알 수 없음"),
      a.section ? L(`언론사 분류: ${a.section}${a.category ? ` → ${a.category}` : ""}`) : null,
      a.photo ? L("사진 기사라 이슈 판정에 세지 않음") : null,
    ]);
    hits.append(hit);
  }
  svg.append(marks, hits);

  const rows = arts.map((a) => h("tr", {},
    h("td", { class: "r", text: hm(a.t) }),
    h("td", { text: a.outlet }),
    h("td", { class: "t" }, a.url
      ? h("a", { href: a.url, target: "_blank", rel: "noopener noreferrer", text: a.title, title: a.title })
      : a.title),
    h("td", { class: "s", text: a.section ?? "–" }),
    h("td", { class: "r", text: a.datable ? dur(Math.max(0, a.first_seen_at - a.t)) : "모름" })));
  const list = h("details", { class: "list" },
    h("summary", { text: `기사 ${arts.length}건 목록 (원문 링크)` }),
    h("div", { class: "table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {},
        h("th", { class: "r", text: "기사 시각" }), h("th", { text: "언론사" }), h("th", { text: "제목" }),
        h("th", { text: "언론사 분류" }), h("th", { class: "r", text: "수집 지연" }))),
      h("tbody", {}, rows))));
  box.replaceChildren(head, legend, svg, list);
}

/* ---------- 카테고리 HOT ---------- */

function renderCategories() {
  const d = state.data;
  const c = d.categories;
  const box = $("cat-grid");
  if (!c) {
    box.replaceChildren(h("p", { class: "empty", text: "카테고리 정보가 없습니다." }));
    return;
  }
  const prevKnown = d.bounds.first != null && d.bounds.first <= d.at - 2 * HOUR;
  $("cat-note").textContent = `최근 1시간 기사 ${num.format(c.articles_1h)}건 가운데 ${pct(c.classified_share_1h)}를 분류했습니다` +
    ` (언론사가 직접 붙인 분류 ${pct(c.own_section_share_1h)}, 나머지는 묶음 다수결).` +
    (prevKnown ? "" : " 수집을 시작한 지 두 시간이 안 돼 '그 전 1시간'은 덜 찼습니다.");
  if (state.tables.category) {
    box.replaceChildren(categoryTable(c));
    return;
  }
  const grid = h("div", { class: "cat-grid" });
  const ranked = c.rows.filter((r) => r.category !== UNCLASSIFIED);
  c.rows.forEach((r) => {
    const muted = r.category === UNCLASSIFIED;
    const rank = ranked.indexOf(r) + 1;
    const diff = r.articles_1h - r.articles_prev_1h;
    // 한 줄에 들어가게 짧게 쓰고, 그 전 1시간 값은 말풍선으로
    const stats = h("div", { class: "cat-stats", tabindex: 0 },
      h("span", {}, "이슈 ", h("b", { text: r.issues })),
      h("span", {}, "묶음 ", h("b", { text: r.stories })),
      h("span", {}, "1시간 기사 ", h("b", { text: num.format(r.articles_1h) }),
        prevKnown ? h("span", { class: `delta${diff > 0 ? " up" : ""}`,
          text: ` ${diff > 0 ? "▲" : diff < 0 ? "▼" : "·"}${Math.abs(diff)}` }) : null));
    bindTip(stats, () => [
      V(`최근 1시간 기사 ${num.format(r.articles_1h)}건`),
      prevKnown ? L(`그 전 1시간 ${num.format(r.articles_prev_1h)}건 (${diff > 0 ? "+" : ""}${num.format(diff)})`)
        : L("수집을 시작한 지 두 시간이 안 돼 그 전 1시간과는 견주지 않습니다"),
      L(`이슈 ${r.issues}개 · 두 곳 이상이 다룬 묶음 ${r.stories}개`),
    ]);
    const list = r.top.length
      ? h("ol", { class: "cat-list" }, r.top.map((t, i) => h("li", {},
        h("span", { class: "rk", text: i + 1 }),
        pickButton(t, "hot", { cat: r.category, only: "all" }),
        t.is_issue ? h("span", { class: "issue-dot", title: "이슈", text: "★" }) : null,
        h("span", { class: "hv", text: `출처 ${t.sources}` }))))
      : h("p", { class: "note", text: "두 곳 이상이 다룬 묶음이 없습니다." });
    grid.append(h("section", { class: `card cat-card${rank === 1 && r.heat > 0 ? " top" : ""}${muted ? " muted" : ""}`,
      "aria-label": `${r.category} 카테고리` },
    h("div", { class: "cat-top" },
      muted ? null : h("span", { class: "cat-rank", text: `${rank}위` }),
      h("h2", {}, muted ? null : h("i", { class: `swatch ${catClass(r.category)}`, "aria-hidden": "true" }), r.category),
      h("div", { class: "cat-share" }, h("b", { text: pct(r.heat_share) }), h("small", { text: "화제도 비중" }))),
    stats,
    catSpark(r, c, muted),
    list,
    r.stories ? h("a", { class: "more", href: hashFor({ view: "hot", cat: r.category, only: "all" }),
      onclick: (e) => { e.preventDefault(); go("hot", { cat: r.category, only: "all" }); },
      text: `${r.category} 묶음 모두 보기` }) : null));
  });
  box.replaceChildren(grid);
}

// 카테고리별 기사 수 막대: 범위를 24칸 안팎으로 나눈 기사 시각 기준. 마지막 칸은 덜 찼다
function catSpark(r, c, muted) {
  const n = c.buckets.length;
  const W = 300;
  const H = 46;
  const gap = n > 30 ? 1 : 2;
  const bw = (W - gap * (n - 1)) / n;
  const max = Math.max(...c.rows.filter((x) => x.category !== UNCLASSIFIED || muted).flatMap((x) => x.series), 1);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, height: H, preserveAspectRatio: "none", role: "img",
    "aria-label": `${r.category} 기사 수, ${Math.round(c.bucket_s / 60)}분마다: ${r.series.join(", ")}` });
  r.series.forEach((v, i) => {
    const b = c.buckets[i];
    const partial = b + c.bucket_s > c.until;
    const bh = v ? Math.max(2, (v / max) * (H - 2)) : 0;
    const bar = s("rect", { class: `colbar${muted ? "" : ` cat ${catClass(r.category)}`}${partial ? " partial" : ""}`,
      x: i * (bw + gap), y: H - bh, width: bw,
      height: bh, rx: Math.min(2, bw / 2) });
    const hit = s("rect", { class: "hit", x: i * (bw + gap), y: 0, width: bw + gap, height: H });
    bindTip(hit, () => [
      V(`${num.format(v)}건`),
      L(`${r.category} · ${hm(b)}–${partial ? `${hm(c.until)} (진행 중)` : hm(b + c.bucket_s)}`),
    ]);
    svg.append(bar, hit);
  });
  return h("div", { class: `cat-spark${muted ? " muted" : ""}` }, svg,
    h("div", { class: "axis-row" }, h("span", { text: hm(c.buckets[0]) }),
      h("span", { text: `${Math.round(c.bucket_s / 60)}분마다 기사 수` }), h("span", { text: hm(c.until) })));
}

function categoryTable(c) {
  return h("div", { class: "table-wrap card" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {},
      h("th", { text: "카테고리" }), h("th", { class: "r", text: "화제도 비중" }), h("th", { class: "r", text: "화제도" }),
      h("th", { class: "r", text: "이슈" }), h("th", { class: "r", text: "묶음" }),
      h("th", { class: "r", text: "최근 1시간 기사" }), h("th", { class: "r", text: "그 전 1시간" }),
      h("th", { class: "r", text: "범위 안 기사" }), h("th", { text: "화제도 1위 묶음" }))),
    h("tbody", {}, c.rows.map((r) => h("tr", {},
      h("td", { text: r.category }), h("td", { class: "r", text: pct(r.heat_share) }),
      h("td", { class: "r", text: r.heat.toFixed(1) }), h("td", { class: "r", text: r.issues }),
      h("td", { class: "r", text: r.stories }), h("td", { class: "r", text: num.format(r.articles_1h) }),
      h("td", { class: "r", text: num.format(r.articles_prev_1h) }), h("td", { class: "r", text: num.format(r.articles) }),
      h("td", { class: "t", text: r.top[0] ? (labelOf(r.top[0].story_id)?.name ?? r.top[0].title) : "–" }))))));
}

/* ---------- 이슈 흐름: 판정 기록으로 본, 이슈였던 구간 ---------- */

function renderTimeline(box, sub, { table = false } = {}) {
  const d = state.data;
  if (!d || !box) return;
  const tl = d.timeline;
  const rec = tl.recorded;
  sub.textContent = rec.length
    ? `run이 남긴 판정 기록 ${rec.map(([a, b]) => `${hm(a)}–${hm(b)}`).join(", ")} · 기록이 없는 시간은 비어 있습니다`
    : "이 범위에는 판정 기록이 없습니다";
  if (!tl.stories.length) {
    box.replaceChildren(h("p", { class: "empty", text: rec.length
      ? "이 범위에는 이슈로 판정된 묶음이 없었습니다."
      : "판정 기록은 수집할 때마다 쌓입니다." }));
    return;
  }
  if (table) {
    box.replaceChildren(timelineTable(tl));
    return;
  }
  const stories = tl.stories;
  const W = Math.max(320, box.clientWidth || 800);
  const labelW = Math.round(Math.min(280, Math.max(120, W * 0.28)));
  const gap = 12;
  const trackW = W - labelW - gap;
  // 기록도 첫 기사도 없는 앞쪽은 비워 둘 이유가 없어 잘라 낸다
  const earliest = Math.min(...rec.map(([a]) => a), ...stories.map((st) => (st.before_record ? st.first_flagged_at : st.first_at ?? st.first_flagged_at)));
  const t1 = tl.until;
  const t0 = Math.max(tl.since, earliest - Math.max(300, (t1 - earliest) * 0.03));
  const x = (t) => Math.max(0, Math.min(trackW, ((t - t0) / (t1 - t0)) * trackW));
  const ticks = timeTicks(t0, t1, trackW);

  const grid = h("div", { class: "gantt" });
  grid.style.gridTemplateColumns = `${labelW}px ${trackW}px`;
  grid.style.columnGap = `${gap}px`;
  const laneH = 28;
  for (const st of stories) {
    const lb = labelOf(st.story_id);
    const name = h("button", { type: "button", class: `lane-name${st.story_id === state.selected ? " selected" : ""}`,
      text: lb ? lb.name : st.title, "aria-label": lb ? `${lb.name} (AI 이름, 대표 제목: ${st.title})` : null,
      "aria-pressed": String(st.story_id === state.selected),
      onclick: () => select(st.story_id, "hot", { cat: null, only: "all" }) });
    bindTip(name, () => titleTip(name, lb, st.title));
    const svg = s("svg", { width: trackW, height: laneH, viewBox: `0 0 ${trackW} ${laneH}`, role: "img",
      "aria-label": `${st.title}: 첫 판정 ${hm(st.first_flagged_at)}, 이슈 ${dur(st.issue_s)}` });
    const y = laneH / 2;
    for (const t of ticks) svg.append(s("line", { class: "grid-line", x1: x(t), x2: x(t), y1: 0, y2: laneH }));
    for (const [a, b] of rec) {
      svg.append(s("line", { class: "coverage", x1: x(a), x2: Math.max(x(b), x(a) + 1), y1: y, y2: y }));
    }
    if (st.first_at != null && !st.before_record) {
      const fx = x(Math.max(st.first_at, t0));
      svg.append(s("line", { class: "connector", x1: fx, x2: x(st.first_flagged_at), y1: y, y2: y }));
      if (st.first_at >= t0) svg.append(s("circle", { class: "dot first", cx: fx, cy: y, r: 4 }));
    }
    for (const seg of st.segments) {
      const b = x(seg.ongoing ? t1 : seg.end);
      const a = Math.min(x(seg.start), b - 4); // 방금 시작한 구간도 4px은 보이게
      svg.append(s("rect", { class: "seg-bar", x: a, y: y - 5, width: Math.max(4, b - a), height: 10, rx: 4 }));
    }
    const hit = s("rect", { class: "hit", x: 0, y: 0, width: trackW, height: laneH, tabindex: 0 });
    bindTip(hit, () => [
      V(`이슈 ${dur(st.issue_s)}${st.segments.some((g) => g.ongoing) ? " · 진행 중" : ""}`),
      T(lb ? lb.name : st.title),
      st.category ? L(`카테고리 ${st.category}`) : null,
      st.before_record
        ? L(`기록 시작(${hm(st.first_flagged_at)}) 전부터 이슈`)
        : L(`첫 기사 ${hm(st.first_at)} → 판정 ${hm(st.first_flagged_at)} (${dur(st.lag_s)})`),
      L(`최대 출처 ${st.peak_sources}곳 · 구간 ${st.segments.map((g) => `${hm(g.start)}–${g.ongoing ? "지금" : hm(g.end)}`).join(", ")}`),
    ]);
    svg.append(hit);
    grid.append(name, svg);
  }
  const axis = s("svg", { width: trackW, height: 22, viewBox: `0 0 ${trackW} 22`, class: "axis-cell", "aria-hidden": "true" },
    s("line", { class: "axis-line", x1: 0, x2: trackW, y1: 0.5, y2: 0.5 }));
  for (const t of ticks) {
    const tx = x(t);
    axis.append(s("text", { x: tx, y: 16, "text-anchor": tx < 20 ? "start" : tx > trackW - 20 ? "end" : "middle",
      text: tickLabel(t) }));
  }
  grid.append(h("span", { class: "axis-pad", "aria-hidden": "true" }), axis); // 축 왼쪽 칸: 고정된 축이 줄 이름을 반만 가리지 않게
  const legend = h("div", { class: "legend" },
    h("span", {}, h("i", { class: "key-dot muted" }), "첫 기사"),
    h("span", {}, h("i", { class: "key-line" }), "판정까지"),
    h("span", {}, h("i", { class: "key-bar" }), "이슈였던 구간"),
    h("span", {}, h("i", { class: "key-line coverage-key" }), "판정 기록이 있는 시간"));
  box.replaceChildren(legend, grid);
}

function timelineTable(tl) {
  return h("div", { class: "table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {},
      h("th", { text: "묶음" }), h("th", { text: "카테고리" }), h("th", { class: "r", text: "첫 기사" }),
      h("th", { class: "r", text: "첫 판정" }), h("th", { class: "r", text: "걸린 시간" }),
      h("th", { class: "r", text: "최대 출처" }), h("th", { class: "r", text: "이슈였던 시간" }))),
    h("tbody", {}, tl.stories.map((st) => h("tr", {},
      h("td", { class: "t" }, h("button", { type: "button", class: "pick", text: labelOf(st.story_id)?.name ?? st.title,
        title: st.title, onclick: () => select(st.story_id, "hot", { cat: null, only: "all" }) })),
      h("td", { class: "s", text: st.category ?? "–" }),
      h("td", { class: "r", text: hm(st.first_at) }),
      h("td", { class: "r", text: hm(st.first_flagged_at) }),
      h("td", { class: "r", text: st.before_record ? "기록 전" : dur(st.lag_s) }),
      h("td", { class: "r", text: `${st.peak_sources}곳` }),
      h("td", { class: "r", text: dur(st.issue_s) }))))));
}

/* ---------- 언론사 × 시간 ---------- */
// 두 배씩 넓어지는 구간: 조용한 언론사(시간당 몇 건)와 통신사(시간당 100건 가까이)를 한 눈금에 담는다
const BINS = [[0, 0], [1, 4], [5, 9], [10, 19], [20, 39], [40, 79], [80, Infinity]];
const bin = (n) => BINS.findIndex(([a, b]) => n >= a && n <= b);

function renderActivity() {
  const d = state.data;
  const act = d.activity;
  const box = $("activity");
  if (!act.rows.length) {
    box.replaceChildren(h("p", { class: "empty", text: "켜진 피드가 없습니다." }));
    return;
  }
  const first = d.bounds.first;
  const before = (b) => first != null && b + HOUR <= first;
  const partial = (b) => b + HOUR > act.until;
  if (state.tables.activity) {
    box.replaceChildren(activityTable(act, before));
    return;
  }
  const n = act.buckets.length;
  const every = n <= 6 ? 1 : n <= 12 ? 2 : 3;
  const grid = h("div", { class: "heat", role: "grid", "aria-label": "언론사별 정시 기사 수" });
  grid.style.gridTemplateColumns = `minmax(64px, max-content) repeat(${n}, minmax(14px, 1fr)) max-content max-content`;
  grid.append(h("span"));
  act.buckets.forEach((b, i) => {
    const label = i % every === 0 ? `${kst(b).h}시` : "";
    grid.append(h("span", { class: `h-col${before(b) ? " before" : ""}`, text: label }));
  });
  grid.append(h("span", { class: "h-col right", text: "합계" }), h("span", { class: "h-col right", text: "지연 중앙값" }));
  const cells = [];
  for (const r of act.rows) {
    grid.append(h("span", { class: "h-name", text: r.outlet, title: r.outlet }));
    r.counts.forEach((c, i) => {
      const b = act.buckets[i];
      const cell = h("span", { class: `cell seq-${bin(c)}${before(b) ? " before" : ""}`, role: "gridcell",
        tabindex: cells.length === 0 ? 0 : -1, "aria-label": `${r.outlet} ${kst(b).h}시 ${c}건` });
      bindTip(cell, () => [
        V(`${num.format(c)}건`),
        L(`${r.outlet} · ${day(b)} ${hm(b)}–${partial(b) ? `${hm(act.until)} (진행 중)` : hm(b + HOUR)}`),
        before(b) ? L("수집 시작 전: 첫 수집 때 피드에 남아 있던 기사만") : null,
      ]);
      cells.push(cell);
      grid.append(cell);
    });
    grid.append(h("span", { class: "h-num", text: num.format(r.total) }),
      h("span", { class: "h-num", text: dur(r.lag_p50_s), title: r.lag_n ? `${r.lag_n}건 기준` : "잴 기사 없음" }));
  }
  // 방향키로 칸을 옮겨 다닌다 (칸마다 탭을 멈추지 않게)
  grid.addEventListener("keydown", (e) => {
    const i = cells.indexOf(document.activeElement);
    if (i < 0) return;
    const step = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: n, ArrowUp: -n }[e.key];
    if (!step) return;
    const j = i + step;
    if (j < 0 || j >= cells.length) return;
    e.preventDefault();
    cells[i].tabIndex = -1;
    cells[j].tabIndex = 0;
    cells[j].focus();
  });
  const scale = h("div", { class: "scale" }, "한 시간 기사 수",
    BINS.map(([a, b], i) => h("span", {}, h("i", { class: `key-cell seq-${i}` }),
      b === Infinity ? `${a}+` : a === b ? `${a}` : `${a}–${b}`)));
  const notes = [];
  if (act.buckets.some(before)) notes.push("흐린 칸은 수집 시작 전이라 첫 수집 때 피드에 남아 있던 기사만 있습니다.");
  if (partial(act.buckets[n - 1])) notes.push(`마지막 칸은 ${hm(act.until)}까지 센 진행 중인 시간입니다.`);
  box.replaceChildren(h("div", { class: "table-wrap" }, grid), scale,
    notes.length ? h("p", { class: "note scale", text: notes.join(" ") }) : null);
}

function activityTable(act, before) {
  return h("div", { class: "table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {}, h("th", { text: "언론사" }),
      act.buckets.map((b) => h("th", { class: "r", text: `${kst(b).h}시${before(b) ? "*" : ""}` })),
      h("th", { class: "r", text: "합계" }), h("th", { class: "r", text: "지연 중앙값" }),
      h("th", { class: "r", text: "지연 90%" }))),
    h("tbody", {}, act.rows.map((r) => h("tr", {}, h("td", { text: r.outlet }),
      r.counts.map((c) => h("td", { class: "r", text: c })),
      h("td", { class: "r", text: r.total }), h("td", { class: "r", text: dur(r.lag_p50_s) }),
      h("td", { class: "r", text: dur(r.lag_p90_s) }))))));
}

/* ---------- 수집 상태 ---------- */
const STATE_LABEL = {
  ok: () => "정상",
  warning: (f) => `재시도 중 (${f.consecutive_failures}회 실패)`,
  critical: (f) => `실패 ${f.consecutive_failures}회 연속`,
  stale: () => "멈춤",
  off: () => "꺼짐",
  none: () => "기록 없음",
};
const OUTCOME = { new: "새 기사", no_new: "새 기사 없음", not_modified: "변화 없음(304)", unchanged: "같은 내용", error: "오류" };

function renderFeeds() {
  const d = state.data;
  const off = d.feeds.filter((f) => !f.enabled);
  const rows = d.feeds.filter((f) => f.enabled).map((f) => h("tr", {},
    h("td", {}, h("span", { class: `state ${f.state}`, text: STATE_LABEL[f.state](f) })),
    h("td", { text: f.outlet, title: f.note || null }),
    h("td", { text: f.category ?? "" }),
    h("td", { class: "r", text: f.last_fetch_at ? `${hm(f.last_fetch_at)} (${ago(f.last_fetch_at, d.at)})` : "–" }),
    h("td", { text: f.last_outcome
      ? `${OUTCOME[f.last_outcome] ?? f.last_outcome}${f.http_status && f.last_outcome === "error" ? ` HTTP ${f.http_status}` : ""}`
      : "–", title: f.last_error ?? null }),
    h("td", { class: "r", text: f.interval_s ? dur(f.interval_s) : "–" }),
    h("td", { class: "r", text: num.format(f.fetches) }),
    h("td", { class: "r", text: pct(f.quiet_share) }),
    h("td", { class: "r", text: f.errors ? num.format(f.errors) : "0" }),
    h("td", { class: "r", text: num.format(f.new_articles) }),
    h("td", { class: "r", text: f.lag_p50_s == null ? "–" : `${dur(f.lag_p50_s)} / ${dur(f.lag_p90_s)}` })));
  $("feeds").replaceChildren(h("div", { class: "table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {},
      h("th", { text: "상태" }), h("th", { text: "언론사" }), h("th", { text: "피드" }),
      h("th", { class: "r", text: "마지막 수집" }), h("th", { text: "결과" }), h("th", { class: "r", text: "주기" }),
      h("th", { class: "r", text: "24시간 수집" }), h("th", { class: "r", text: "변화 없음" }),
      h("th", { class: "r", text: "오류" }), h("th", { class: "r", text: "새 기사" }),
      h("th", { class: "r", text: "지연 중앙값 / 90%" }))),
    h("tbody", {}, rows))),
  LIVE ? h("p", { class: "note scale", text: "피드마다 수집기가 계산한 \"주기\"(2~5분)로 받습니다." })
    : STATIC ? h("p", { class: "note scale", text: `공개 데모는 ${Math.round(STATIC / 60)}분마다 모든 피드를 한 번씩 받습니다. "주기"는 수집기가 계산한 값입니다.` }) : null,
  off.length ? h("section", { class: "off-feeds", "aria-labelledby": "off-title" },
    h("h3", { id: "off-title" }, h("span", { class: "state off", text: `꺼 둔 피드 ${off.length}곳` })),
    h("div", { class: "table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, h("th", { text: "언론사" }), h("th", { text: "피드" }), h("th", { text: "꺼 둔 이유 (feeds.toml의 note)" }))),
      h("tbody", {}, off.map((f) => h("tr", {},
        h("td", { text: f.outlet }),
        h("td", { class: "s", text: f.category ?? "" }),
        h("td", { class: "why", text: f.note || "적어 둔 이유 없음" }))))))) : null);
}

/* ---------- 조작 ---------- */

function setupControls() {
  if (STATIC) {
    $("at-filter").hidden = true;
    $("replay-note").hidden = true;
    $("static-note").hidden = false;
    if (LIVE) {
      $("static-note").replaceChildren(`이 페이지는 서버가 계속 수집·판정하고 ${Math.round(STATIC / 60)}분마다 다시 만든 화면입니다. ` +
        "재배포 금지 고지가 있는 언론사(연합뉴스)의 기사 제목은 싣지 않고 원문 링크만 남깁니다.");
    }
  }
  $("now").addEventListener("click", () => {
    state.live = true;
    writeHash();
    load();
  });
  const slider = $("at");
  slider.addEventListener("input", () => {
    $("at-out").textContent = full(Number(slider.value));
  });
  slider.addEventListener("change", () => {
    const v = Number(slider.value);
    if (state.latest != null && v >= state.latest - 150) {
      state.live = true;
    } else {
      state.live = false;
      state.at = v;
    }
    writeHash();
    load();
  });
  bindTip($("hours-filter"), () => [V(`그래프 범위 · 지난 ${state.hours}시간`), ...rangeHelp().map(L)]);
  document.addEventListener("click", (e) => {
    for (const d of document.querySelectorAll("details.pop[open]")) if (!d.contains(e.target)) d.open = false;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    for (const d of document.querySelectorAll("details.pop[open]")) {
      d.open = false;
      d.querySelector("summary").focus();
    }
  });
  for (const b of document.querySelectorAll("[data-hours]")) {
    b.addEventListener("click", () => {
      state.hours = Number(b.dataset.hours);
      writeHash();
      load();
    });
  }
  // 메뉴와 "자세히" 링크: 주소는 그대로 두어 새 탭으로도 열리게 하고, 그냥 누르면 다시 받지 않고 화면만 바꾼다
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-view], a[data-go]");
    if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const view = a.dataset.view ?? a.dataset.go;
    go(view, view === "hot" ? { only: "all", cat: null } : {});
  });
  for (const b of document.querySelectorAll(".table-toggle")) {
    b.addEventListener("click", () => {
      const key = b.dataset.target;
      state.tables[key] = !state.tables[key];
      b.setAttribute("aria-pressed", String(state.tables[key]));
      b.textContent = state.tables[key] ? "그림으로 보기" : "표로 보기";
      if (state.data) renderView();
    });
  }
  setupTheme();
  setupDesk();
  let frame = 0;
  let lastW = 0;
  new ResizeObserver((entries) => {
    const w = Math.round(entries[0].contentRect.width);
    if (w === lastW) return;
    lastW = w;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (!state.data) return;
      if (state.view === "hot") renderHotBoard(); // 숨기는 칸이 바뀔 수 있다
      else renderStories();
      if (state.view === "overview") renderWave();
      if (state.view === "flow") renderTimeline($("flow-timeline"), $("flow-sub"), { table: state.tables.timeline });
    });
  }).observe($("main"));
  const onNav = () => {
    const reload = readHash();
    if (reload || !state.data) {
      load();
    } else {
      renderAll();
      loadStory();
    }
  };
  // 개요의 파도 높이는 창 높이에 맞춘다
  let lastH = innerHeight;
  window.addEventListener("resize", () => {
    if (innerHeight === lastH) return;
    lastH = innerHeight;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => { if (state.data && state.view === "overview") renderWave(); });
  });
  // 위쪽(앤디·TOP 5) 칸 높이가 바뀌어도(글꼴을 늦게 받거나 말풍선 대본이 바뀔 때) 파도를 남은 높이에 다시 맞춘다
  let gridH = 0;
  new ResizeObserver(([e]) => {
    const hNow = Math.round(e.contentRect.height);
    if (!hNow || hNow === gridH) return;
    gridH = hNow;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => { if (state.data && state.view === "overview") renderWave(); });
  }).observe($("ov-grid"));
  window.addEventListener("popstate", onNav);
  window.addEventListener("hashchange", onNav);
  setInterval(() => {
    if (state.live && !document.hidden) load();
  }, REFRESH_MS);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && state.live) load();
  });
}

const THEMES = [["auto", "자동"], ["light", "밝게"], ["dark", "어둡게"]];
function themeIcon(v) {
  if (v === "light") {
    return s("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, s("circle", { cx: 12, cy: 12, r: 4 }),
      ...[0, 45, 90, 135, 180, 225, 270, 315].map((a) => s("line", { x1: 12, y1: 2.5, x2: 12, y2: 5,
        transform: `rotate(${a} 12 12)` })));
  }
  if (v === "dark") return s("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, s("path", { d: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" }));
  return s("svg", { viewBox: "0 0 24 24", "aria-hidden": "true" }, s("circle", { cx: 12, cy: 12, r: 8 }),
    s("path", { class: "fill", d: "M12 4a8 8 0 0 1 0 16z" }));
}
function setupTheme() {
  const btn = $("theme");
  let saved = "auto";
  try {
    saved = localStorage.getItem("news-radar-theme") || "auto";
  } catch { /* 저장소를 못 쓰면 자동 */ }
  const apply = (v) => {
    if (v === "auto") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = v;
    const label = THEMES.find(([k]) => k === v)?.[1] ?? "자동";
    btn.replaceChildren(themeIcon(v));
    btn.title = `화면 색: ${label}`;
    btn.setAttribute("aria-label", `화면 색: ${label}. 누르면 바뀝니다`);
    try {
      localStorage.setItem("news-radar-theme", v);
    } catch { /* 무시 */ }
    if (state.data) renderView();
    renderStories();
  };
  apply(THEMES.some(([k]) => k === saved) ? saved : "auto");
  btn.addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme ?? "auto";
    const i = THEMES.findIndex(([k]) => k === cur);
    apply(THEMES[(i + 1) % THEMES.length][0]);
  });
}

readHash();
renderChrome();
setupControls();
load();
