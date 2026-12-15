// news-radar 대시보드. 외부 라이브러리 없이 표와 SVG를 직접 그린다.
// 기사 제목·링크·오류 문구는 밖에서 온 데이터라 textContent로만 넣고, 링크는 서버가 거른 http/https만 쓴다.

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";
const KST_OFFSET = 9 * 3600; // 한국은 일광 절약 시간이 없어 늘 UTC+9
const HOUR = 3600;
// 정적 데모(GitHub Pages): news-radar site가 넣은 meta가 있으면 API 대신 미리 만든 JSON 파일을 읽는다.
// 값은 수집 간격(초). 지난 시각 보기는 없다.
const STATIC_META = document.querySelector('meta[name="newsradar-static"]');
const STATIC = STATIC_META ? Number(STATIC_META.content) || 900 : 0;
const REFRESH_MS = STATIC ? 300_000 : 60_000;
const num = new Intl.NumberFormat("ko-KR");

const state = {
  live: true,
  at: null,
  hours: 6,
  selected: null,
  data: null,
  story: null,
  latest: null, // 실시간으로 받은 가장 최근 기준 시각 (슬라이더 오른쪽 끝)
  tables: { timeline: false, activity: false },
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
  tip.replaceChildren(...lines.filter(Boolean).map(([cls, text]) => h("div", { class: cls, text })));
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
    ]);
    if (state.selected == null || (!ids.has(state.selected) && state.autoSelected)) {
      state.selected = data.board.rows[0]?.story_id ?? data.timeline.stories.at(-1)?.story_id ?? null;
      state.autoSelected = true;
    }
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
  } else {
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
  }
  renderStory();
}

function select(id) {
  state.selected = id;
  state.autoSelected = false;
  writeHash();
  renderBoard();
  renderTimeline();
  loadStory();
}

/* ---------- 주소에 보기 상태를 남겨 그대로 공유할 수 있게 ---------- */

function readHash() {
  const q = new URLSearchParams(location.hash.slice(1));
  const hours = Number(q.get("hours"));
  if ([3, 6, 12, 24].includes(hours)) state.hours = hours;
  const at = Number(q.get("at"));
  if (!STATIC && Number.isInteger(at) && at > 0) {
    state.live = false;
    state.at = at;
  }
  const story = Number(q.get("story"));
  if (Number.isInteger(story) && story > 0) {
    state.selected = story;
    state.autoSelected = false;
  }
}
function writeHash() {
  const q = new URLSearchParams();
  if (!state.live && state.at != null) q.set("at", state.at);
  if (state.hours !== 6) q.set("hours", state.hours);
  if (state.selected != null && !state.autoSelected) q.set("story", state.selected);
  const hash = q.toString();
  history.replaceState(null, "", hash ? `#${hash}` : location.pathname);
}

/* ---------- 그리기 ---------- */

function renderAll() {
  renderHeader();
  renderBanner();
  renderKpis();
  renderBrief();
  renderBoard();
  renderStory();
  renderTimeline();
  renderActivity();
  renderFeeds();
}

function renderHeader() {
  const d = state.data;
  $("asof").textContent = `${full(d.at)} 기준`;
  const mode = $("mode");
  mode.textContent = STATIC ? `자동 갱신 데모 · ${Math.round(STATIC / 60)}분마다 수집`
    : state.live ? "실시간 · 1분마다 갱신" : "지난 시각 보기";
  mode.classList.toggle("replay", !state.live);
  $("now").setAttribute("aria-pressed", String(state.live));
  $("replay-note").hidden = state.live;
  for (const b of document.querySelectorAll("[data-hours]")) {
    b.setAttribute("aria-pressed", String(Number(b.dataset.hours) === state.hours));
  }
  const slider = $("at");
  const first = d.bounds.first ?? d.at;
  const max = Math.max(state.latest ?? 0, d.bounds.last ?? 0, d.at);
  slider.min = String(first - (first % 300));
  slider.max = String(max);
  slider.value = String(d.at);
  $("at-out").textContent = full(d.at);
  const p = d.params;
  $("rule").textContent = `${Math.round(p.share * 100)}%(최소 ${p.min_outlets}곳)`;
}

