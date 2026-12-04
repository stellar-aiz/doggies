// 業務フローのページの動き：タブ、右のパネル、左の一覧の折り畳み、L1 の強調と飛び先。
// DATA・FIRST・BOOK は build.py がページに埋め込む。
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const disp = id => id[0] + "-" + id.slice(1);
let view = {tab: "l1", l2: null, node: null};

// ---- 確定していないこと・課題を集める
function l2Gaps(lid) {
  const l2 = DATA[lid], out = [];
  if (l2.gap) out.push({lid, node: null, title: l2.name, conf: l2.conf, kind: "確定していないこと", text: l2.gap});
  for (const n of Object.values(l2.nodes)) {
    if (n.conf === "課題") out.push({lid, node: n.id, title: n.label || n.kind, conf: n.conf, kind: "課題", text: n.note || n.gap});
    else if (n.gap) out.push({lid, node: n.id, title: n.label || n.kind, conf: n.conf, kind: "確定していないこと", text: n.gap});
  }
  return out;
}
const allL2Gaps = () => Object.keys(DATA).flatMap(l2Gaps);
const bookCount = () => BOOK.overview.length + BOOK.rels.length + allL2Gaps().length;

function gapItem(g, showWhere) {
  const where = showWhere ? `<span class="where">${disp(g.lid)} ${esc(DATA[g.lid].name)}</span>` : "";
  const on = view.node && g.node === view.node && g.lid === view.l2 ? " on" : "";
  return `<button type="button" class="gitem${on}" data-lid="${esc(g.lid)}" data-node="${esc(g.node || "")}">
    <div class="gh"><span class="conf c-${esc(g.kind === "課題" ? "課題" : g.conf)}">${esc(g.kind)}</span>${esc(g.title)}${where}</div>${esc(g.text)}</button>`;
}
const staticItem = (head, text) => `<div class="gitem static"><div class="gh">${head}</div>${esc(text)}</div>`;

// ---- 右のパネル
function openDrawer(title, html) {
  $("#drawer-title").textContent = title;
  $("#drawer-body").innerHTML = html;
  $("#drawer-body").scrollTop = 0;
  document.body.classList.add("drawer-open");
  $("#drawer").setAttribute("aria-hidden", "false");
  $$("#drawer-body .gitem[data-lid]").forEach(b => b.addEventListener("click", () => {
    location.hash = "#L2/" + b.dataset.lid + (b.dataset.node ? "/" + b.dataset.node : "");
    if (!b.dataset.node) showGaps();
  }));
}
function closeDrawer() {
  document.body.classList.remove("drawer-open");
  $("#drawer").setAttribute("aria-hidden", "true");
  if (view.node) { view.node = null; history.replaceState(null, "", "#L2/" + view.l2); markSelected(); }
}
$("#drawer-close").addEventListener("click", closeDrawer);
document.addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });

function showGaps() {
  if (view.tab === "l2") {
    const gaps = l2Gaps(view.l2);
    openDrawer(`${disp(view.l2)} ${DATA[view.l2].name}`,
      `<div class="dsec">確定していないこと・課題（${gaps.length}）</div>` +
      (gaps.length ? gaps.map(g => gapItem(g, false)).join("") : `<p class="none">ありません。</p>`));
  } else {
    let h = "";
    if (BOOK.overview.length) h += `<div class="dsec">ブック全体</div>` + BOOK.overview.map(t => staticItem(`<span class="conf">確定していないこと</span>`, t)).join("");
    if (BOOK.rels.length) h += `<div class="dsec">L1業務間の関係</div>` + BOOK.rels.map(r =>
      staticItem(`<span class="conf c-${esc(r.conf)}">${esc(r.conf)}</span>${esc(r.src)} → ${esc(r.dst)}：${esc(r.label)}`, r.gap)).join("");
    const byL1 = {};
    for (const g of allL2Gaps()) (byL1[DATA[g.lid].l1] ??= []).push(g);
    for (const [code, gs] of Object.entries(byL1))
      h += `<div class="dsec">${esc(code)} ${esc(DATA[gs[0].lid].l1name)}</div>` + gs.map(g => gapItem(g, true)).join("");
    openDrawer("業務全体", h);
  }
}
$("#gapbtn").addEventListener("click", () => {
  if (document.body.classList.contains("drawer-open") && !view.node) closeDrawer(); else showGaps();
});

function showNode(lid, id) {
  const l2 = DATA[lid], n = l2.nodes[id];
  if (!n) return;
  const name = x => l2.nodes[x] ? (l2.nodes[x].label || l2.nodes[x].kind) : x;
  const link = (x, label) => `${l2.nodes[x] ? `<a href="#L2/${esc(lid)}/${esc(x)}">${esc(name(x))}</a>` : esc(x)}${label ? `<span class="none">（${esc(label)}）</span>` : ""}`;
  const ins = l2.flows.filter(f => f.dst === id).map(f => link(f.src, f.label));
  const outs = l2.flows.filter(f => f.src === id).map(f => link(f.dst, f.label));
  const row = (k, v) => v ? `<dt>${k}</dt><dd>${v}</dd>` : "";
  let call = "";
  if (n.conf === "課題") call += `<div class="callout"><div class="t">課題</div>${esc(n.note || n.gap)}</div>`;
  if (n.gap && !(n.conf === "課題" && !n.note)) call += `<div class="callout est"><div class="t">確定していないこと</div>${esc(n.gap)}</div>`;
  const others = l2Gaps(lid);
  openDrawer(`${disp(lid)} ${l2.name}`,
    `<div class="ndetail"><h4>${esc(n.label || n.kind)}</h4><div class="kind">${esc(n.kind)}　<span class="conf c-${esc(n.conf)}">${esc(n.conf)}</span></div>${call}
      <dl style="margin-top:12px">${row("参加者", esc(n.participant))}${row("レーン", esc(n.lane))}${row("システム", esc(n.system))}
      ${row("注記", n.conf === "課題" ? "" : esc(n.note))}${row("前", ins.join("<br>"))}${row("次", outs.join("<br>"))}${row("ノードID", esc(n.id))}</dl></div>
     <div class="dsec">この業務の確定していないこと・課題（${others.length}）</div>` +
    (others.length ? others.map(g => gapItem(g, false)).join("") : `<p class="none">ありません。</p>`));
}

