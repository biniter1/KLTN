// Bảng điều khiển — router theo hash, mỗi màn hình là 1 hàm async trả HTML.
// Chỉ đọc qua API, chỉ ghi qua 3 đường API cho phép: POST /decisions, POST /exceptions,
// POST /agent-sessions/{id}/abort.
import { api, ApiError } from "./api.js";
import { dailyBars, daysHistogram, logBars } from "./charts.js";

// ---------------------------------------------------------------- tiện ích
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (n) => (n === null || n === undefined || n === "" ? "–" : Number(n).toLocaleString("vi-VN"));
const pct = (x) => (x === null || x === undefined ? "–" : `${(Number(x) * 100).toFixed(x > 0 && x < 0.01 ? 2 : 1)}%`);
const parseTime = (s) => {
  if (!s) return null;
  if (typeof s === "number") return new Date(s * 1000);
  const t = /\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(s) ? s.replace(" ", "T") + "Z" : s;
  const d = new Date(t);
  return isNaN(d) ? null : d;
};
const when = (s) => {
  const d = parseTime(s);
  if (!d) return "–";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getDate())}/${p(d.getMonth() + 1)} ${p(d.getHours())}:${p(d.getMinutes())}`;
};
const ago = (s) => {
  const d = parseTime(s);
  if (!d) return "";
  const sec = (Date.now() - d.getTime()) / 1000;
  const fut = sec < 0, a = Math.abs(sec);
  const v = a < 90 ? `${Math.round(a)} giây` : a < 5400 ? `${Math.round(a / 60)} phút` : a < 129600 ? `${Math.round(a / 3600)} giờ` : `${Math.round(a / 86400)} ngày`;
  return fut ? `còn ${v}` : `${v} trước`;
};
const store = {
  get(k, d = "") { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* chế độ riêng tư */ } },
};

let toastTimer;
function toast(msg, bad = false) {
  let el = $(".toast");
  if (!el) { el = document.createElement("div"); el.setAttribute("role", "status"); document.body.append(el); }
  el.className = `toast${bad ? " bad" : ""}`;
  el.textContent = msg;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), bad ? 7000 : 3500);
}

// ---------------------------------------------------------------- từ vựng
const STATUS = {
  OBSERVED_STRONG: ["Quan sát mạnh", "ok"], OBSERVED_WEAK: ["Quan sát yếu", "warn"],
  NOT_OBSERVED: ["Chưa quan sát", "bad"], UNKNOWN: ["Không rõ", ""], NEEDS_MANUAL_SELECTOR: ["Cần selector", "warn"],
  CONFIDENT: ["Tầng 2: chắc chắn", "ok"], CONFLICTING_EVIDENCE: ["Tầng 2: mâu thuẫn", "bad"],
  NEEDS_MONITORING: ["Tầng 2: cần theo dõi", "warn"], INSUFFICIENT_BASIS: ["Tầng 2: thiếu căn cứ", "warn"],
  REJECTED_WITH_EVIDENCE: ["Tầng 2: đề xuất loại", "bad"],
  SUCCESS: ["Thành công", "ok"], FAILED: ["Lỗi", "bad"], RUNNING: ["Đang chạy", "info"],
  ACTIVE: ["Còn hạn", "ok"], EXPIRED: ["Quá hạn", "bad"], REVOKED: ["Đã thu hồi", ""], MADE_PERMANENT: ["Đã hợp thức", "info"],
  OK: ["OK", "ok"], REJECTED: ["Bị từ chối", "bad"], RATE_LIMITED: ["Bị giới hạn", "warn"], ERROR: ["Lỗi", "bad"],
};
const STATUS_ORDER = ["OBSERVED_STRONG", "OBSERVED_WEAK", "NOT_OBSERVED", "NEEDS_MANUAL_SELECTOR", "UNKNOWN"];
const STATUS_COLOR = { OBSERVED_STRONG: "var(--ok)", OBSERVED_WEAK: "var(--warn)", NOT_OBSERVED: "var(--bad)",
  NEEDS_MANUAL_SELECTOR: "var(--info)", UNKNOWN: "var(--idle)" };
const REASON = {
  CLEAN_CONFIG_MATCH: "Config khai báo, chưa thấy lưu lượng",
  NEEDS_MANUAL_SELECTOR: "Cần nhập selector",
  HIGH_BLAST_RADIUS: "Đích nhạy cảm",
  CONFLICTING_EVIDENCE: "Tầng 2 thấy bằng chứng mâu thuẫn",
  AGENT_INSUFFICIENT_BASIS: "Tầng 2 chưa đủ căn cứ",
  AGENT_REJECTED: "Tầng 2 đề xuất loại",
  TOOL_ADMIN_ATTENTION: "Tool Tầng 2 lỗi liên tiếp",
  POLICY_WOULD_BREAK: "Policy sẽ chặn kết nối đang dùng",
  POLICY_UNSUPPORTED_BY_EVIDENCE: "Policy thiếu bằng chứng",
  UNATTRIBUTED_CONFIG_CHANGE: "Thay đổi chính sách không rõ nguồn",
  EMERGENCY_EXCEPTION_EXPIRED: "Ngoại lệ khẩn cấp quá hạn",
  STALE_PERMISSION: "Quyền không còn lưu lượng",
  BLOCKED_CONNECTION: "Kết nối bị chặn",
};
const ACTION = {
  APPROVE: "Duyệt", REJECT: "Từ chối", SUBMIT_SELECTOR: "Nhập selector", EXTEND_EXCEPTION: "Gia hạn",
  MAKE_PERMANENT: "Hợp thức qua GitOps", ATTRIBUTE: "Gán chủ sở hữu", REVOKE: "Thu hồi",
  OVERRIDE_WITH_JUSTIFICATION: "Ghi đè có lý do",
};
// Nghĩa của nút theo ngữ cảnh — cùng 1 action nhưng câu chữ phải nói đúng việc sẽ xảy ra.
const ACTION_IN = {
  BLOCKED_CONNECTION: { APPROVE: "Hợp lệ, đã mở ngoại lệ", REJECT: "Không hợp lệ, ghi sự cố" },
  TOOL_ADMIN_ATTENTION: { APPROVE: "Đánh dấu đã xử lý" },
  AGENT_REJECTED: { APPROVE: "Vẫn cho phép", REJECT: "Đồng ý loại" },
  UNATTRIBUTED_CONFIG_CHANGE: { APPROVE: "Chấp nhận thay đổi" },
};
const actionLabel = (reason, a) => ACTION_IN[reason]?.[a] || ACTION[a] || a;
const URGENCY = { high: ["Khẩn", "bad"], medium: ["Vừa", "warn"], low: ["Thấp", ""] };

const pill = (code, text) => {
  const [label, cls] = STATUS[code] || [code ?? "–", ""];
  return `<span class="pill ${cls}">${esc(text || label)}</span>`;
};
const flags = (list) => (list || []).map((f) => `<span class="flag">${esc(f)}</span>`).join("");
function edgeLabel(src, dst, { srcNs, dstNs, proto, port } = {}) {
  const ns = (n) => (n && n !== "shared-eval" ? `<span class="faint">${esc(n)}/</span>` : "");
  return `<span class="edge">${ns(srcNs)}<span class="id">${esc(src)}</span><span class="wire" aria-label="tới">⟶</span>${ns(dstNs)}<span class="id">${esc(dst || "?")}</span>${
    proto ? `<span class="port">${esc(proto)}${port ? ":" + esc(port) : ""}</span>` : ""}</span>`;
}
const depEdge = (d, withPort = true) => edgeLabel(d.source_canonical_service, d.destination_canonical_service,
  { srcNs: d.source_namespace, dstNs: d.destination_namespace, proto: withPort ? d.protocol : null, port: d.port });
const fromIdentity = (key) => {
  const [srcNs, src, , dstNs, dst, proto, port] = String(key).split("|");
  return edgeLabel(src, dst, { srcNs, dstNs, proto, port: port === "None" ? null : port });
};

// Dải 7 ngày: cùng 1 cửa sổ cho cả trang, để mắt so được các cạnh với nhau.
function windowDays(rows) {
  let end = null;
  for (const r of rows) for (const d of r.traffic_days || []) if (!end || d > end) end = d;
  if (!end) return null;
  const out = [], base = new Date(`${end}T00:00:00Z`);
  for (let i = 6; i >= 0; i--) out.push(new Date(base.getTime() - i * 86400000).toISOString().slice(0, 10));
  return out;
}
function daysStrip(row, win) {
  const have = new Set(row.traffic_days || []);
  const n = row.distinct_days ?? have.size;
  const weak = n <= 2;
  const cells = win && have.size
    ? win.map((d) => `<i class="${have.has(d) ? "on" : ""}${weak ? " weak" : ""}" title="${d}${have.has(d) ? ": có lưu lượng" : ""}"></i>`)
    : Array.from({ length: 7 }, (_, i) => `<i class="${i < n ? "on" : ""}${weak ? " weak" : ""}"></i>`);
  return `<span class="days" aria-label="${n}/7 ngày có lưu lượng">${cells.join("")}</span><span class="days-label">${n}/7</span>`;
}
const stepOrder = ["scenario_check", "traffic_collector", "config_collector", "tier1", "tier2"];
const stepName = { scenario_check: "kiểm tra", traffic_collector: "lưu lượng", config_collector: "config", tier1: "Tầng 1", tier2: "Tầng 2" };
function stepsOf(a) {
  return `<span class="steps">${stepOrder.map((s) => {
    const st = a.steps?.[s];
    if (!st) return `<span class="step">${stepName[s]}</span>`;
    const skipped = st.detail?.skipped;
    return `<span class="step ${skipped ? "SKIPPED" : st.status}" title="${esc(st.error_message || st.detail?.reason || st.status)}">${stepName[s]}${skipped ? " (bỏ qua)" : ""}</span>`;
  }).join("")}</span>`;
}
function statusBar(counts) {
  const total = Object.values(counts || {}).reduce((a, b) => a + b, 0);
  if (!total) return `<span class="faint">–</span>`;
  const parts = STATUS_ORDER.filter((s) => counts[s]).map((s) =>
    `<span style="width:${(100 * counts[s]) / total}%;background:${STATUS_COLOR[s]}" title="${STATUS[s][0]}: ${counts[s]}"></span>`);
  return `<div class="bar" role="img" aria-label="${STATUS_ORDER.filter((s) => counts[s]).map((s) => `${STATUS[s][0]} ${counts[s]}`).join(", ")}">${parts.join("")}</div>`;
}
const empty = (title, body = "") => `<div class="empty"><b>${esc(title)}</b>${body}</div>`;
const errorBox = (e) => `<div class="notice bad"><b>Không tải được dữ liệu.</b> ${esc(e.message || e)}</div>`;
function head(title, sub = "", tools = "") {
  return `<div class="page-head"><div><button type="button" class="menu-btn" data-act="menu" aria-label="Mở điều hướng">Menu</button>
    <h1>${esc(title)}</h1>${sub ? `<p>${sub}</p>` : ""}</div><div class="toolbar">${tools}</div></div>`;
}
const refreshBtn = `<button type="button" data-act="refresh">Làm mới</button>`;

// ---------------------------------------------------------------- trạng thái chung
let overviewCache = null;
async function getOverview(force = false) {
  if (!overviewCache || force) overviewCache = await api.overview();
  return overviewCache;
}
const trialIds = (ov) => ov.trials.map((t) => t.run_id);
function trialSelect(ov, current, { all = true } = {}) {
  const opts = trialIds(ov).map((id) => `<option value="${esc(id)}"${id === current ? " selected" : ""}>${esc(id)}</option>`);
  return `<label class="field"><span>Trial</span><select data-param="run">${all ? `<option value="">Tất cả</option>` : ""}${opts.join("")}</select></label>`;
}

// ---------------------------------------------------------------- màn hình
const views = {};

views.overview = async () => {
  const ov = await getOverview(true);
  const t = ov.dependency_status_totals, total = Object.values(t).reduce((a, b) => a + b, 0);
  const rv = ov.review, exc = ov.exceptions;
  const running = ov.running.length
    ? `<div class="notice"><b>Đang chạy:</b> ${ov.running.map((a) => `${esc(a.attempt_id)} ${stepsOf(a)}`).join(" ")}</div>` : "";
  const rows = ov.trials.map((tr) => {
    const a = tr.latest_attempt;
    const src = a.steps?.traffic_collector?.detail?.data_source || (a.steps?.scenario_check?.detail?.data_source) || "live";
    return `<tr class="clickable" data-href="#/tier1?run=${encodeURIComponent(tr.run_id)}">
      <td><b>${esc(tr.run_id)}</b><div class="faint small">${esc(a.attempt_id)}, ${tr.attempts} lần chạy</div></td>
      <td>${pill(a.status)}${a.error_message ? `<div class="small" style="color:var(--bad)">${esc(a.error_message)}</div>` : ""}</td>
      <td>${stepsOf(a)}</td>
      <td class="small">${src === "snapshot_file" ? "file export" : "Prometheus"}<div class="faint">${esc(when(a.started_at))}</div></td>
      <td>${statusBar(tr.dependency_status_counts)}<div class="faint small">${Object.values(tr.dependency_status_counts).reduce((x, y) => x + y, 0)} cạnh</div></td>
      <td class="num">${tr.pending_review ? `<a href="#/review?run=${encodeURIComponent(tr.run_id)}">${tr.pending_review}</a>` : `<span class="faint">0</span>`}</td></tr>`;
  }).join("");
  return head("Tổng quan", "Kết quả chính thức của mỗi trial là lần chạy thành công gần nhất. Trang tự làm mới mỗi 3 giây.", refreshBtn) + running + `
    <div class="tally">
      <a href="#/tier1"><strong>${num(total)}</strong><span>cạnh đang theo dõi</span></a>
      <a href="#/tier1?status=OBSERVED_STRONG"><strong>${num(t.OBSERVED_STRONG || 0)}</strong><span>quan sát mạnh</span></a>
      <a href="#/tier1?status=OBSERVED_WEAK" class="${t.OBSERVED_WEAK ? "is-warn" : ""}"><strong>${num(t.OBSERVED_WEAK || 0)}</strong><span>quan sát yếu</span></a>
      <a href="#/review" class="${rv.total ? "is-warn" : ""}"><strong>${num(rv.total)}</strong><span>việc chờ duyệt${rv.by_urgency.high ? `, ${rv.by_urgency.high} khẩn` : ""}</span></a>
      <a href="#/alerts" class="${ov.ops_alerts ? "is-bad" : ""}"><strong>${num(ov.ops_alerts)}</strong><span>cảnh báo vận hành</span></a>
      <a href="#/exceptions" class="${exc.EXPIRED ? "is-bad" : ""}"><strong>${num(exc.ACTIVE || 0)}</strong><span>ngoại lệ còn hạn${exc.EXPIRED ? `, ${exc.EXPIRED} quá hạn` : ""}</span></a>
      <a href="#/blocked" class="${ov.blocked_flows ? "is-bad" : ""}"><strong>${num(ov.blocked_flows)}</strong><span>kết nối bị chặn</span></a>
    </div>
    <div class="panel flush"><div class="table-wrap"><table>
      <thead><tr><th>Trial</th><th>Lần chạy gần nhất</th><th>Các bước</th><th>Nguồn dữ liệu</th><th>Trạng thái các cạnh</th><th class="num">Chờ duyệt</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="6">${empty("Chưa có lần chạy nào.", `<p>Chạy Batch Orchestrator, hoặc nạp file export bằng <code>python -m orchestration.cli_replay --db … trial-*.json</code>.</p>`)}</td></tr>`}</tbody>
    </table></div></div>`;
};
views.overview.poll = 3000;