function renderBanner() {
  const banner = $("banner");
  const d = state.data;
  if (state.error) {
    banner.replaceChildren(STATIC
      ? `데이터 파일을 받지 못했습니다 (${state.error}). 5분 뒤 다시 시도합니다.`
      : `서버에서 데이터를 받지 못했습니다 (${state.error}). 1분 뒤 다시 시도합니다.`);
    banner.hidden = false;
    return;
  }
  if (d && STATIC) { // 정적 데모: 페이지를 마지막으로 만든 지 수집 간격의 세 배가 넘으면 알린다
    const now = Math.floor(Date.now() / 1000);
    banner.replaceChildren(`자동 수집이 늦어지고 있습니다. 마지막 갱신은 ${full(d.at)}(${ago(d.at, now)})입니다.`);
    banner.hidden = now - d.at <= 3 * STATIC;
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
        type: "button", class: "ghost", text: "마지막 수집 시각으로 보기",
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

/* 요약 타일 */
function tile(label, value, unit, sub, extra) {
  return h("div", { class: "tile" },
    h("span", { class: "tile-label", text: label }),
    h("span", { class: "tile-value" }, value, unit ? h("small", { text: unit }) : null),
    sub ? h("span", { class: "tile-sub", text: sub, title: sub }) : null,
    extra);
}

function renderKpis() {
  const d = state.data;
  const m = d.summary;
  const word = state.live ? "지금" : "그때";
  $("kpis").replaceChildren(
    tile(`${word} 이슈`, num.format(m.issues), "개",
      labelOf(m.top_issue_id)?.name ?? m.top_issue ?? "기준을 넘은 묶음 없음"),
    tile("활동 언론사", num.format(m.active_outlets), "곳", `최근 1시간 · 이슈 기준 ${m.issue_min}곳 이상`),
    tile("최근 1시간 새 기사", num.format(m.new_articles_1h), "건", null, sparkline(m.hourly, d.at)),
    tile("수집 지연 중앙값", dur(m.lag_p50_s), null,
      m.lag_n ? `기사 시각→수집 · ${num.format(m.lag_n)}건 기준` : "최근 1시간에 잴 기사 없음"),
    tile("수집 상태", `${m.feeds_ok}/${m.feeds_enabled}`, "곳 정상",
      m.last_fetch_at ? `마지막 수집 ${hm(m.last_fetch_at)} (${ago(m.last_fetch_at, d.at)})` : "수집 기록 없음"),
  );
}

// 정시별 기사 수. 끝의 진행 중인 시간은 덜 찼으므로 선에서 빼고 따로 적는다.
function sparkline(hourly, at) {
  const done = hourly.filter((b) => b.start + HOUR <= at);
  if (done.length < 2) return h("span", { class: "tile-sub", text: "시간별 흐름은 두 시간 뒤부터" });
  const W = 200;
  const H = 34;
  const max = Math.max(...done.map((b) => b.count), 1);
  const x = (i) => 4 + (i / (done.length - 1)) * (W - 8);
  const y = (c) => H - 4 - (c / max) * (H - 10);
  const pts = done.map((b, i) => `${x(i).toFixed(1)},${y(b.count).toFixed(1)}`).join(" ");
  const last = done.length - 1;
  const focus = s("circle", { r: 4, class: "dot", cx: x(last), cy: y(done[last].count) });
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", height: H, role: "img",
    "aria-label": `정시별 기사 수, ${done.length}시간: ${done.map((b) => b.count).join(", ")}` },
  s("polyline", { points: pts, fill: "none", class: "lag" }),
  focus);
  const hit = s("rect", { x: 0, y: 0, width: W, height: H, class: "hit", tabindex: 0 });
  let idx = last;
  bindTip(hit, (e) => {
    if (e) {
      const r = svg.getBoundingClientRect();
      idx = Math.round(((e.clientX - r.left) / r.width * W - 4) / (W - 8) * (done.length - 1));
      idx = Math.min(last, Math.max(0, idx));
    }
    focus.setAttribute("cx", x(idx));
    focus.setAttribute("cy", y(done[idx].count));
    const b = done[idx];
    return [V(`${num.format(b.count)}건`), L(`${day(b.start)} ${hm(b.start)}–${hm(b.start + HOUR)}`)];
  });
  hit.addEventListener("pointerleave", () => {
    focus.setAttribute("cx", x(last));
    focus.setAttribute("cy", y(done[last].count));
  });
  svg.append(hit);
  return h("div", {}, svg, h("span", { class: "tile-sub", text: `정시별 · ${hm(done[0].start)}부터` }));
}