function markSelected() {
  $$(".node.sel").forEach(g => g.classList.remove("sel"));
  if (!view.node) return;
  const g = $(`#sec-${view.l2} .node[data-id="${CSS.escape(view.node)}"]`);
  if (g) { g.classList.add("sel"); g.scrollIntoView({block: "nearest", inline: "center", behavior: "smooth"}); }
}

// ---- L1：強調とジャンプ（行ごとに入りの相手 → L1 → 出の相手。参照の箱は別の L1 の行へ移る）
const l1svg = $("svg.l1");
let pinnedUntil = 0;  // 参照の箱で移った直後は、スクロールで下を通る箱の強調に置き換えない
function focusL1(g) {
  const name = g.dataset.name;
  l1svg.classList.add("focus");
  g.classList.add("hot");
  $$(`[data-src="${CSS.escape(name)}"], [data-dst="${CSS.escape(name)}"]`, l1svg).forEach(e => {
    e.classList.add("hot");
    const other = e.dataset.src === name ? e.dataset.dst : e.dataset.src;
    $$(`[data-name="${CSS.escape(other)}"]`, l1svg).forEach(o => o.classList.add("hot"));
  });
}
function unfocusL1() {
  l1svg.classList.remove("focus");
  $$(".hot", l1svg).forEach(e => e.classList.remove("hot"));
}
$$(".l1box, .extnode, .refnode", l1svg).forEach(g => {
  g.addEventListener("mouseenter", () => { if (Date.now() > pinnedUntil) { unfocusL1(); focusL1(g); } });
  g.addEventListener("mouseleave", () => { if (Date.now() > pinnedUntil) unfocusL1(); });
});
$$(".l1box", l1svg).forEach(g => {
  const go = () => { location.hash = "#L2/" + FIRST[g.dataset.l1]; };
  g.addEventListener("click", go);
  g.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
});
$$(".refnode", l1svg).forEach(g => {
  const go = () => {
    const t = $(`.l1box[data-l1="${CSS.escape(g.dataset.ref)}"]`, l1svg);
    if (!t) return;
    t.scrollIntoView({block: "center", behavior: "smooth"});
    unfocusL1();
    focusL1(t);
    pinnedUntil = Date.now() + 1200;
  };
  g.addEventListener("click", go);
  g.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
});

// ---- L2：ノードを押すと右に詳細
$$("section.l2").forEach(sec => {
  const lid = sec.id.slice(4);
  $$(".node", sec).forEach(g => {
    const go = () => { location.hash = "#L2/" + lid + "/" + g.dataset.id; };
    g.addEventListener("click", go);
    g.addEventListener("keydown", e => { if (e.key === "Enter") go(); });
  });
});

// ---- 左の業務一覧の折り畳み（開閉はこのブラウザに覚えておく）
function setSide(collapsed) {
  $("#view-l2").classList.toggle("collapsed", collapsed);
  $("#sidetoggle").textContent = collapsed ? "›" : "‹";
  $("#sidetoggle").setAttribute("aria-label", collapsed ? "業務一覧を開く" : "業務一覧を折り畳む");
  try { localStorage.setItem("sideCollapsed", collapsed ? "1" : ""); } catch (e) {}
}
$("#sidetoggle").addEventListener("click", () => setSide(!$("#view-l2").classList.contains("collapsed")));
$(".sidevert").addEventListener("click", () => setSide(false));
try { setSide(localStorage.getItem("sideCollapsed") === "1"); } catch (e) {}

// ---- タブと行き先（#L1、#L2/A1、#L2/A1/t4）
function route() {
  const [tab, id, node] = decodeURIComponent(location.hash.slice(1)).split("/");
  const wasOpen = document.body.classList.contains("drawer-open");
  view.tab = tab === "L2" ? "l2" : "l1";
  $("#view-l1").hidden = view.tab === "l2";
  $("#view-l2").hidden = view.tab !== "l2";
  $$("nav.tabs a").forEach(a => a.classList.toggle("on", a.dataset.tab === view.tab));
  if (view.tab === "l2") {
    let saved = null;
    try { saved = sessionStorage.getItem("l2"); } catch (e) {}
    view.l2 = id && DATA[id] ? id : (saved && DATA[saved] ? saved : Object.values(FIRST)[0]);
    try { sessionStorage.setItem("l2", view.l2); } catch (e) {}
    view.node = node && DATA[view.l2].nodes[node] ? node : null;
    $$("section.l2").forEach(s => s.hidden = s.id !== "sec-" + view.l2);
    $$(".sl2").forEach(a => a.classList.toggle("on", a.dataset.l2 === view.l2));
    $$("nav.tabs a")[1].href = "#L2/" + view.l2;
    $("#gapcount").textContent = l2Gaps(view.l2).length;
  } else {
    view.node = null;
    $("#gapcount").textContent = bookCount();
  }
  markSelected();
  if (view.node) showNode(view.l2, view.node);
  else if (wasOpen) showGaps();
}
window.addEventListener("hashchange", route);
route();
