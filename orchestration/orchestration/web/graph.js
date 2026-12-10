// Bản đồ phụ thuộc: service là nút, cạnh Tầng 1 là đường nối. Kiểu nét + màu = trạng thái
// quan sát (liền/đứt/chấm); độ dày theo log số request; dấu ✓ / ✕ = người đã quyết.
// Bố cục phân lớp (longest-path) + sắp thứ tự theo trọng tâm, tự viết, không thư viện.
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const STROKE = {
  OBSERVED_STRONG: { cls: "s-strong", dash: "", cap: "butt", label: "quan sát mạnh" },
  OBSERVED_WEAK: { cls: "s-weak", dash: "7 5", cap: "butt", label: "quan sát yếu" },
  NOT_OBSERVED: { cls: "s-none", dash: "0.1 5.5", cap: "round", label: "chưa quan sát" },
  NEEDS_MANUAL_SELECTOR: { cls: "s-info", dash: "", cap: "butt", label: "cần selector" },
  UNKNOWN: { cls: "s-idle", dash: "2 3", cap: "butt", label: "không rõ" },
};
const RANK = { OBSERVED_STRONG: 4, NEEDS_MANUAL_SELECTOR: 3, OBSERVED_WEAK: 2, NOT_OBSERVED: 1, UNKNOWN: 0 };
const COLOR = { "s-strong": "var(--s-strong)", "s-weak": "var(--s-weak)", "s-none": "var(--s-none)", "s-info": "var(--s-info)", "s-idle": "var(--s-idle)" };

/** Mẫu nét nhỏ dùng trong bảng/chú giải — cùng kiểu nét với bản đồ. */
export function strokeGlyph(status, width = 26) {
  const s = STROKE[status] || STROKE.UNKNOWN;
  return `<svg width="${width}" height="8" viewBox="0 0 ${width} 8" aria-hidden="true"><line x1="1" y1="4" x2="${width - 1}" y2="4" stroke="currentColor" stroke-width="2.4" stroke-dasharray="${s.dash}" stroke-linecap="${s.cap}"/></svg>`;
}

const EXTERNAL = /^(prometheus|grafana|loadgenerator|kiali|vmagent|unknown)$/;
const STORE = /(redis|postgres|mysql|mongo|cart$|-store$)/;