views.tier1 = async (p) => {
  const ov = await getOverview();
  const deps = await api.dependencies({ run_id: p.run });
  const term = (p.q || "").toLowerCase();
  const rows = deps.filter((d) => (!p.status || d.dependency_status === p.status || d.tier2_status === p.status)
    && (!term || `${d.source_canonical_service} ${d.destination_canonical_service}`.toLowerCase().includes(term)));
  const win = windowDays(deps);
  const counts = {};
  for (const d of deps) counts[d.dependency_status] = (counts[d.dependency_status] || 0) + 1;
  const statusOpts = ["", ...STATUS_ORDER, "CONFIDENT", "CONFLICTING_EVIDENCE", "NEEDS_MONITORING", "INSUFFICIENT_BASIS", "REJECTED_WITH_EVIDENCE"]
    .map((s) => `<option value="${s}"${s === (p.status || "") ? " selected" : ""}>${s ? STATUS[s][0] + (counts[s] ? ` (${counts[s]})` : "") : "Mọi trạng thái"}</option>`).join("");
  const body = rows.map((d) => `<tr class="clickable" data-edge="${d.id}">
    <td>${depEdge(d)}${p.run ? "" : `<div class="faint small">${esc(d.run_id)}</div>`}</td>
    <td>${pill(d.dependency_status)}${d.tier2_status ? " " + pill(d.tier2_status) : ""}${d.decision_action ? `<div class="small muted">Người duyệt: ${esc(ACTION[d.decision_action] || d.decision_action)}</div>` : ""}</td>
    <td class="num">${d.score === null || d.score === undefined ? "–" : Number(d.score).toFixed(2)}</td>
    <td class="num">${num(d.count)}</td>
    <td>${daysStrip(d, win)}</td>
    <td class="small">${esc(d.config_finding || "–")}</td>
    <td>${flags(d.flags)}</td></tr>`).join("");
  return head("Cạnh Tầng 1", "Mỗi dòng là 1 cạnh phụ thuộc Tầng 1 đã chấm. Bấm 1 cạnh để xem đặc trưng, bằng chứng config và lưu lượng.",
    `${trialSelect(ov, p.run)}<label class="field"><span>Trạng thái</span><select data-param="status">${statusOpts}</select></label>
     <label class="field"><span>Tìm service</span><input data-param="q" value="${esc(p.q || "")}" placeholder="vd. cartservice"></label>${refreshBtn}`) + `
    <div class="panel flush"><div class="table-wrap"><table>
      <thead><tr><th>Cạnh</th><th>Kết luận</th><th class="num">Điểm</th><th class="num">Request</th><th>7 ngày quan sát</th><th>Config</th><th>Cờ</th></tr></thead>
      <tbody>${body || `<tr><td colspan="7">${empty("Không có cạnh nào khớp bộ lọc.")}</td></tr>`}</tbody></table></div></div>
    <p class="small muted">${rows.length} / ${deps.length} cạnh. Ô xanh là ngày có lưu lượng; màu vàng khi cạnh chỉ xuất hiện ≤ 2 ngày.</p>`;
};