/* 지금 뜨는 묶음 */
function renderBoard() {
  const d = state.data;
  if (!d) return;
  const b = d.board;
  const win = Math.round(d.params.window_s / 60);
  $("board-sub").textContent =
    `최근 ${win}분 기사로 계산 · 활동 언론사 ${b.active_outlets}곳의 ${Math.round(d.params.share * 100)}%` +
    ` → 이슈 기준 ${b.issue_min}곳 · 화제도는 ${Math.round(d.params.half_life_s / 60)}분마다 절반`;
  const box = $("board");
  if (!b.rows.length) {
    box.replaceChildren(h("p", { class: "empty", text: `최근 ${win}분 안에 두 곳 이상이 다룬 묶음이 없습니다.` }));
    return;
  }
  const scaleMax = Math.max(b.active_outlets, b.issue_min + 1, ...b.rows.map((r) => r.sources));
  const pct = (v) => `${(v / scaleMax) * 100}%`;
  const ref = pct(b.issue_min);

  const head = h("thead", {}, h("tr", {},
    h("th", { class: "c-rank", scope: "col", text: "순위" }),
    h("th", { class: "c-issue", scope: "col", text: "판정" }),
    h("th", { scope: "col", text: "묶음" }),
    h("th", { class: "c-bar", scope: "col" },
      h("span", { text: "다룬 출처 수" }),
      h("span", { class: "refhead" }, refLabel(ref, `이슈 기준 ${b.issue_min}곳`))),
    h("th", { class: "c-heat", scope: "col", text: "화제도" }),
    h("th", { class: "c-first", scope: "col", text: "첫 기사" }),
  ));
  const body = h("tbody");
  b.rows.forEach((r, i) => {
    const chips = [
      r.is_issue ? h("span", { class: "chip issue-chip", text: "★ 이슈" }) : null,
      r.is_new ? chip("새 묶음") : null,
      r.simultaneous ? chip(`동시 공개 ${r.simultaneous}곳`) : null,
      r.photo_only ? chip(`사진만 ${r.photo_only}곳`) : null,
    ];
    const bar = h("div", { class: `bar${r.is_issue ? " issue" : ""}` });
    bar.style.width = pct(r.sources);
    const val = h("span", { class: "barval", text: r.sources });
    val.style.left = pct(r.sources);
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
    const tr = h("tr", { class: r.story_id === state.selected ? "selected" : null,
      onclick: (e) => { if (!e.target.closest("button")) select(r.story_id); } },
    h("td", { class: "c-rank num", text: i + 1 }),
    h("td", { class: "c-issue" }, r.is_issue ? h("span", { class: "issue-mark", text: "이슈" }) : null),
    h("td", {},
      pickButton(r),
      h("div", { class: "meta" }, chips, r.outlet_names.join(" · "))),
    h("td", { class: "c-bar" }, barcell),
    h("td", { class: "c-heat num", text: r.heat.toFixed(1) }),
    h("td", { class: "c-first num", text: hm(r.first_at) }),
    );
    body.append(tr);
  });
  box.replaceChildren(h("table", { class: "board" }, head, body));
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
function pickButton(r) {
  const lb = labelOf(r.story_id);
  return h("button", { type: "button", class: "pick", title: lb ? `${lb.name} (대표 제목: ${r.title})` : r.title,
    "aria-pressed": String(r.story_id === state.selected), onclick: () => select(r.story_id) },
  lb ? h("span", { class: "pick-text", text: lb.name }) : h("span", { class: "pick-text", text: r.title }),
  lb ? aiBadge() : null);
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

// 지금 브리핑: AI를 한 번이라도 돌린 DB에서만 보인다.
function renderBrief() {
  const ai = state.data.ai;
  const card = $("brief-card");
  if (!ai || !ai.seen) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  const b = ai.briefing;
  const excluded = ai.excluded_outlets.length ? `, ${ai.excluded_outlets.join("·")} 제외` : "";
  if (!b) {
    $("brief-sub").textContent = `기사 제목만 보고 씁니다${excluded}`;
    $("brief").replaceChildren(h("p", { class: "empty", text: "최근 1시간 안에 만든 브리핑이 없습니다." }));
    return;
  }
  $("brief-sub").textContent = `${b.model_name}가 이슈 ${num.format(b.story_ids.length)}개의 요약을 모아 정리 · ` +
    `${hm(b.created_at)} · 기사 제목만 사용${excluded}`;
  $("brief").replaceChildren(h("ul", { class: "brief-lines" }, b.lines.map((line) => h("li", { text: line }))));
}
function refLabel(left, text) {
  const el = h("span", { text });
  el.style.left = left;
  return el;
}

/* 언론사별 확산: 언론사마다 한 줄, 기사 시각에 점, 수집기가 본 시각까지 선 */
function renderStory() {
  const box = $("story");
  const st = state.story;
  if (!state.data) return;
  if (!st) {
    const msg = state.selected == null
      ? "이 시각에는 두 곳 이상이 다룬 묶음이 없습니다."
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
    h("p", { text: `언론사 ${outlets.size}곳 · 기사 ${arts.length}건 · 첫 기사 ${full(firstT)}` +
      (st.first_flagged_at ? ` · 이슈 판정 ${hm(st.first_flagged_at)}` : "") }));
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
    h("td", { class: "r", text: a.datable ? dur(Math.max(0, a.first_seen_at - a.t)) : "모름" })));
  const list = h("details", { class: "list" },
    h("summary", { text: `기사 ${arts.length}건 목록 (원문 링크)` }),
    h("div", { class: "table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {},
        h("th", { class: "r", text: "기사 시각" }), h("th", { text: "언론사" }), h("th", { text: "제목" }),
        h("th", { class: "r", text: "수집 지연" }))),
      h("tbody", {}, rows))));
  box.replaceChildren(head, legend, svg, list);
}