export function dependencyMap(deps, { width = 1100 } = {}) {
  // gộp nhiều cạnh cùng cặp (khác giao thức/port) thành 1 đường: lấy trạng thái mạnh nhất
  const pairs = new Map();
  let unresolved = 0;
  for (const d of deps) {
    const a = d.source_canonical_service, b = d.destination_canonical_service;
    if (!b) { unresolved++; continue; }
    const k = `${a}\u0000${b}`;
    const cur = pairs.get(k);
    const count = Number(d.count) || 0;
    if (!cur) pairs.set(k, { a, b, status: d.dependency_status, count, id: d.id, decision: d.decision_action, n: 1, best: count });
    else {
      cur.n++; cur.count += count;
      if ((RANK[d.dependency_status] ?? 0) > (RANK[cur.status] ?? 0)) cur.status = d.dependency_status;
      if (count >= cur.best) { cur.best = count; cur.id = d.id; }
      cur.decision = cur.decision || d.decision_action;
    }
  }
  const links = [...pairs.values()];
  const names = [...new Set(links.flatMap((l) => [l.a, l.b]))].sort();
  if (!names.length) return { svg: "", unresolved, links: 0 };

  const out = new Map(names.map((n) => [n, []])), inc = new Map(names.map((n) => [n, []]));
  for (const l of links) if (l.a !== l.b) { out.get(l.a).push(l.b); inc.get(l.b).push(l.a); }

  // bỏ cạnh ngược (chu trình) bằng DFS, rồi longest-path
  const back = new Set(), state = new Map();
  const roots = names.filter((n) => !inc.get(n).length).sort((x, y) => out.get(y).length - out.get(x).length);
  const visit = (u) => {
    state.set(u, 1);
    for (const v of out.get(u)) {
      if (state.get(v) === 1) back.add(`${u}\u0000${v}`);
      else if (!state.get(v)) visit(v);
    }
    state.set(u, 2);
  };
  for (const r of [...roots, ...names]) if (!state.get(r)) visit(r);
  const layer = new Map(names.map((n) => [n, 0]));
  for (let pass = 0; pass < names.length; pass++) {
    let changed = false;
    for (const l of links) {
      if (l.a === l.b || back.has(`${l.a}\u0000${l.b}`)) continue;
      if (layer.get(l.b) < layer.get(l.a) + 1) { layer.set(l.b, layer.get(l.a) + 1); changed = true; }
    }
    if (!changed) break;
  }
  const L = Math.max(...layer.values()) + 1;
  const cols = Array.from({ length: L }, () => []);
  for (const n of names) cols[layer.get(n)].push(n);
  const pos = new Map();
  const reindex = () => cols.forEach((c) => c.forEach((n, i) => pos.set(n, i)));
  reindex();
  const bary = (n, nb) => { const ps = nb.get(n).filter((m) => pos.has(m)); return ps.length ? ps.reduce((s, m) => s + pos.get(m), 0) / ps.length : pos.get(n); };
  for (let sweep = 0; sweep < 4; sweep++) {
    for (let i = 1; i < L; i++) { cols[i].sort((x, y) => bary(x, inc) - bary(y, inc)); reindex(); }
    for (let i = L - 2; i >= 0; i--) { cols[i].sort((x, y) => bary(x, out) - bary(y, out)); reindex(); }
  }

  const charW = 7.4, boxH = 28, rowGap = 50, padX = 22, padY = 28;
  const boxW = (n) => Math.max(64, n.length * charW + 20);
  const colW = cols.map((c) => Math.max(...c.map(boxW)));
  const gap = Math.min(260, Math.max(90, (width - padX * 2 - colW.reduce((a, b) => a + b, 0)) / Math.max(1, L - 1)));
  const maxRows = Math.max(...cols.map((c) => c.length));
  const xy = new Map();
  let x = padX;
  cols.forEach((c, i) => {
    const off = ((maxRows - c.length) * rowGap) / 2;
    c.forEach((n, j) => xy.set(n, { x: x + (colW[i] - boxW(n)) / 2, y: padY + off + j * rowGap, w: boxW(n) }));
    x += colW[i] + gap;
  });
  const W = Math.max(width, x - gap + padX), H = padY * 2 + (maxRows - 1) * rowGap + boxH + 40;

  const markers = Object.entries(COLOR).map(([k, c]) => `<marker id="ah-${k}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0,0.8 L7.5,4 L0,7.2 z" style="fill:${c}"/></marker>`).join("");
  const order = (l) => RANK[l.status] ?? 0;
  const paths = links.slice().sort((p, q) => order(p) - order(q)).map((l) => {
    const s = STROKE[l.status] || STROKE.UNKNOWN, A = xy.get(l.a), B = xy.get(l.b);
    const w = (1.3 + Math.min(2.6, Math.log10(l.count + 1) / 2.2)).toFixed(2);
    const isBack = layer.get(l.b) <= layer.get(l.a);
    let d, mx, my;
    if (!isBack) {
      const x1 = A.x + A.w, y1 = A.y + boxH / 2, x2 = B.x - 3, y2 = B.y + boxH / 2, c = (x2 - x1) * 0.5;
      d = `M${x1},${y1} C${x1 + c},${y1} ${x2 - c},${y2} ${x2},${y2}`;
      mx = (x1 + x2) / 2; my = (y1 + y2) / 2;
    } else {
      const x1 = A.x + A.w / 2, y1 = A.y + boxH, x2 = B.x + B.w / 2, y2 = B.y + boxH + 3, dip = Math.max(y1, y2) + 34;
      d = `M${x1},${y1} C${x1},${dip} ${x2},${dip} ${x2},${y2}`;
      mx = (x1 + x2) / 2; my = dip - 8;
    }
    const mark = l.decision ? (["APPROVE", "SUBMIT_SELECTOR", "MAKE_PERMANENT", "OVERRIDE_WITH_JUSTIFICATION"].includes(l.decision)
      ? `<text x="${mx}" y="${my - 6}" text-anchor="middle" style="font:600 13px var(--sans);fill:var(--s-strong)">✓</text>`
      : `<text x="${mx}" y="${my - 6}" text-anchor="middle" style="font:600 13px var(--sans);fill:var(--s-none)">✕</text>`) : "";
    const title = `${l.a} → ${l.b}: ${s.label}, ${l.count.toLocaleString("vi-VN")} request${l.n > 1 ? `, ${l.n} cạnh` : ""}${l.decision ? ", đã có quyết định" : ""}`;
    return `<g class="e ${s.cls}" data-edge="${l.id}" tabindex="0" role="button" aria-label="${esc(title)}"><title>${esc(title)}</title>
      <path class="hit" d="${d}"/><path class="link" d="${d}" style="stroke:${COLOR[s.cls]}" stroke-width="${w}" stroke-dasharray="${s.dash}" stroke-linecap="${s.cap}" marker-end="url(#ah-${s.cls})"/>${mark}</g>`;
  }).join("");
  const nodes = names.map((n) => {
    const p = xy.get(n), cls = EXTERNAL.test(n) ? "ext" : STORE.test(n) ? "store" : "";
    return `<g class="node ${cls}"><rect x="${p.x}" y="${p.y}" width="${p.w}" height="${boxH}" rx="2"/><text x="${p.x + p.w / 2}" y="${p.y + 18.5}" text-anchor="middle">${esc(n)}</text></g>`;
  }).join("");
  const svg = `<svg width="${Math.round(W)}" height="${Math.round(H)}" viewBox="0 0 ${W} ${H}" role="img" aria-label="Bản đồ ${links.length} quan hệ giữa ${names.length} service"><defs>${markers}</defs>${paths}${nodes}</svg>`;
  return { svg, unresolved, links: links.length, nodes: names.length };
}