views.traffic = async (p) => {
  const ov = await getOverview();
  const run = p.run || trialIds(ov)[0];
  if (!run) return head("Lưu lượng") + empty("Chưa có trial nào.");
  const data = await api.trafficSeries({ run_id: run, include_dropped: p.dropped ? "true" : "" });
  const series = data.series;
  const edges = new Map();
  for (const s of series) {
    const e = edges.get(s.identity_key) || { key: s.identity_key, series: [], count: 0, errors: 0, days: new Set(), protocol: s.protocol, port: s.port, port_source: s.port_source };
    e.series.push(s); e.count += s.count; e.errors += s.error_count;
    for (const d of Object.keys(s.daily_counts || {})) if (s.daily_counts[d] > 0) e.days.add(d);
    e.distinct = Math.max(e.distinct || 0, s.distinct_days, e.days.size);
    edges.set(s.identity_key, e);
  }
  const list = [...edges.values()].sort((a, b) => b.count - a.count);
  const allDays = [...new Set(series.flatMap((s) => Object.keys(s.daily_counts || {})))].sort();
  const win = allDays.length ? windowDays([{ traffic_days: allDays }]) : null;
  const hist = {};
  for (const e of list) hist[Math.min(7, e.distinct || 0)] = (hist[Math.min(7, e.distinct || 0)] || 0) + 1;
  const proto = {};
  for (const s of series) proto[s.protocol] = (proto[s.protocol] || 0) + 1;
  const unknownPort = series.filter((s) => s.port === null || s.port_source === "unknown").length;
  const withErr = series.filter((s) => s.error_count > 0).length;
  const sel = p.key ? edges.get(p.key) : null;
  let detail = "";
  if (sel) {
    const sum = {};
    for (const s of sel.series) for (const [d, v] of Object.entries(s.daily_counts || {})) sum[d] = (sum[d] || 0) + v;
    detail = `<div class="panel"><div class="page-head" style="margin-bottom:8px"><div><h2>${fromIdentity(sel.key)}</h2>
      <p class="muted small">${sel.series.length} series, nguồn port: ${esc(sel.port_source || "–")}</p></div>
      <a href="#/traffic?run=${encodeURIComponent(run)}">Bỏ chọn</a></div>
      ${dailyBars(win || Object.keys(sum).sort(), sum)}
      <div class="table-wrap"><table><thead><tr><th>Path</th><th class="num">Request</th><th class="num">Lỗi</th><th>Loại</th><th>Nguồn</th><th>Cờ</th></tr></thead><tbody>
      ${sel.series.map((s) => `<tr><td class="id">${esc(s.path || "(không có path)")}</td><td class="num">${num(s.count)}</td><td class="num">${num(s.error_count)}</td>
        <td class="small">${esc(s.traffic_class || "–")}</td><td class="small">${esc(s.evidence_source || "")}${s.kept_for_trial ? "" : ` <span class="pill">bị loại khi tách trial</span>`}</td><td>${flags(s.flags)}</td></tr>`).join("")}
      </tbody></table></div></div>`;
  }
  const notices = [];
  if (!series.length) notices.push(`<div class="notice warn"><b>Attempt này chưa có series nào được lưu.</b> Các lần chạy trước 10/12 chưa ghi bảng <code>traffic_series</code>; chạy lại trial hoặc nạp lại file export.</div>`);
  if (series.length && !proto.TCP) notices.push(`<div class="notice warn"><b>Không có series TCP.</b> Kết nối TCP sống lâu chỉ thấy được qua metric byte; kiểm tra bước thu lưu lượng trước khi đọc kết quả Tầng 1.</div>`);
  if (series.length && unknownPort === series.length) notices.push(`<div class="notice warn"><b>Mọi series đều chưa biết port.</b> Port được suy từ Service ở bước sau.</div>`);
  return head("Lưu lượng", `Series Prometheus của attempt <code>${esc(data.attempt_id || "–")}</code>, gộp theo cạnh.`,
    `${trialSelect(ov, run, { all: false })}<label class="field"><span>Hiển thị</span><select data-param="dropped"><option value="">Chỉ series của trial</option><option value="1"${p.dropped ? " selected" : ""}>Gồm series bị loại</option></select></label>${refreshBtn}`) +
    notices.join("") + `
    <div class="tally">
      <div><strong>${num(series.length)}</strong><span>series</span></div>
      <div><strong>${num(list.length)}</strong><span>cạnh</span></div>
      <div><strong class="text">${Object.entries(proto).map(([k, v]) => `${v} ${esc(k)}`).join(", ") || "–"}</strong><span>series theo giao thức</span></div>
      <div class="${unknownPort ? "is-warn" : ""}"><strong>${series.length ? Math.round((100 * unknownPort) / series.length) : 0}%</strong><span>series chưa biết port</span></div>
      <div class="${withErr ? "is-warn" : ""}"><strong>${num(withErr)}</strong><span>series có lỗi</span></div>
    </div>
    ${detail}
    <div class="grid-2">
      <div class="panel"><h2>Số ngày có lưu lượng</h2><p class="small muted">Cạnh thưa (≤ 2 ngày) là nhóm dễ bị bỏ sót nhất.</p>${daysHistogram(hist)}</div>
      <div class="panel"><h2>15 cạnh nhiều request nhất</h2><p class="small muted">Thang log, để cạnh vài request vẫn nhìn thấy cạnh cả triệu request.</p>
        ${logBars(list.slice(0, 15).map((e) => { const [, s, , , d] = e.key.split("|"); return { label: `${s} → ${d}`, value: e.count }; }))}</div>
    </div>
    <div class="panel flush"><div class="table-wrap"><table>
      <thead><tr><th>Cạnh</th><th class="num">Series</th><th class="num">Request</th><th class="num">Lỗi</th><th>7 ngày quan sát</th><th>Nguồn port</th></tr></thead>
      <tbody>${list.map((e) => `<tr class="clickable${p.key === e.key ? " selected" : ""}" data-href="#/traffic?run=${encodeURIComponent(run)}&key=${encodeURIComponent(e.key)}">
        <td>${fromIdentity(e.key)}</td><td class="num">${e.series.length}</td><td class="num">${num(e.count)}</td><td class="num">${num(e.errors)}</td>
        <td>${daysStrip({ traffic_days: [...e.days], distinct_days: e.distinct }, win)}</td><td class="small">${esc(e.port_source || "–")}</td></tr>`).join("")
        || `<tr><td colspan="6">${empty("Không có series nào.")}</td></tr>`}</tbody></table></div></div>`;
};