/* 이슈 흐름: 판정 기록으로 본, 이슈였던 구간 */
function renderTimeline() {
  const d = state.data;
  if (!d) return;
  const tl = d.timeline;
  const box = $("timeline");
  const rec = tl.recorded;
  $("timeline-sub").textContent = rec.length
    ? `run이 남긴 판정 기록 ${rec.map(([a, b]) => `${hm(a)}–${hm(b)}`).join(", ")} · 기록이 없는 시간은 비어 있습니다`
    : "이 범위에는 판정 기록이 없습니다";
  if (!tl.stories.length) {
    box.replaceChildren(h("p", { class: "empty", text: rec.length
      ? "이 범위에는 이슈로 판정된 묶음이 없었습니다."
      : "판정 기록은 news-radar run이 돌 때 5분마다 쌓입니다." }));
    return;
  }
  if (state.tables.timeline) {
    box.replaceChildren(timelineTable(tl));
    return;
  }
  const W = Math.max(320, box.clientWidth || 800);
  const labelW = Math.round(Math.min(260, Math.max(120, W * 0.26)));
  const gap = 12;
  const trackW = W - labelW - gap;
  // 기록도 첫 기사도 없는 앞쪽은 비워 둘 이유가 없어 잘라 낸다
  const earliest = Math.min(...rec.map(([a]) => a), ...tl.stories.map((st) => (st.before_record ? st.first_flagged_at : st.first_at ?? st.first_flagged_at)));
  const t1 = tl.until;
  const t0 = Math.max(tl.since, earliest - Math.max(300, (t1 - earliest) * 0.03));
  const x = (t) => Math.max(0, Math.min(trackW, ((t - t0) / (t1 - t0)) * trackW));
  const ticks = timeTicks(t0, t1, trackW);

  const grid = h("div", { class: "gantt" });
  grid.style.gridTemplateColumns = `${labelW}px ${trackW}px`;
  grid.style.columnGap = `${gap}px`;
  const laneH = 28;
  for (const st of tl.stories) {
    const lb = labelOf(st.story_id);
    const name = h("button", { type: "button", class: `lane-name${st.story_id === state.selected ? " selected" : ""}`,
      text: lb ? lb.name : st.title, title: lb ? `${lb.name} (대표 제목: ${st.title})` : st.title,
      "aria-pressed": String(st.story_id === state.selected), onclick: () => select(st.story_id) });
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
      T(st.title),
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
  grid.append(axis);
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
      h("th", { text: "묶음" }), h("th", { class: "r", text: "첫 기사" }), h("th", { class: "r", text: "첫 판정" }),
      h("th", { class: "r", text: "걸린 시간" }), h("th", { class: "r", text: "최대 출처" }),
      h("th", { class: "r", text: "이슈였던 시간" }))),
    h("tbody", {}, tl.stories.map((st) => h("tr", {},
      h("td", { class: "t" }, h("button", { type: "button", class: "pick", text: st.title, title: st.title,
        onclick: () => select(st.story_id) })),
      h("td", { class: "r", text: hm(st.first_at) }),
      h("td", { class: "r", text: hm(st.first_flagged_at) }),
      h("td", { class: "r", text: st.before_record ? "기록 전" : dur(st.lag_s) }),
      h("td", { class: "r", text: `${st.peak_sources}곳` }),
      h("td", { class: "r", text: dur(st.issue_s) }))))));
}