views.config = async (p) => {
  const ov = await getOverview();
  const run = p.run || trialIds(ov)[0];
  if (!run) return head("Config Collector") + empty("Chưa có trial nào.");
  const tr = ov.trials.find((t) => t.run_id === run);
  const attempt = tr?.official_attempt_id || tr?.latest_attempt.attempt_id;
  const [quality, items, extractions, deps] = await Promise.all([
    api.quality({ attempt_id: attempt }), api.configItems({ attempt_id: attempt, funnel_status: p.funnel }),
    api.configExtractions({ attempt_id: attempt }), api.dependencies({ run_id: run }),
  ]);
  const q = quality.find((r) => r.module === "config_collector") || {};
  const step = tr?.latest_attempt.steps?.config_collector;
  const replayed = step?.detail?.replayed_from_file;
  const funnel = [
    ["Workload đã quét", q.workloads_scanned], ["Item config thu được", q.items_collected], ["Bị ghi đè khi gộp", q.items_overridden],
    ["Bị phễu loại", q.items_dropped_by_funnel ? Object.entries(q.items_dropped_by_funnel).map(([k, v]) => `${v} ${k}`).join(", ") : null],
    ["Đoạn gửi LLM", q.chunks_sent], ["Lời gọi LLM", q.llm_calls], ["Lấy lại từ cache", q.llm_cache_hits],
    ["Tham chiếu trích ra", q.refs_extracted], ["Bị chặn vì không có trong nguồn", q.refs_rejected_ungrounded],
    ["Bằng chứng giữ cho trial", q.evidence_kept_for_trial],
  ];
  const withConfig = deps.filter((d) => d.config_finding);
  const funnelOpts = ["", ...new Set(items.map((i) => i.funnel_status))];
  return head("Config Collector", `Collector đã thấy gì và giữ, loại gì trong attempt <code>${esc(attempt || "–")}</code>.`,
    `${trialSelect(ov, run, { all: false })}${refreshBtn}`) +
    (replayed ? `<div class="notice"><b>Attempt này nạp từ file export.</b> File chỉ chứa kết quả cuối của Collector, nên không có số liệu từng bước, item config và candidate. Bằng chứng nguyên văn của từng cạnh vẫn xem được ở bảng dưới.</div>` : "") + `
    <div class="grid-2">
      <div class="panel"><h2>Phễu xử lý</h2><p class="small muted">Theo đúng thứ tự các bước của Collector.</p>
        <ol class="small" style="margin:0;padding-left:20px">${funnel.map(([k, v]) => `<li>${esc(k)}: <b>${v === null || v === undefined ? "–" : esc(typeof v === "number" ? num(v) : v)}</b></li>`).join("")}</ol></div>
      <div class="panel"><h2>Cạnh có bằng chứng config</h2>
        ${withConfig.length ? `<div class="table-wrap"><table><thead><tr><th>Cạnh</th><th>Kết quả</th><th>Kết luận Tầng 1</th></tr></thead><tbody>
          ${withConfig.map((d) => `<tr class="clickable" data-edge="${d.id}"><td>${depEdge(d, false)}</td><td class="small">${esc(d.config_finding)}${d.config_match_level ? ` (${esc(d.config_match_level)})` : ""}</td><td>${pill(d.dependency_status)}</td></tr>`).join("")}
          </tbody></table></div>` : empty("Không cạnh nào có bằng chứng config.")}</div>
    </div>
    <div class="panel flush"><h2>Candidate và kết quả kiểm tra</h2><div class="table-wrap"><table>
      <thead><tr><th>Item</th><th>Trích dẫn</th><th>Host:port</th><th>Kết quả</th><th>Lý do</th><th>Cờ</th></tr></thead><tbody>
      ${extractions.map((x) => `<tr><td class="id">${esc(x.item_id)}</td><td><div class="quote">${esc(x.quote)}</div></td><td class="id">${esc(x.host || "–")}${x.port ? ":" + esc(x.port) : ""}</td>
        <td>${pill(x.validation_status, x.validation_status)}</td><td class="small">${esc(x.unresolved_reason || x.external_kind || "")}</td><td>${flags(x.flags)}</td></tr>`).join("")
        || `<tr><td colspan="6">${empty("Không có candidate nào được lưu cho attempt này.")}</td></tr>`}</tbody></table></div></div>
    <div class="panel flush"><h2>Item config</h2>
      <div class="toolbar" style="padding:0 16px 10px"><label class="field"><span>Trạng thái phễu</span><select data-param="funnel">${funnelOpts.map((f) => `<option value="${esc(f)}"${f === (p.funnel || "") ? " selected" : ""}>${f || "Tất cả"}</option>`).join("")}</select></label></div>
      <div class="table-wrap"><table><thead><tr><th>Workload / container</th><th>Nguồn</th><th>Khoá</th><th>Giá trị (đã che)</th><th>Phễu</th></tr></thead><tbody>
      ${items.map((i) => `<tr><td class="id">${esc(i.workload)}<div class="faint">${esc(i.container)} (${esc(i.container_type)})</div></td><td class="small">${esc(i.source_kind)}<div class="faint">${esc(i.source_ref || "")}</div></td>
        <td class="id">${esc(i.item_key)}</td><td><div class="quote">${esc(i.value)}</div></td><td class="small">${esc(i.funnel_status)}</td></tr>`).join("")
        || `<tr><td colspan="5">${empty("Không có item config nào được lưu cho attempt này.")}</td></tr>`}</tbody></table></div></div>`;
};

views.tier2 = async (p, arg) => {
  if (arg) return sessionView(arg);
  const sessions = await api.sessions({});
  return head("Phiên Tầng 2", "Mỗi phiên xử lý 1 cạnh được Tầng 1 chuyển lên. Bấm 1 phiên để xem từng vòng suy luận và tool đã gọi.", refreshBtn) + `
    <div class="panel flush"><div class="table-wrap"><table>
      <thead><tr><th>Cạnh</th><th>Phiên</th><th>Kết quả</th><th class="num">Vòng</th><th class="num">Tool đã gọi</th><th>Dừng vì</th><th>Bắt đầu</th></tr></thead><tbody>
      ${sessions.map((s) => `<tr class="clickable" data-href="#/tier2/${encodeURIComponent(s.run_id)}">
        <td>${fromIdentity(s.edge_identity_key)}</td><td class="id small">${esc(s.run_id)}</td>
        <td>${s.phase === "RUNNING" ? pill("RUNNING") : pill(s.tier2_status || s.phase, s.tier2_status ? null : s.phase)}${s.manual_abort_flag ? ` <span class="pill warn">đã bấm dừng</span>` : ""}</td>
        <td class="num">${s.rounds}</td><td class="num">${s.tool_calls}${s.tool_errors ? ` <span class="pill bad">${s.tool_errors} lỗi</span>` : ""}${s.injection_flags ? ` <span class="pill bad">${s.injection_flags} cờ injection</span>` : ""}</td>
        <td class="small">${esc(s.stop_reason || s.stopped_by || "–")}</td><td class="small">${esc(when(s.session_started_at))}</td></tr>`).join("")
        || `<tr><td colspan="7">${empty("Chưa có phiên Tầng 2 nào.", "<p>Các lần chạy hiện có đều bỏ qua Tầng 2, hoặc không có cạnh nào được chuyển lên.</p>")}</td></tr>`}</tbody></table></div></div>`;
};

async function sessionView(id) {
  const s = await api.session(id);
  const byIter = {};
  for (const t of s.trace) (byIter[t.iteration] ||= []).push(t);
  const rounds = s.rounds.map((r) => {
    const calls = (byIter[r.iteration] || []).map((t) => `<div class="call">
      <div><b class="id">${esc(t.tool_name)}</b> ${pill(t.status, t.status)} <span class="faint small">giả thuyết ${esc(t.hypothesis_id)}${t.stance ? `, ${esc(t.stance)}` : ""}</span>
      ${t.injection_flagged ? `<span class="pill bad">cờ injection</span>` : ""}${t.sanitized_flagged ? `<span class="pill warn">đã làm sạch</span>` : ""}${t.truncated ? `<span class="pill">bị cắt</span>` : ""}</div>
      ${t.error_message ? `<div class="small" style="color:var(--bad)">${esc(t.error_message)}</div>` : ""}
      <details><summary class="small">Đầu vào và kết quả</summary><pre class="block">${esc(JSON.stringify(t.tool_input, null, 2))}</pre><pre class="block">${esc(t.tool_output || "")}</pre></details></div>`).join("");
    return `<div class="round${r.reasoning_injection_flagged ? " flagged" : ""}">
      <h3>Vòng ${r.iteration}${r.action ? `: <span class="id">${esc(typeof r.action === "string" ? r.action : JSON.stringify(r.action))}</span>` : ""}</h3>
      ${r.reasoning ? `<p>${esc(r.reasoning)}</p>` : ""}
      ${(r.system_notices || []).length ? `<div class="notice warn small">${r.system_notices.map(esc).join("<br>")}</div>` : ""}
      ${r.new_hypotheses ? `<details><summary class="small">Giả thuyết mới</summary><pre class="block">${esc(JSON.stringify(r.new_hypotheses, null, 2))}</pre></details>` : ""}
      ${r.stance_updates ? `<details><summary class="small">Cập nhật lập trường</summary><pre class="block">${esc(JSON.stringify(r.stance_updates, null, 2))}</pre></details>` : ""}
      ${calls}${r.stopped_by ? `<p class="small"><b>Dừng:</b> ${esc(r.stopped_by)} ${esc(r.stop_reason || "")}</p>` : ""}</div>`;
  }).join("");
  const canAbort = s.phase === "RUNNING" && !s.manual_abort_flag;
  return head("Phiên Tầng 2", `${fromIdentity(s.edge_identity_key)} <span class="id faint">${esc(s.run_id)}</span>`,
    `<a class="btn" href="#/tier2">Danh sách phiên</a>${canAbort ? `<button type="button" class="danger" data-act="abort" data-id="${esc(s.run_id)}">Dừng phiên này</button>` : ""}${refreshBtn}`) +
    (s.manual_abort_flag ? `<div class="notice warn"><b>Đã yêu cầu dừng.</b> Tầng 2 sẽ dừng ở cuối vòng đang chạy; các cạnh khác vẫn chạy tiếp.</div>` : "") +
    `<div class="panel">${rounds || empty("Phiên chưa có vòng nào.")}</div>`;
}

// ---------- quyết định
function fieldsFor(reason, action) {
  const f = [];
  if (action === "SUBMIT_SELECTOR") {
    f.push({ name: "pod_selector", label: "Nhãn pod đích (mỗi dòng key=value)", type: "textarea", placeholder: "app=cartservice" });
    f.push({ name: "ip_block", label: "Hoặc dải IP (CIDR)", placeholder: "10.0.0.0/24" });
  }
  if (action === "EXTEND_EXCEPTION") {
    f.push({ name: "new_expires_at", label: "Hạn mới", type: "datetime-local", required: true, hint: "Tối đa 7 ngày tính từ bây giờ." });
    f.push({ name: "reason", label: "Lý do gia hạn", required: true });
  }
  if (action === "MAKE_PERMANENT") f.push({ name: "gitops_ref", label: "PR hoặc commit hợp thức hoá", required: true, placeholder: "https://github.com/…/pull/42" });
  if (action === "OVERRIDE_WITH_JUSTIFICATION") f.push({ name: "justification", label: "Lý do ghi đè (ít nhất 10 ký tự)", type: "textarea", required: true });
  if (action === "ATTRIBUTE") f.push({ name: "owner", label: "Người hoặc nhóm chịu trách nhiệm", required: true });
  if (reason === "TOOL_ADMIN_ATTENTION") f.push({ name: "note", label: "Đã xử lý gì", type: "textarea", required: true });
  if (reason === "BLOCKED_CONNECTION" && action === "APPROVE") f.push({ name: "exception_id", label: "Mã ngoại lệ đã mở", required: true, placeholder: "exc_…", hint: "Mở ngoại lệ ở trang Ngoại lệ khẩn cấp trước." });
  if (reason === "BLOCKED_CONNECTION" && action === "REJECT") f.push({ name: "incident_note", label: "Ghi chú sự cố", type: "textarea", required: true });
  if (!f.some((x) => x.name === "note")) f.push({ name: "note", label: "Ghi chú (không bắt buộc)", type: "textarea" });
  return f;
}
function decisionForm(item, action) {
  const fields = fieldsFor(item.reason_code, action).map((x) => `<label class="field${x.type === "textarea" ? " wide" : ""}"><span>${esc(x.label)}${x.required ? " <b>*</b>" : ""}</span>
    ${x.type === "textarea" ? `<textarea name="${x.name}" ${x.required ? "required" : ""} placeholder="${esc(x.placeholder || "")}"></textarea>`
      : `<input name="${x.name}" type="${x.type || "text"}" ${x.required ? "required" : ""} placeholder="${esc(x.placeholder || "")}">`}
    ${x.hint ? `<span class="hint">${esc(x.hint)}</span>` : ""}</label>`).join("");
  const allTrials = item.target_ref?.run_id
    ? `<label class="small" style="display:flex;gap:6px;align-items:center;margin-top:8px"><input type="checkbox" name="__all_trials"> Áp dụng cho cạnh này ở mọi trial, không chỉ ${esc(item.target_ref.run_id)}</label>` : "";
  return `<form class="decision" data-item='${esc(JSON.stringify({ reason_code: item.reason_code, target_ref: item.target_ref }))}' data-action="${action}">
    <div class="form-grid">${fields}</div>${allTrials}
    <div class="toolbar" style="margin-top:10px"><button class="primary" type="submit">${esc(actionLabel(item.reason_code, action))}</button><button type="button" data-act="cancel-form">Huỷ</button></div></form>`;
}
function payloadFrom(form) {
  const data = Object.fromEntries(new FormData(form).entries());
  const out = {};
  for (const [k, v] of Object.entries(data)) {
    const s = String(v).trim();
    if (!s || k.startsWith("__")) continue;
    if (k === "pod_selector") {
      const sel = {};
      for (const line of s.split(/\n|,/)) { const [a, ...b] = line.split("="); if (a?.trim() && b.length) sel[a.trim()] = b.join("=").trim(); }
      out.pod_selector = sel;
    } else if (k === "new_expires_at") out.new_expires_at = new Date(s).toISOString();
    else out[k] = s;
  }
  return out;
}
function reviewer() {
  const v = $("#reviewer").value.trim();
  if (!v) { $("#reviewer").focus(); throw new Error("Nhập tên người duyệt ở góc dưới bên trái trước khi quyết định."); }
  return v;
}
function itemTarget(i) {
  if (i.identity_key) return `${fromIdentity(i.identity_key)}${i.run_id ? ` <span class="faint small">${esc(i.run_id)}</span>` : ""}`;
  if (i.exception) return `${edgeLabel(i.exception.source_service, i.exception.destination_service, { srcNs: i.exception.source_namespace, dstNs: i.exception.destination_namespace, proto: i.exception.protocol, port: i.exception.port })} <span class="id faint">${esc(i.target_ref.exception_id)}</span>`;
  if (i.blocked) { const b = i.blocked; return edgeLabel(b.source_workload, b.destination_workload, { srcNs: b.source_namespace, dstNs: b.destination_namespace, proto: b.protocol, port: b.port }); }
  if (i.change) return `<span class="id">${esc(i.target_ref.resource_kind)}/${esc(i.target_ref.namespace)}/${esc(i.target_ref.name)}</span>`;
  if (i.tier2_session_id) return `<span class="id">${esc(i.tier2_session_id)}</span>`;
  return `<span class="id">${esc(JSON.stringify(i.target_ref))}</span>`;
}
function itemContext(i) {
  const bits = [];
  if (i.dependency_status) bits.push(pill(i.dependency_status));
  if (i.tier2_status) bits.push(pill(i.tier2_status));
  if (i.manual_selector_reason) bits.push(`<span class="small muted">${esc(i.manual_selector_reason)}</span>`);
  if (i.exception) bits.push(`<span class="small muted">Người mở: ${esc(i.exception.requested_by)}, phiếu ${esc(i.exception.ticket)}, hết hạn ${esc(when(i.exception.effective_expires_at))}. ${i.traffic_support ? "Vẫn còn lưu lượng thật." : "Không còn lưu lượng thật hỗ trợ."}</span>`);
  if (i.change) bits.push(`<span class="small muted">${esc(i.change.change_type)} bởi <span class="id">${esc(i.change.actor)}</span> lúc ${esc(when(i.change.changed_at))} (${esc(i.change.source)})</span>`);
  if (i.blocked) bits.push(`<span class="small muted">Bị chặn ${num(i.blocked.block_count)} lần, gần nhất ${esc(when(i.blocked.last_seen))}, báo bởi ${esc(i.blocked.reporters)}</span>`);
  if (i.consecutive_errors) bits.push(`<span class="small muted">Tool <span class="id">${esc(i.tool_name)}</span> lỗi ${i.consecutive_errors} lần liên tiếp: ${esc(i.last_error || "")}</span>`);
  let quotes = "";
  if (i.config_evidence?.length) quotes = i.config_evidence.flatMap((c) => (c.evidence_refs || []).map((r) =>
    `<div class="small muted">${esc(r.source_kind)} <span class="id">${esc(r.key)}</span> trong ${esc(r.container)}</div><div class="quote">${esc(r.quote)}</div>`)).join("");
  return `<div class="toolbar">${bits.join(" ")}</div>${quotes}`;
}
function queueRow(i) {
  const [ul, uc] = URGENCY[i.urgency] || [i.urgency, ""];
  const resolved = i.resolved_by;
  return `<div class="panel queue-item" data-qid="${esc(i.queue_item_id)}">
    <div class="page-head" style="margin-bottom:6px;align-items:flex-start"><div>
      <h3>${esc(REASON[i.reason_code] || i.reason_code)} <span class="pill ${uc}">${esc(ul)}</span></h3>
      <div>${itemTarget(i)}</div></div>
      <div class="toolbar">${resolved ? `<span class="pill ok">Đã quyết: ${esc(actionLabel(i.reason_code, resolved.action))} bởi ${esc(resolved.decided_by)}</span>`
        : i.allowed_actions.map((a) => `<button type="button" data-act="open-form" data-action="${a}">${esc(actionLabel(i.reason_code, a))}</button>`).join("")}
        ${i.evidence_id ? `<button type="button" data-edge="${i.evidence_id}">Xem bằng chứng</button>` : ""}
        ${i.tier2_session_id ? `<a class="btn" href="#/tier2/${encodeURIComponent(i.tier2_session_id)}">Xem phiên Tầng 2</a>` : ""}</div></div>
    ${itemContext(i)}<div class="form-slot"></div></div>`;
}
let queueCache = [];

views.review = async (p) => {
  const ov = await getOverview();
  const items = await api.reviewQueue({ run_id: p.run, reason_code: p.reason, include_resolved: p.resolved ? "true" : "" });
  queueCache = items;
  const reasons = ov.review.by_reason;
  const reasonOpts = ["", ...Object.keys(REASON)].map((r) => `<option value="${r}"${r === (p.reason || "") ? " selected" : ""}>${r ? `${REASON[r]}${reasons[r] ? ` (${reasons[r]})` : ""}` : "Mọi loại việc"}</option>`).join("");
  return head("Hàng đợi duyệt", "Mỗi việc chỉ hiện đúng các lựa chọn hợp lệ với loại của nó. Quyết định được ghi thêm, không sửa hay xoá quyết định cũ.",
    `${trialSelect(ov, p.run)}<label class="field"><span>Loại việc</span><select data-param="reason">${reasonOpts}</select></label>
     <label class="field"><span>Hiển thị</span><select data-param="resolved"><option value="">Chỉ việc chưa xử lý</option><option value="1"${p.resolved ? " selected" : ""}>Gồm cả việc đã xử lý</option></select></label>${refreshBtn}`) +
    (items.length ? items.map(queueRow).join("") : `<div class="panel">${empty("Không còn việc nào chờ duyệt.", "<p>Việc mới sẽ xuất hiện khi có lần chạy mới hoặc Continuity Monitor phát hiện thay đổi.</p>")}</div>`);
};

views.alerts = async (p) => {
  const items = await api.opsAlerts({ include_resolved: p.resolved ? "true" : "" });
  queueCache = items.map((a) => ({ ...a, queue_item_id: `alert:${a.tier2_session_id}:${a.tool_name}`, urgency: "high" }));
  return head("Cảnh báo vận hành", "Lỗi hạ tầng của Tầng 2 (tool hỏng, token hết hạn…), tách riêng khỏi quyết định về phụ thuộc.",
    `<label class="field"><span>Hiển thị</span><select data-param="resolved"><option value="">Chưa xử lý</option><option value="1"${p.resolved ? " selected" : ""}>Gồm cả đã xử lý</option></select></label>${refreshBtn}`) +
    (queueCache.length ? queueCache.map(queueRow).join("") : `<div class="panel">${empty("Không có cảnh báo vận hành.")}</div>`);
};