/* 언론사 × 시간 */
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

/* 수집 상태 */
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
  const pctOf = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
  const off = d.feeds.filter((f) => !f.enabled);
  const rows = d.feeds.filter((f) => f.enabled).map((f) => h("tr", {},
    h("td", {}, h("span", { class: `state ${f.state}`, text: STATE_LABEL[f.state](f) })),
    h("td", { text: f.outlet }),
    h("td", { text: f.category ?? "" }),
    h("td", { class: "r", text: f.last_fetch_at ? `${hm(f.last_fetch_at)} (${ago(f.last_fetch_at, d.at)})` : "–" }),
    h("td", { text: f.last_outcome
      ? `${OUTCOME[f.last_outcome] ?? f.last_outcome}${f.http_status && f.last_outcome === "error" ? ` HTTP ${f.http_status}` : ""}`
      : "–", title: f.last_error ?? null }),
    h("td", { class: "r", text: f.interval_s ? dur(f.interval_s) : "–" }),
    h("td", { class: "r", text: num.format(f.fetches) }),
    h("td", { class: "r", text: pctOf(f.quiet_share) }),
    h("td", { class: "r", text: f.errors ? num.format(f.errors) : "0" }),
    h("td", { class: "r", text: num.format(f.new_articles) }),
    h("td", { class: "r", text: f.lag_p50_s == null ? "–" : `${dur(f.lag_p50_s)} / ${dur(f.lag_p90_s)}` })));
  $("feeds").replaceChildren(h("div", { class: "table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {},
      h("th", { text: "상태" }), h("th", { text: "언론사" }), h("th", { text: "분류" }),
      h("th", { class: "r", text: "마지막 수집" }), h("th", { text: "결과" }), h("th", { class: "r", text: "주기" }),
      h("th", { class: "r", text: "24시간 수집" }), h("th", { class: "r", text: "변화 없음" }),
      h("th", { class: "r", text: "오류" }), h("th", { class: "r", text: "새 기사" }),
      h("th", { class: "r", text: "지연 중앙값 / 90%" }))),
    h("tbody", {}, rows))),
  off.length ? h("p", { class: "off-list" },
    h("span", { class: "state off", text: `꺼진 피드 ${off.length}곳` }), " ", off.map((f) => f.outlet).join(" · ")) : null);
}

/* ---------- 조작 ---------- */

function setupControls() {
  if (STATIC) {
    $("at-filter").hidden = true;
    $("replay-note").hidden = true;
    $("static-note").hidden = false;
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
  for (const b of document.querySelectorAll("[data-hours]")) {
    b.addEventListener("click", () => {
      state.hours = Number(b.dataset.hours);
      writeHash();
      load();
    });
  }
  for (const b of document.querySelectorAll(".table-toggle")) {
    b.addEventListener("click", () => {
      const key = b.dataset.target;
      state.tables[key] = !state.tables[key];
      b.setAttribute("aria-pressed", String(state.tables[key]));
      b.textContent = state.tables[key] ? "그림으로 보기" : "표로 보기";
      if (key === "timeline") renderTimeline();
      else renderActivity();
    });
  }
  setupTheme();
  let frame = 0;
  let lastW = 0;
  new ResizeObserver((entries) => {
    const w = Math.round(entries[0].contentRect.width);
    if (w === lastW) return;
    lastW = w;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (!state.data) return;
      renderStory();
      renderTimeline();
    });
  }).observe($("main"));
  window.addEventListener("hashchange", () => {
    readHash();
    load();
  });
  setInterval(() => {
    if (state.live && !document.hidden) load();
  }, REFRESH_MS);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && state.live) load();
  });
}

const THEMES = [["auto", "자동"], ["light", "밝게"], ["dark", "어둡게"]];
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
    btn.textContent = `화면 ${label}`;
    btn.setAttribute("aria-label", `화면 색: ${label}. 누르면 바뀝니다`);
    try {
      localStorage.setItem("news-radar-theme", v);
    } catch { /* 무시 */ }
    if (state.data) {
      renderStory();
      renderTimeline();
    }
  };
  apply(THEMES.some(([k]) => k === saved) ? saved : "auto");
  btn.addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme ?? "auto";
    const i = THEMES.findIndex(([k]) => k === cur);
    apply(THEMES[(i + 1) % THEMES.length][0]);
  });
}

readHash();
setupControls();
load();