// ---------- Continuity
views.exceptions = async (p, arg) => {
  if (arg === "new") return exceptionForm(p);
  const list = await api.exceptions({ status: p.status });
  const statusOpts = ["", "ACTIVE", "EXPIRED", "REVOKED", "MADE_PERMANENT"].map((s) => `<option value="${s}"${s === (p.status || "") ? " selected" : ""}>${s ? STATUS[s][0] : "Mọi trạng thái"}</option>`).join("");
  return head("Ngoại lệ khẩn cấp", "Mở tạm đúng 1 cổng khi có sự cố. Người mở phải khai lý do và phiếu; hạn tối đa 7 ngày; quá hạn sẽ vào hàng đợi duyệt, không tự gỡ.",
    `<label class="field"><span>Trạng thái</span><select data-param="status">${statusOpts}</select></label><a class="btn primary" href="#/exceptions/new" style="background:var(--info);color:#fff;border-color:var(--info)">Khai báo ngoại lệ</a>${refreshBtn}`) + `
    <div class="panel flush"><div class="table-wrap"><table><thead><tr><th>Ngoại lệ</th><th>Kết nối được mở</th><th>Người mở / phiếu</th><th>Lý do</th><th>Trạng thái</th><th>Hạn hiện hành</th></tr></thead><tbody>
    ${list.map((e) => `<tr class="clickable" data-exc="${esc(e.exception_id)}"><td class="id">${esc(e.exception_id)}<div class="faint">${esc(e.resource_name)}</div></td>
      <td>${edgeLabel(e.source_service, e.destination_service, { srcNs: e.source_namespace, dstNs: e.destination_namespace, proto: e.protocol, port: e.port })}</td>
      <td>${esc(e.requested_by)}<div class="faint small">${esc(e.ticket)}</div></td><td class="small">${esc(e.reason)}</td><td>${pill(e.status)}</td>
      <td class="small">${esc(when(e.effective_expires_at))}<div class="${e.status === "EXPIRED" ? "" : "faint"}" style="${e.status === "EXPIRED" ? "color:var(--bad)" : ""}">${e.status === "ACTIVE" || e.status === "EXPIRED" ? esc(ago(e.effective_expires_at)) : ""}</div></td></tr>`).join("")
      || `<tr><td colspan="6">${empty("Chưa có ngoại lệ nào.", "<p>Khi cần mở tạm 1 kết nối trong sự cố, khai báo ở đây để có hạn dùng và người chịu trách nhiệm.</p>")}</td></tr>`}</tbody></table></div></div>`;
};

function exceptionForm(p) {
  const max = new Date(Date.now() + 7 * 86400000), def = new Date(Date.now() + 86400000);
  const local = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const f = (name, label, opts = {}) => `<label class="field${opts.wide ? " wide" : ""}"><span>${esc(label)}${opts.required !== false ? " <b>*</b>" : ""}</span>
    ${opts.type === "select" ? `<select name="${name}">${opts.options.map((o) => `<option>${o}</option>`).join("")}</select>`
      : opts.type === "textarea" ? `<textarea name="${name}" ${opts.required !== false ? "required" : ""} placeholder="${esc(opts.placeholder || "")}"></textarea>`
      : `<input name="${name}" type="${opts.type || "text"}" ${opts.required !== false ? "required" : ""} value="${esc(opts.value || "")}" placeholder="${esc(opts.placeholder || "")}" ${opts.attrs || ""}>`}
    ${opts.hint ? `<span class="hint">${esc(opts.hint)}</span>` : ""}</label>`;
  return head("Khai báo ngoại lệ khẩn cấp", "Ngoại lệ mở đúng 1 cổng giữa 2 service. Hệ thống sinh 2 NetworkPolicy (ingress ở namespace đích, egress ở namespace nguồn) để bạn tự áp dụng; công cụ không ghi vào cụm.",
    `<a class="btn" href="#/exceptions">Danh sách ngoại lệ</a>`) + `
    <form class="panel" id="exc-form"><h2>Ai mở và vì sao</h2><div class="form-grid">
      ${f("requested_by", "Người mở", { value: store.get("kltn.reviewer") })}${f("ticket", "Mã phiếu sự cố", { placeholder: "INC-1024" })}
      ${f("reason", "Lý do cụ thể", { type: "textarea", wide: true, placeholder: "Thanh toán lỗi sau khi áp dụng chính sách, cần mở checkout → payment trong lúc sửa" })}</div>
      <h2 style="margin-top:16px">Kết nối được mở</h2><div class="form-grid">
      ${f("source_namespace", "Namespace nguồn", { value: p.src_ns || "shared-eval" })}${f("source_service", "Service nguồn", { value: p.src || "" })}
      ${f("source_service_account", "ServiceAccount nguồn", { required: false, hint: "Không bắt buộc; điền thì ingress chỉ nhận đúng danh tính này." })}
      ${f("destination_namespace", "Namespace đích", { value: p.dst_ns || "shared-eval" })}${f("destination_service", "Service đích", { value: p.dst || "" })}
      ${f("protocol", "Giao thức", { type: "select", options: ["TCP", "UDP", "SCTP", "HTTP", "HTTPS", "GRPC"] })}
      ${f("port", "Cổng", { type: "number", attrs: 'min="1" max="65535"', value: p.port || "" })}
      ${f("expires_at", "Hết hạn lúc", { type: "datetime-local", value: local(def), attrs: `max="${local(max)}"`, hint: "Không có ngoại lệ vô thời hạn. Tối đa 7 ngày." })}
      ${f("blocked_flow_key", "Kết nối bị chặn liên quan", { required: false, value: p.flow || "", placeholder: "ns|workload|ns|workload|proto|port" })}</div>
      <div class="toolbar" style="margin-top:14px"><button class="primary" type="submit">Mở ngoại lệ</button><a class="btn" href="#/exceptions">Huỷ</a></div></form>
    <div id="exc-result"></div>`;
}

views.changes = async (p) => {
  const list = await api.configChanges({ unattributed_only: p.all ? "" : "true" });
  return head("Thay đổi chính sách", "Mọi thay đổi NetworkPolicy đọc từ Kubernetes Audit Log. Thay đổi không đến từ GitOps và không nằm trong ngoại lệ còn hạn sẽ cần người xác nhận.",
    `<label class="field"><span>Hiển thị</span><select data-param="all"><option value="">Chỉ thay đổi không rõ nguồn</option><option value="1"${p.all ? " selected" : ""}>Mọi thay đổi</option></select></label>${refreshBtn}`) + `
    <div class="panel flush"><div class="table-wrap"><table><thead><tr><th>Tài nguyên</th><th>Thay đổi</th><th>Bởi</th><th>Nguồn</th><th>Quy về</th><th>Lúc</th></tr></thead><tbody>
    ${list.map((c) => `<tr><td class="id">${esc(c.resource_kind)}/${esc(c.resource_namespace)}/${esc(c.resource_name)}</td><td>${esc(c.change_type)}</td><td class="id">${esc(c.actor)}</td>
      <td class="small">${esc(c.source)}${c.git_commit_sha ? `<div class="id faint">${esc(c.git_commit_sha.slice(0, 10))}</div>` : ""}</td>
      <td>${c.attributed_to ? `<span class="pill ok">${esc(c.attributed_to === "gitops" ? "GitOps" : c.attributed_to.replace("exception:", "ngoại lệ "))}</span>` : `<span class="pill bad">không rõ nguồn</span>`}</td>
      <td class="small">${esc(when(c.changed_at))}</td></tr>`).join("")
      || `<tr><td colspan="6">${empty(p.all ? "Chưa ghi nhận thay đổi nào." : "Mọi thay đổi đều đã quy được nguồn.", "<p>Dữ liệu do <code>cli_continuity</code> nạp từ Audit Log.</p>")}</td></tr>`}</tbody></table></div></div>`;
};

views.blocked = async (p) => {
  const flows = await api.blocked({});
  let events = "";
  if (p.flow) {
    const ev = await api.blocked({ flow_key: p.flow });
    events = `<div class="panel"><div class="page-head" style="margin-bottom:6px"><h2>Các lần chặn của kết nối đã chọn</h2><a href="#/blocked">Bỏ chọn</a></div>
      <div class="table-wrap"><table><thead><tr><th>Lúc</th><th>IP nguồn → đích</th><th>Báo bởi</th><th>Chi tiết</th></tr></thead><tbody>
      ${ev.map((e) => `<tr><td class="small">${esc(when(e.observed_at))}</td><td class="id">${esc(e.source_ip || "?")} → ${esc(e.destination_ip || "?")}</td><td>${esc(e.reporter)}</td><td><pre class="block" style="margin:0">${esc(JSON.stringify(e.detail || {}, null, 1))}</pre></td></tr>`).join("")}
      </tbody></table></div></div>`;
  }
  return head("Kết nối bị chặn", "Kết nối bị NetworkPolicy chặn sau khi áp dụng, đọc từ log của CNI hoặc ztunnel. Hợp lệ thì mở ngoại lệ; không hợp lệ thì ghi sự cố ở hàng đợi duyệt.", refreshBtn) + events + `
    <div class="panel flush"><div class="table-wrap"><table><thead><tr><th>Kết nối</th><th class="num">Số lần chặn</th><th>Lần đầu / gần nhất</th><th>Báo bởi</th><th></th></tr></thead><tbody>
    ${flows.map((f) => `<tr class="clickable${p.flow === f.flow_key ? " selected" : ""}" data-href="#/blocked?flow=${encodeURIComponent(f.flow_key)}">
      <td>${edgeLabel(f.source_workload, f.destination_workload, { srcNs: f.source_namespace, dstNs: f.destination_namespace, proto: f.protocol, port: f.port })}</td>
      <td class="num">${num(f.block_count)}</td><td class="small">${esc(when(f.first_seen))}<div class="faint">${esc(when(f.last_seen))}</div></td><td class="small">${esc(f.reporters)}</td>
      <td><a class="btn" href="#/exceptions/new?src_ns=${encodeURIComponent(f.source_namespace || "")}&src=${encodeURIComponent(f.source_workload || "")}&dst_ns=${encodeURIComponent(f.destination_namespace || "")}&dst=${encodeURIComponent(f.destination_workload || "")}&port=${encodeURIComponent(f.port || "")}&flow=${encodeURIComponent(f.flow_key)}">Mở ngoại lệ</a></td></tr>`).join("")
      || `<tr><td colspan="5">${empty("Chưa ghi nhận kết nối bị chặn nào.")}</td></tr>`}</tbody></table></div></div>`;
};

views.gatekeeper = async () => {
  const calls = await api.toolCalls(300);
  return head("Gatekeeper Tầng 2", "Mọi lời gọi tool của Tầng 2 đi qua API Server, kể cả lời gọi bị từ chối hoặc bị giới hạn tần suất.", refreshBtn) + `
    <div class="panel flush"><div class="table-wrap"><table><thead><tr><th>Lúc</th><th>Tool</th><th>Phiên gọi</th><th>Kết quả</th><th class="num">Số kết quả</th><th class="num">Thời gian</th><th>Yêu cầu</th></tr></thead><tbody>
    ${calls.map((c) => `<tr><td class="small">${esc(when(c.created_at))}</td><td class="id">${esc(c.tool_name)}</td><td class="id small">${esc(c.caller || "–")}</td>
      <td>${pill(c.status)}${c.reason ? `<div class="small muted">${esc(c.reason)}</div>` : ""}</td><td class="num">${num(c.result_count)}</td>
      <td class="num">${c.latency_ms === null || c.latency_ms === undefined ? "–" : `${Math.round(c.latency_ms)} ms`}</td><td><code class="small">${esc(String(c.request_json).slice(0, 120))}</code></td></tr>`).join("")
      || `<tr><td colspan="7">${empty("Chưa có lời gọi tool nào.")}</td></tr>`}</tbody></table></div></div>`;
};

// ---------------------------------------------------------------- ngăn chi tiết
function closeDrawer() { $("#layer").innerHTML = ""; }
function openDrawer(html) {
  $("#layer").innerHTML = `<div class="drawer-backdrop" data-act="close"></div><aside class="drawer" role="dialog" aria-modal="true" tabindex="-1">${html}</aside>`;
  $(".drawer").focus();
}
async function openEdge(id) {
  openDrawer(`<p class="muted">Đang tải cạnh…</p>`);
  try {
    const [d, trace] = await Promise.all([api.dependency(id), api.configTrace(id)]);
    const ser = d.attempt_id ? await api.trafficSeries({ attempt_id: d.attempt_id, identity_key: d.identity_key }) : { series: [] };
    const win = windowDays([d]);
    const sum = {};
    for (const s of ser.series) for (const [k, v] of Object.entries(s.daily_counts || {})) sum[k] = (sum[k] || 0) + v;
    const evidence = trace.config_evidence.map((c) => `<div style="margin-bottom:10px"><div>${pill(null, c.config_finding)} <span class="small muted">${esc(c.extraction_method)}${c.raw_host ? `, host <span class="id">${esc(c.raw_host)}</span>` : ""}${c.unresolved_reason ? `, ${esc(c.unresolved_reason)}` : ""}</span></div>
      ${(c.evidence_refs || []).map((r) => `<div class="small muted">${esc(r.source_kind)} <span class="id">${esc(r.key)}</span> trong container ${esc(r.container)}</div><div class="quote">${esc(r.quote)}</div>`).join("")}
      ${c.raw_items.map((i) => `<div class="small faint">Nguồn gốc: ${esc(i.source_ref || i.source_kind)}</div>`).join("")}</div>`).join("");
    const decisions = d.decisions.map((x) => `<li>${esc(when(x.decided_at))}: <b>${esc(actionLabel(x.reason_code, x.action))}</b> (${esc(REASON[x.reason_code] || x.reason_code)}) bởi ${esc(x.decided_by)}${x.payload?.note ? ` — ${esc(x.payload.note)}` : ""}</li>`).join("");
    openDrawer(`<div class="drawer-head"><div><h2 style="font-size:18px">${depEdge(d)}</h2>
        <div class="toolbar">${pill(d.dependency_status)}${d.tier2_status ? pill(d.tier2_status) : ""}<span class="small muted">${esc(d.run_id)} / ${esc(d.attempt_id)}${d.is_official_attempt ? "" : " (không phải lần chạy chính thức)"}</span></div></div>
        <button type="button" data-act="close">Đóng</button></div>
      <section><h3>Đặc trưng Tầng 1</h3><dl class="facts">
        <dt>Điểm</dt><dd>${d.score === null || d.score === undefined ? "–" : Number(d.score).toFixed(3)}</dd>
        <dt>Số request</dt><dd>${num(d.count)}</dd>
        <dt>Ngày có lưu lượng</dt><dd>${daysStrip(d, win)}</dd>
        <dt>Tỉ lệ lỗi</dt><dd>${pct(d.error_ratio)}${d.unstable ? ` <span class="pill warn">không ổn định</span>` : ""}</dd>
        <dt>Port</dt><dd>${esc(d.port ?? "chưa biết")} <span class="faint small">${esc(d.port_source || "")}</span></dd>
        <dt>Phạm vi / loại lưu lượng</dt><dd>${esc(d.scope)} / ${esc(d.traffic_class)}</dd>
        <dt>Bằng chứng config</dt><dd>${esc(d.config_finding || "không có")}${d.config_match_level ? ` <span class="faint small">(${esc(d.config_match_level)})</span>` : ""}</dd>
        ${d.escalation_reason ? `<dt>Lý do chuyển Tầng 2</dt><dd>${esc(d.escalation_reason)}</dd>` : ""}
        ${d.manual_selector_reason ? `<dt>Cần selector vì</dt><dd>${esc(d.manual_selector_reason)}</dd>` : ""}
        ${d.auto_allow_reason ? `<dt>Tự cho phép vì</dt><dd>${esc(d.auto_allow_reason)}</dd>` : ""}
        <dt>Cờ</dt><dd>${flags(d.flags) || "–"}</dd>
        <dt>Định danh</dt><dd class="id small">${esc(d.identity_key)}</dd></dl></section>
      <section><h3>Bằng chứng config</h3>${evidence || `<p class="muted">Không có dòng config nào trỏ tới cạnh này.</p>`}</section>
      <section><h3>Lưu lượng theo ngày</h3>${ser.series.length ? dailyBars(win || Object.keys(sum).sort(), sum) + `<div class="table-wrap"><table><thead><tr><th>Path</th><th class="num">Request</th><th class="num">Lỗi</th></tr></thead><tbody>
        ${ser.series.map((s) => `<tr><td class="id">${esc(s.path || "(không có path)")}</td><td class="num">${num(s.count)}</td><td class="num">${num(s.error_count)}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted">Không có series nào được lưu cho cạnh này${d.count ? " (lần chạy trước khi có bảng traffic_series)" : ""}.</p>`}</section>
      ${d.tier2_session ? `<section><h3>Tầng 2</h3><p>${pill(d.tier2_status)} sau ${d.tier2_session.rounds.length} vòng. <a href="#/tier2/${encodeURIComponent(d.tier2_session_id)}">Xem phiên</a></p></section>` : ""}
      <section><h3>Quyết định của người</h3>${decisions ? `<ul class="small">${decisions}</ul>` : `<p class="muted">Chưa có quyết định nào cho cạnh này.</p>`}</section>`);
  } catch (e) { openDrawer(errorBox(e) + `<button type="button" data-act="close">Đóng</button>`); }
}
async function openException(id) {
  openDrawer(`<p class="muted">Đang tải ngoại lệ…</p>`);
  try {
    const [e, yaml] = await Promise.all([api.exception(id), api.exceptionPolicy(id)]);
    const item = { reason_code: "EMERGENCY_EXCEPTION_EXPIRED", target_ref: { exception_id: e.exception_id } };
    const actions = e.status === "ACTIVE" || e.status === "EXPIRED" ? ["EXTEND_EXCEPTION", "REVOKE", "MAKE_PERMANENT"] : [];
    openDrawer(`<div class="drawer-head"><div><h2 style="font-size:18px">${edgeLabel(e.source_service, e.destination_service, { srcNs: e.source_namespace, dstNs: e.destination_namespace, proto: e.protocol, port: e.port })}</h2>
      <div class="toolbar">${pill(e.status)}<span class="id small faint">${esc(e.exception_id)}</span></div></div><button type="button" data-act="close">Đóng</button></div>
      <section><dl class="facts"><dt>Người mở</dt><dd>${esc(e.requested_by)}</dd><dt>Phiếu</dt><dd>${esc(e.ticket)}</dd><dt>Lý do</dt><dd>${esc(e.reason)}</dd>
        <dt>Mở lúc</dt><dd>${esc(when(e.created_at))}</dd><dt>Hết hạn</dt><dd>${esc(when(e.effective_expires_at))} <span class="faint">${esc(ago(e.effective_expires_at))}</span></dd>
        <dt>Còn lưu lượng thật</dt><dd>${e.traffic_support ? "Có, Tầng 1 vẫn thấy cạnh này" : "Không thấy"}</dd></dl></section>
      ${actions.length ? `<section class="queue-item" data-qid="exc:${esc(e.exception_id)}"><h3>Xử lý</h3><div class="toolbar">${actions.map((a) => `<button type="button" data-act="open-form" data-action="${a}">${esc(ACTION[a])}</button>`).join("")}</div><div class="form-slot"></div></section>` : ""}
      <section><div class="page-head" style="margin-bottom:4px"><h3>NetworkPolicy cần áp dụng</h3><a class="btn" href="${api.exceptionPolicyUrl(e.exception_id)}" download="${esc(e.resource_name)}.yaml">Tải YAML</a></div>
        <p class="small muted">Áp dụng bằng <code>kubectl apply -f ${esc(e.resource_name)}.yaml</code>. Công cụ không tự ghi vào cụm.</p><pre class="block">${esc(yaml)}</pre></section>
      <section><h3>Lịch sử quyết định</h3>${e.decisions.length ? `<ul class="small">${e.decisions.map((x) => `<li>${esc(when(x.decided_at))}: <b>${esc(ACTION[x.action] || x.action)}</b> bởi ${esc(x.decided_by)}${x.payload?.reason ? ` — ${esc(x.payload.reason)}` : ""}</li>`).join("")}</ul>` : `<p class="muted">Chưa có.</p>`}</section>`);
    queueCache = [{ ...item, queue_item_id: `exc:${e.exception_id}` }];
  } catch (err) { openDrawer(errorBox(err) + `<button type="button" data-act="close">Đóng</button>`); }
}

// ---------------------------------------------------------------- router
let current = { route: "overview", arg: null, params: {} };
let pollTimer;
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "") || "overview";
  const [path, query = ""] = raw.split("?");
  const [route, ...rest] = path.split("/");
  return { route: views[route] ? route : "overview", arg: rest.length ? decodeURIComponent(rest.join("/")) : null,
    params: Object.fromEntries(new URLSearchParams(query)) };
}
function setParam(name, value) {
  const params = { ...current.params };
  if (value) params[name] = value; else delete params[name];
  if (name === "run") delete params.key;
  const qs = new URLSearchParams(params).toString();
  location.hash = `#/${current.route}${current.arg ? "/" + encodeURIComponent(current.arg) : ""}${qs ? "?" + qs : ""}`;
}
async function render({ quiet = false } = {}) {
  current = parseHash();
  document.querySelectorAll("#nav a").forEach((a) => {
    if (a.dataset.route === current.route) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  const main = $("#main");
  if (!quiet) main.innerHTML = `<p class="muted">Đang tải…</p>`;
  try {
    const html = await views[current.route](current.params, current.arg);
    if (quiet && main.contains(document.activeElement) && document.activeElement.matches("input, select, textarea")) return;
    const y = window.scrollY;
    main.innerHTML = html;
    if (quiet) window.scrollTo(0, y);
    $("#sync").textContent = `Cập nhật lúc ${new Date().toLocaleTimeString("vi-VN")}`;
  } catch (e) {
    if (!quiet) main.innerHTML = head("Lỗi") + errorBox(e);
    $("#sync").textContent = e instanceof ApiError && e.status === 0 ? "Mất kết nối API" : "Lỗi khi tải";
  }
  clearInterval(pollTimer);
  const every = views[current.route].poll;
  if (every) pollTimer = setInterval(() => { if (!document.hidden && !$("#layer").innerHTML) render({ quiet: true }); }, every);
}

async function refreshCounts() {
  try {
    const ov = await getOverview(true);
    const set = (k, n, level) => {
      const el = document.querySelector(`[data-count="${k}"]`);
      if (!el) return;
      el.textContent = n;
      el.className = `count${n ? ` ${level}` : ""}`;
    };
    set("review", ov.review.total, ov.review.by_urgency.high ? "alarm" : "hot");
    set("alerts", ov.ops_alerts, "alarm");
    set("exceptions", (ov.exceptions.ACTIVE || 0) + (ov.exceptions.EXPIRED || 0), ov.exceptions.EXPIRED ? "alarm" : "hot");
    set("changes", ov.unattributed_changes, "alarm");
    set("blocked", ov.blocked_flows, "alarm");
  } catch { /* thanh bên giữ số cũ; trang chính báo lỗi */ }
}

// ---------------------------------------------------------------- sự kiện
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-act], [data-edge], [data-exc], tr[data-href]");
  if (!t) return;
  if (t.matches("tr[data-href]") && !ev.target.closest("a, button")) { location.hash = t.dataset.href; return; }
  if (t.dataset.edge && !ev.target.closest("a")) { openEdge(t.dataset.edge); return; }
  if (t.dataset.exc && !ev.target.closest("a, button")) { openException(t.dataset.exc); return; }
  const act = t.dataset.act;
  if (act === "refresh") { overviewCache = null; render(); refreshCounts(); }
  else if (act === "close") closeDrawer();
  else if (act === "menu") $("#side").classList.toggle("open");
  else if (act === "open-form") {
    const box = t.closest(".queue-item");
    const item = queueCache.find((i) => i.queue_item_id === box.dataset.qid);
    if (item) { box.querySelector(".form-slot").innerHTML = decisionForm(item, t.dataset.action); box.querySelector(".form-slot input, .form-slot textarea")?.focus(); }
  } else if (act === "cancel-form") t.closest(".form-slot").innerHTML = "";
  else if (act === "abort") {
    t.disabled = true;
    try { await api.abortSession(t.dataset.id); toast("Đã yêu cầu dừng phiên. Tầng 2 sẽ dừng ở cuối vòng đang chạy."); render(); }
    catch (e) { toast(e.message, true); t.disabled = false; }
  }
});
document.addEventListener("change", (ev) => {
  const el = ev.target.closest("[data-param]");
  if (el && el.tagName === "SELECT") setParam(el.dataset.param, el.value);
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && $("#layer").innerHTML) closeDrawer();
  const el = ev.target.closest("input[data-param]");
  if (el && ev.key === "Enter") setParam(el.dataset.param, el.value.trim());
});
document.addEventListener("submit", async (ev) => {
  const form = ev.target;
  ev.preventDefault();
  const btn = form.querySelector("button[type=submit]");
  if (form.matches("form.decision")) {
    try {
      const { reason_code, target_ref: ref } = JSON.parse(form.dataset.item);
      const target_ref = { ...ref };
      if (form.elements.__all_trials?.checked) delete target_ref.run_id;
      const body = { reason_code, target_ref, action: form.dataset.action, decided_by: reviewer(), payload: payloadFrom(form) };
      btn.disabled = true;
      await api.decide(body);
      toast(`Đã ghi quyết định: ${actionLabel(reason_code, body.action)}.`);
      overviewCache = null;
      if ($("#layer").innerHTML && reason_code === "EMERGENCY_EXCEPTION_EXPIRED") openException(target_ref.exception_id);
      render({ quiet: true }); refreshCounts();
    } catch (e) { toast(e.message, true); if (btn) btn.disabled = false; }
  } else if (form.id === "exc-form") {
    const data = Object.fromEntries(new FormData(form).entries());
    const body = {};
    for (const [k, v] of Object.entries(data)) if (String(v).trim()) body[k] = String(v).trim();
    body.port = Number(body.port);
    body.expires_at = new Date(data.expires_at).toISOString();
    btn.disabled = true;
    try {
      const rec = await api.createException(body);
      toast(`Đã mở ngoại lệ ${rec.exception_id}. Áp dụng YAML bên dưới để có hiệu lực.`);
      $("#exc-result").innerHTML = `<div class="notice"><b>Đã ghi ngoại lệ ${esc(rec.exception_id)}.</b> Hết hạn ${esc(when(rec.expires_at))}. Bấm vào ngoại lệ trong danh sách để tải YAML.</div>`;
      form.reset(); refreshCounts();
      setTimeout(() => { location.hash = "#/exceptions"; setTimeout(() => openException(rec.exception_id), 300); }, 600);
    } catch (e) { toast(e.message, true); }
    btn.disabled = false;
  }
});

const rv = $("#reviewer");
rv.value = store.get("kltn.reviewer");
rv.addEventListener("change", () => store.set("kltn.reviewer", rv.value.trim()));
$("#theme").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark" ||
    (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "light" : "dark";
  store.set("kltn.theme", document.documentElement.dataset.theme);
});
const savedTheme = store.get("kltn.theme");
if (savedTheme) document.documentElement.dataset.theme = savedTheme;

window.addEventListener("hashchange", () => { closeDrawer(); $("#side").classList.remove("open"); render(); });
render();
refreshCounts();
setInterval(() => { if (!document.hidden) refreshCounts(); }, 5000);
