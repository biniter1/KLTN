// Bảng điều khiển — router theo hash; mỗi màn hình là 1 hàm async trả HTML.
// Ghi chỉ qua các đường API cho phép: quyết định, ngoại lệ, dừng phiên Tầng 2, job, snapshot, cấu hình.
import { api, ApiError } from "./api.js";
import { dailyBars, daysHistogram, logBars } from "./charts.js";
import { dependencyMap, STROKE, strokeGlyph } from "./graph.js";

// ---------------------------------------------------------------- tiện ích
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (n) => (n === null || n === undefined || n === "" ? "–" : Number(n).toLocaleString("vi-VN"));
const pct = (x) => (x === null || x === undefined ? "–" : `${(Number(x) * 100).toFixed(x > 0 && x < 0.01 ? 2 : 1)}%`);
const bytes = (n) => (n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const parseTime = (s) => {
  if (!s) return null;
  if (typeof s === "number") return new Date(s * 1000);
  const d = new Date(/\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(s) ? s.replace(" ", "T") + "Z" : s);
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
  const sec = (Date.now() - d.getTime()) / 1000, a = Math.abs(sec);
  const v = a < 90 ? `${Math.round(a)} giây` : a < 5400 ? `${Math.round(a / 60)} phút` : a < 129600 ? `${Math.round(a / 3600)} giờ` : `${Math.round(a / 86400)} ngày`;
  return sec < 0 ? `còn ${v}` : `${v} trước`;
};
const span = (a, b) => {
  const x = parseTime(a), y = parseTime(b) || new Date();
  if (!x) return "–";
  const s = Math.max(0, (y - x) / 1000);
  return s < 90 ? `${Math.round(s)} giây` : s < 5400 ? `${Math.round(s / 60)} phút` : `${(s / 3600).toFixed(1)} giờ`;
};
const store = {
  get(k, d = "") { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* chế độ riêng tư */ } },
};
let toastTimer;
function toast(msg, bad = false) {
  let el = $(".toast");
  if (!el) { el = document.createElement("div"); el.setAttribute("role", "status"); document.body.append(el); }
  el.className = `toast${bad ? " x" : ""}`;
  el.textContent = msg;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), bad ? 7000 : 3500);
}

// ---------------------------------------------------------------- từ vựng + ký hiệu trạng thái
const TIER2 = {
  CONFIDENT: ["Tầng 2 thấy lời gọi", "c-strong"], CONFLICTING_EVIDENCE: ["Tầng 2 thấy mâu thuẫn", "c-none"],
  NEEDS_MONITORING: ["Tầng 2: cần theo dõi", "c-weak"], INSUFFICIENT_BASIS: ["Tầng 2 chưa đủ căn cứ", "c-weak"],
  REJECTED_WITH_EVIDENCE: ["Tầng 2 đề xuất loại", "c-none"],
};
const STATE = {
  SUCCESS: ["Thành công", "c-strong"], FAILED: ["Lỗi", "c-none"], RUNNING: ["Đang chạy", "c-info"], STOPPED: ["Đã dừng", "c-weak"],
  QUEUED: ["Đang chờ", "c-idle"], EXITED: ["Đã xong", "c-idle"], KILLED: ["Dừng ngay", "c-none"], LOST: ["Mất dấu", "c-none"],
  CANCELLED_BEFORE_START: ["Đã huỷ", "c-idle"],
  ACTIVE: ["Còn hạn", "c-strong"], EXPIRED: ["Quá hạn", "c-none"], REVOKED: ["Đã thu hồi", "c-idle"], MADE_PERMANENT: ["Đã hợp thức", "c-info"],
  OK: ["Cho qua", "c-strong"], REJECTED: ["Bị từ chối", "c-none"], RATE_LIMITED: ["Bị giới hạn", "c-weak"], ERROR: ["Lỗi", "c-none"],
  USER_UPLOADED: ["Tải lên", "c-info"], SYSTEM_CAPTURED: ["Hệ thống chụp", "c-strong"],
};
const st = (status) => {
  const s = STROKE[status];
  if (!s) return sq(status);
  return `<span class="st ${s.cls}">${strokeGlyph(status)}<span>${esc(s.label[0].toUpperCase() + s.label.slice(1))}</span></span>`;
};
const sq = (code, text) => {
  const [label, cls] = STATE[code] || TIER2[code] || [code ?? "–", "c-idle"];
  return `<span class="sq ${cls}"><span>${esc(text || label)}</span></span>`;
};
const REASON = {
  CLEAN_CONFIG_MATCH: "Có trong config, chưa thấy lưu lượng", NEEDS_MANUAL_SELECTOR: "Cần nhập selector",
  HIGH_BLAST_RADIUS: "Đích nhạy cảm", CONFLICTING_EVIDENCE: "Tầng 2 thấy bằng chứng mâu thuẫn",
  AGENT_INSUFFICIENT_BASIS: "Tầng 2 chưa đủ căn cứ", AGENT_REJECTED: "Tầng 2 đề xuất loại",
  TOOL_ADMIN_ATTENTION: "Tool Tầng 2 lỗi liên tiếp", POLICY_WOULD_BREAK: "Policy sẽ chặn kết nối đang dùng",
  POLICY_UNSUPPORTED_BY_EVIDENCE: "Policy thiếu bằng chứng", UNATTRIBUTED_CONFIG_CHANGE: "Thay đổi chính sách không rõ nguồn",
  EMERGENCY_EXCEPTION_EXPIRED: "Ngoại lệ khẩn cấp quá hạn", STALE_PERMISSION: "Quyền không còn lưu lượng",
  BLOCKED_CONNECTION: "Kết nối bị chặn",
};
const ACTION = {
  APPROVE: "Duyệt", REJECT: "Từ chối", SUBMIT_SELECTOR: "Nhập selector", EXTEND_EXCEPTION: "Gia hạn",
  MAKE_PERMANENT: "Hợp thức qua GitOps", ATTRIBUTE: "Gán chủ sở hữu", REVOKE: "Thu hồi", OVERRIDE_WITH_JUSTIFICATION: "Ghi đè có lý do",
};
const ACTION_IN = {
  BLOCKED_CONNECTION: { APPROVE: "Hợp lệ, đã mở ngoại lệ", REJECT: "Không hợp lệ, ghi sự cố" },
  TOOL_ADMIN_ATTENTION: { APPROVE: "Đánh dấu đã xử lý" },
  AGENT_REJECTED: { APPROVE: "Vẫn cho phép", REJECT: "Đồng ý loại" },
  UNATTRIBUTED_CONFIG_CHANGE: { APPROVE: "Chấp nhận thay đổi" },
  CLEAN_CONFIG_MATCH: { APPROVE: "Cho phép", REJECT: "Không cho phép" },
};
const actionLabel = (reason, a) => ACTION_IN[reason]?.[a] || ACTION[a] || a;
const URGENCY = { high: ["Khẩn", "c-none"], medium: ["Vừa", "c-weak"], low: ["Thấp", "c-idle"] };
const tags = (list) => (list || []).map((f) => `<span class="tag">${esc(f)}</span>`).join("");

function edgeLabel(src, dst, { srcNs, dstNs, proto, port } = {}) {
  const ns = (n) => (n && n !== "shared-eval" ? `<span class="ns id">${esc(n)}/</span>` : "");
  return `<span class="edge">${ns(srcNs)}<span class="id">${esc(src)}</span><span class="to" aria-label="tới">→</span>${ns(dstNs)}<span class="id">${esc(dst || "?")}</span>${
    proto ? `<span class="pt">${esc(proto)}${port ? ":" + esc(port) : ""}</span>` : ""}</span>`;
}
const depEdge = (d, withPort = true) => edgeLabel(d.source_canonical_service, d.destination_canonical_service,
  { srcNs: d.source_namespace, dstNs: d.destination_namespace, proto: withPort ? d.protocol : null, port: d.port });
const fromIdentity = (key) => {
  const [srcNs, src, , dstNs, dst, proto, port] = String(key).split("|");
  return edgeLabel(src, dst, { srcNs, dstNs, proto, port: port === "None" ? null : port });
};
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
  const cells = win && have.size
    ? win.map((d) => `<i class="${have.has(d) ? "on" : ""}" title="${d}"></i>`)
    : Array.from({ length: 7 }, (_, i) => `<i class="${i < n ? "on" : ""}"></i>`);
  return `<span class="days${n <= 2 ? " thin" : ""}" role="img" aria-label="${n} trên 7 ngày có lưu lượng">${cells.join("")}</span><span class="days-n">${n}/7</span>`;
}
const STEP = { scenario_check: "kiểm tra", traffic_collector: "lưu lượng", config_collector: "config", tier1: "Tầng 1", tier2: "Tầng 2" };
function stepsOf(a) {
  return Object.entries(STEP).map(([k, name]) => {
    const s = a.steps?.[k];
    if (!s) return `<span class="dim">${name}</span>`;
    if (s.detail?.skipped) return `<span class="dim" title="${esc(s.detail.reason || "")}">${name} (bỏ qua)</span>`;
    const cls = { SUCCESS: "c-strong", FAILED: "c-none", RUNNING: "c-info" }[s.status] || "c-idle";
    return `<span class="sq ${cls}" title="${esc(s.error_message || s.status)}"><span>${name}</span></span>`;
  }).join(" ");
}
const STATUS_ORDER = ["OBSERVED_STRONG", "OBSERVED_WEAK", "NOT_OBSERVED", "NEEDS_MANUAL_SELECTOR", "UNKNOWN"];
const STATUS_COLOR = { OBSERVED_STRONG: "var(--s-strong)", OBSERVED_WEAK: "var(--s-weak)", NOT_OBSERVED: "var(--s-none)", NEEDS_MANUAL_SELECTOR: "var(--s-info)", UNKNOWN: "var(--s-idle)" };
function statusBar(counts) {
  const total = Object.values(counts || {}).reduce((a, b) => a + b, 0);
  if (!total) return `<span class="bar"></span>`;
  return `<span class="bar" role="img" aria-label="${STATUS_ORDER.filter((s) => counts[s]).map((s) => `${STROKE[s].label} ${counts[s]}`).join(", ")}">${
    STATUS_ORDER.filter((s) => counts[s]).map((s) => `<span style="width:${(100 * counts[s]) / total}%;background:${STATUS_COLOR[s]}"></span>`).join("")}</span>`;
}
const empty = (title, body = "") => `<div class="empty"><b>${esc(title)}</b>${body}</div>`;
const errorBox = (e) => `<div class="note x"><b>Không tải được dữ liệu.</b> ${esc(e.message || e)}</div>`;
function head(title, lede = "", tools = "") {
  return `<button type="button" class="menu-btn" data-act="menu">Menu</button><div class="head"><div><h1>${title}</h1>${lede ? `<p class="lede">${lede}</p>` : ""}</div><div class="tools">${tools}</div></div>`;
}
const sect = (title, body, extra = "") => `<section class="sect"><header><h2>${title}</h2>${extra}</header>${body}</section>`;
const refreshBtn = `<button type="button" data-act="refresh">Làm mới</button>`;
const reviewerName = () => $("#reviewer").value.trim();
function reviewer() {
  const v = reviewerName();
  if (!v) { $("#reviewer").focus(); throw new Error("Nhập tên của bạn ở ô \"Bạn là\" (cuối thanh bên) trước."); }
  return v;
}

// ---------------------------------------------------------------- dữ liệu dùng chung
let overviewCache = null;
async function getOverview(force = false) {
  if (!overviewCache || force) overviewCache = await api.overview();
  return overviewCache;
}
const trialIds = (ov) => ov.trials.map((t) => t.run_id);
function trialSelect(ov, current, { all = true } = {}) {
  return `<label class="field"><span>Trial</span><select data-param="run">${all ? `<option value="">Tất cả</option>` : ""}${
    trialIds(ov).map((id) => `<option value="${esc(id)}"${id === current ? " selected" : ""}>${esc(id)}</option>`).join("")}</select></label>`;
}
const views = {};

// ---------------------------------------------------------------- Tổng quan: bản đồ là trung tâm
views.overview = async (p) => {
  const ov = await getOverview(true);
  if (!ov.trials.length) {
    return head("Tổng quan") + `<div class="note"><b>Chưa có lần chạy nào.</b> Nạp file export ở <a href="#/snapshots">Snapshot</a> rồi chạy lại Tầng 1,
      hoặc chạy với Prometheus ở <a href="#/run">Chạy</a>.</div>`;
  }
  const run = p.run && trialIds(ov).includes(p.run) ? p.run : (ov.trials.find((t) => t.pending_review) || ov.trials[0]).run_id;
  const tr = ov.trials.find((t) => t.run_id === run);
  const [deps, queue] = await Promise.all([api.dependencies({ run_id: run }), api.reviewQueue({ run_id: run })]);
  const map = dependencyMap(deps);
  const counts = tr.dependency_status_counts;
  const legend = STATUS_ORDER.filter((s) => counts[s]).map((s) =>
    `<a class="st ${STROKE[s].cls}" href="#/tier1?run=${encodeURIComponent(run)}&status=${s}">${strokeGlyph(s, 30)}<span><b>${counts[s]}</b> ${STROKE[s].label}</span></a>`).join("");
  const chips = ov.trials.length > 1 ? `<div class="trials" style="margin-bottom:22px">${ov.trials.map((t) => `<a href="#/overview?run=${encodeURIComponent(t.run_id)}" class="${t.run_id === run ? "on" : ""}">
      <span>${esc(t.run_id)}${t.latest_attempt.status === "FAILED" ? ` <span class="fail">lỗi</span>` : ""}${t.pending_review ? ` <span class="c-weak">${t.pending_review} chờ</span>` : ""}</span>${statusBar(t.dependency_status_counts)}</a>`).join("")}</div>` : "";
  const a = tr.latest_attempt;
  const src = a.steps?.scenario_check?.detail?.data_source === "snapshot_file" ? "file export" : "Prometheus";
  const notes = [
    ...ov.interrupted.map((x) => `<div class="note x"><b>${esc(x.attempt_id)} bị ngắt giữa chừng.</b> Tiến trình không còn chạy (dừng ngay hoặc mất điện). Lần chạy này không được tính.</div>`),
    ...(ov.jobs.running || ov.jobs.queued ? [`<div class="note"><b>${ov.jobs.running} job đang chạy, ${ov.jobs.queued} job đang chờ.</b> <a href="#/jobs">Xem job</a></div>`] : []),
  ].join("");
  const todo = queue.slice(0, 7).map((i) => `<a href="#/review?run=${encodeURIComponent(run)}"><span>${i.identity_key ? fromIdentity(i.identity_key) : esc(i.queue_item_id)}</span>
    <span class="why"><span class="urg ${URGENCY[i.urgency]?.[1] || ""}">${URGENCY[i.urgency]?.[0] || ""}</span> ${esc(REASON[i.reason_code] || i.reason_code)}</span></a>`).join("");
  const mapW = Math.max(760, ($("#main")?.clientWidth || 1100) - 70);
  return head("Tổng quan", "", refreshBtn) + notes + chips +
    sect(`Bản đồ phụ thuộc của ${esc(run)}`, map.svg
      ? `<div class="map">${dependencyMap(deps, { width: mapW }).svg}</div><div class="legend">${legend}</div>
         <p class="small dim" style="margin-top:8px">Bấm một đường để xem bằng chứng. Độ dày theo số request; ✓ và ✕ là quyết định của người duyệt.${map.unresolved ? ` ${map.unresolved} cạnh config chưa phân giải được đích không có trên bản đồ.` : ""}</p>`
      : empty("Trial này chưa có cạnh nào."), `<span class="small dim">${map.nodes || 0} service, ${map.links || 0} quan hệ</span>`) +
    `<div class="strip3">
      ${sect("Chờ bạn quyết", queue.length
        ? `<div class="todo">${todo}</div>${queue.length > 7 ? `<p class="small" style="margin-top:8px"><a href="#/review?run=${encodeURIComponent(run)}">Xem cả ${queue.length} việc</a></p>` : ""}`
        : `<p class="dim">Không còn việc nào cho trial này.</p>`, `<span class="small dim">${queue.length}</span>`)}
      ${sect("Lần chạy chính thức", `<dl class="facts small">
        <dt>Attempt</dt><dd class="id">${esc(tr.official_attempt_id || "chưa có")}</dd>
        <dt>Gần nhất</dt><dd>${sq(a.status)} <span class="dim">${esc(when(a.started_at))}</span></dd>
        <dt>Nguồn</dt><dd>${src}</dd><dt>Các bước</dt><dd><span class="steps">${stepsOf(a)}</span></dd>
        ${a.error_message ? `<dt>Lỗi</dt><dd class="c-none">${esc(a.error_message)}</dd>` : ""}</dl>`)}
      ${sect("Toàn hệ thống", `<dl class="facts small">
        <dt>Cảnh báo vận hành</dt><dd><a href="#/alerts">${ov.ops_alerts}</a></dd>
        <dt>Ngoại lệ còn hạn, quá hạn</dt><dd><a href="#/exceptions">${ov.exceptions.ACTIVE || 0}, ${ov.exceptions.EXPIRED || 0}</a></dd>
        <dt>Thay đổi không rõ nguồn</dt><dd><a href="#/changes">${ov.unattributed_changes}</a></dd>
        <dt>Kết nối bị chặn</dt><dd><a href="#/blocked">${ov.blocked_flows}</a></dd></dl>`)}
    </div>`;
};
views.overview.poll = 4000;

// ---------------------------------------------------------------- Cạnh
views.tier1 = async (p) => {
  const ov = await getOverview();
  const deps = await api.dependencies({ run_id: p.run });
  const term = (p.q || "").toLowerCase();
  const rows = deps.filter((d) => (!p.status || d.dependency_status === p.status || d.tier2_status === p.status)
    && (!term || `${d.source_canonical_service} ${d.destination_canonical_service}`.toLowerCase().includes(term)));
  const win = windowDays(deps);
  const counts = {};
  for (const d of deps) counts[d.dependency_status] = (counts[d.dependency_status] || 0) + 1;
  const opts = ["", ...STATUS_ORDER, ...Object.keys(TIER2)].map((s) => `<option value="${s}"${s === (p.status || "") ? " selected" : ""}>${
    s ? (STROKE[s] ? STROKE[s].label : TIER2[s][0]) + (counts[s] ? ` (${counts[s]})` : "") : "Mọi trạng thái"}</option>`).join("");
  const body = rows.map((d) => `<tr class="go-row" data-edge="${d.id}">
    <td>${depEdge(d)}${p.run ? "" : `<div class="small dim">${esc(d.run_id)}</div>`}</td>
    <td>${st(d.dependency_status)}${d.tier2_status ? `<div class="small">${sq(d.tier2_status)}</div>` : ""}${d.decision_action ? `<div class="small">${sq(null, `Đã quyết: ${actionLabel(d.decision_reason_code, d.decision_action)}`)}</div>` : ""}</td>
    <td class="num">${d.score === null || d.score === undefined ? "–" : Number(d.score).toFixed(2)}</td>
    <td class="num">${num(d.count)}</td><td>${daysStrip(d, win)}</td>
    <td class="small">${esc(d.config_finding || "–")}</td><td>${tags(d.flags)}</td></tr>`).join("");
  return head("Cạnh", "", `${trialSelect(ov, p.run)}<label class="field"><span>Trạng thái</span><select data-param="status">${opts}</select></label>
    <label class="field"><span>Tìm service (Enter)</span><input data-param="q" value="${esc(p.q || "")}" placeholder="cartservice"></label>${refreshBtn}`) +
    `<div class="tbl"><table><thead><tr><th>Cạnh</th><th>Kết luận</th><th class="num">Điểm</th><th class="num">Request</th><th>7 ngày</th><th>Config</th><th>Cờ</th></tr></thead>
    <tbody>${body || `<tr><td colspan="7">${empty("Không có cạnh nào khớp bộ lọc.")}</td></tr>`}</tbody></table></div>
    <p class="small dim" style="margin-top:8px">${rows.length} trên ${deps.length} cạnh.</p>`;
};

// ---------------------------------------------------------------- Lưu lượng
views.traffic = async (p) => {
  const ov = await getOverview();
  const run = p.run || trialIds(ov)[0];
  if (!run) return head("Lưu lượng") + empty("Chưa có trial nào.");
  const data = await api.trafficSeries({ run_id: run, include_dropped: p.dropped ? "true" : "" });
  const series = data.series, edges = new Map();
  for (const s of series) {
    const e = edges.get(s.identity_key) || { key: s.identity_key, series: [], count: 0, errors: 0, days: new Set(), port_source: s.port_source, distinct: 0 };
    e.series.push(s); e.count += s.count; e.errors += s.error_count;
    for (const d of Object.keys(s.daily_counts || {})) if (s.daily_counts[d] > 0) e.days.add(d);
    e.distinct = Math.max(e.distinct, s.distinct_days, e.days.size);
    edges.set(s.identity_key, e);
  }
  const list = [...edges.values()].sort((a, b) => b.count - a.count);
  const allDays = [...new Set(series.flatMap((s) => Object.keys(s.daily_counts || {})))].sort();
  const win = allDays.length ? windowDays([{ traffic_days: allDays }]) : null;
  const hist = {};
  for (const e of list) { const k = Math.min(7, e.distinct || 0); hist[k] = (hist[k] || 0) + 1; }
  const proto = {};
  for (const s of series) proto[s.protocol] = (proto[s.protocol] || 0) + 1;
  const unknownPort = series.filter((s) => s.port === null || s.port_source === "unknown").length;
  const sel = p.key ? edges.get(p.key) : null;
  let detail = "";
  if (sel) {
    const sum = {};
    for (const s of sel.series) for (const [d, v] of Object.entries(s.daily_counts || {})) sum[d] = (sum[d] || 0) + v;
    detail = sect(fromIdentity(sel.key), `${dailyBars(win || Object.keys(sum).sort(), sum)}
      <div class="tbl"><table><thead><tr><th>Path</th><th class="num">Request</th><th class="num">Lỗi</th><th>Loại</th><th>Nguồn</th><th>Cờ</th></tr></thead><tbody>
      ${sel.series.map((s) => `<tr><td class="id">${esc(s.path || "(không có path)")}</td><td class="num">${num(s.count)}</td><td class="num">${num(s.error_count)}</td>
        <td class="small">${esc(s.traffic_class || "–")}</td><td class="small">${esc(s.evidence_source || "")}${s.kept_for_trial ? "" : ` <span class="c-weak">bị loại khi tách trial</span>`}</td><td>${tags(s.flags)}</td></tr>`).join("")}
      </tbody></table></div>`, `<a href="#/traffic?run=${encodeURIComponent(run)}">Bỏ chọn</a>`);
  }
  const notes = [];
  if (!series.length) notes.push(`<div class="note w"><b>Attempt này chưa lưu series nào.</b> Lần chạy trước 10/12 chưa ghi bảng <code>traffic_series</code>; chạy lại trial hoặc nạp lại snapshot.</div>`);
  if (series.length && !proto.TCP) notes.push(`<div class="note w"><b>Không có series TCP.</b> Kết nối TCP sống lâu chỉ thấy được qua metric byte, nên cạnh tới Redis hay Postgres sẽ bị coi là chưa quan sát.</div>`);
  return head("Lưu lượng", `Series của <span class="id">${esc(data.attempt_id || "–")}</span>: ${series.length} series, ${list.length} cạnh, ${
    Object.entries(proto).map(([k, v]) => `${v} ${esc(k)}`).join(", ") || "không có"}; ${series.length ? Math.round((100 * unknownPort) / series.length) : 0}% chưa biết port.`,
    `${trialSelect(ov, run, { all: false })}<label class="field"><span>Hiển thị</span><select data-param="dropped"><option value="">Series của trial</option><option value="1"${p.dropped ? " selected" : ""}>Gồm series bị loại</option></select></label>${refreshBtn}`) +
    notes.join("") + detail + `<div class="cols-2">
      ${sect("Số ngày có lưu lượng", daysHistogram(hist), `<span class="small dim">cạnh ≤ 2 ngày dễ bị bỏ sót</span>`)}
      ${sect("15 cạnh nhiều request nhất", logBars(list.slice(0, 15).map((e) => { const [, s, , , d] = e.key.split("|"); return { label: `${s} → ${d}`, value: e.count, color: "var(--act)" }; })), `<span class="small dim">thang log</span>`)}
    </div>
    <div class="tbl"><table><thead><tr><th>Cạnh</th><th class="num">Series</th><th class="num">Request</th><th class="num">Lỗi</th><th>7 ngày</th><th>Nguồn port</th></tr></thead>
      <tbody>${list.map((e) => `<tr class="go-row${p.key === e.key ? " on" : ""}" data-href="#/traffic?run=${encodeURIComponent(run)}&key=${encodeURIComponent(e.key)}">
        <td>${fromIdentity(e.key)}</td><td class="num">${e.series.length}</td><td class="num">${num(e.count)}</td><td class="num">${num(e.errors)}</td>
        <td>${daysStrip({ traffic_days: [...e.days], distinct_days: e.distinct }, win)}</td><td class="small">${esc(e.port_source || "–")}</td></tr>`).join("")
        || `<tr><td colspan="6">${empty("Không có series nào.")}</td></tr>`}</tbody></table></div>`;
};

// ---------------------------------------------------------------- Config Collector
views.config = async (p) => {
  const ov = await getOverview();
  const run = p.run || trialIds(ov)[0];
  if (!run) return head("Config") + empty("Chưa có trial nào.");
  const tr = ov.trials.find((t) => t.run_id === run);
  const attempt = tr?.official_attempt_id || tr?.latest_attempt.attempt_id;
  const [quality, items, extractions, deps] = await Promise.all([
    api.quality({ attempt_id: attempt }), api.configItems({ attempt_id: attempt, funnel_status: p.funnel }),
    api.configExtractions({ attempt_id: attempt }), api.dependencies({ run_id: run })]);
  const q = quality.find((r) => r.module === "config_collector") || {};
  const replayed = tr?.latest_attempt.steps?.config_collector?.detail?.replayed_from_file;
  const funnel = [["Workload đã quét", q.workloads_scanned], ["Item config thu được", q.items_collected], ["Bị ghi đè khi gộp", q.items_overridden],
    ["Bị phễu loại", q.items_dropped_by_funnel ? Object.entries(q.items_dropped_by_funnel).map(([k, v]) => `${v} ${k}`).join(", ") : null],
    ["Đoạn gửi LLM", q.chunks_sent], ["Lời gọi LLM", q.llm_calls], ["Lấy lại từ cache", q.llm_cache_hits], ["Tham chiếu trích ra", q.refs_extracted],
    ["Bị chặn vì không có trong nguồn", q.refs_rejected_ungrounded], ["Bằng chứng giữ cho trial", q.evidence_kept_for_trial]];
  const withConfig = deps.filter((d) => d.config_finding);
  const funnelOpts = ["", ...new Set(items.map((i) => i.funnel_status))];
  return head("Config", `Collector đã thấy gì, giữ và loại gì trong <span class="id">${esc(attempt || "–")}</span>.`, `${trialSelect(ov, run, { all: false })}${refreshBtn}`) +
    (replayed ? `<div class="note"><b>Attempt này nạp từ file export.</b> File chỉ có kết quả cuối của Collector nên không có số từng bước, item và candidate; bằng chứng nguyên văn từng cạnh vẫn có.</div>` : "") +
    `<div class="cols-2">
      ${sect("Phễu", `<dl class="facts">${funnel.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v === null || v === undefined ? `<span class="dim">–</span>` : esc(typeof v === "number" ? num(v) : v)}</dd>`).join("")}</dl>`)}
      ${sect("Cạnh có bằng chứng config", withConfig.length ? `<div class="tbl"><table><tbody>${withConfig.map((d) => `<tr class="go-row" data-edge="${d.id}"><td>${depEdge(d, false)}</td>
        <td class="small">${esc(d.config_finding)}${d.config_match_level ? ` <span class="dim">(${esc(d.config_match_level)})</span>` : ""}</td><td>${st(d.dependency_status)}</td></tr>`).join("")}</tbody></table></div>`
        : empty("Không cạnh nào có bằng chứng config."), `<span class="small dim">${withConfig.length}</span>`)}
    </div>
    ${sect("Candidate và kết quả kiểm tra", `<div class="tbl"><table><thead><tr><th>Item</th><th>Trích dẫn</th><th>Host:port</th><th>Kết quả</th><th>Lý do</th><th>Cờ</th></tr></thead><tbody>
      ${extractions.map((x) => `<tr><td class="id">${esc(x.item_id)}</td><td><div class="quote">${esc(x.quote)}</div></td><td class="id">${esc(x.host || "–")}${x.port ? ":" + esc(x.port) : ""}</td>
        <td class="small">${esc(x.validation_status)}</td><td class="small">${esc(x.unresolved_reason || x.external_kind || "")}</td><td>${tags(x.flags)}</td></tr>`).join("")
        || `<tr><td colspan="6">${empty("Không có candidate nào được lưu cho attempt này.")}</td></tr>`}</tbody></table></div>`)}
    ${sect("Item config", `<div class="tbl"><table><thead><tr><th>Workload, container</th><th>Nguồn</th><th>Khoá</th><th>Giá trị đã che</th><th>Phễu</th></tr></thead><tbody>
      ${items.map((i) => `<tr><td class="id">${esc(i.workload)}<div class="dim">${esc(i.container)} (${esc(i.container_type)})</div></td><td class="small">${esc(i.source_kind)}<div class="dim">${esc(i.source_ref || "")}</div></td>
        <td class="id">${esc(i.item_key)}</td><td><div class="quote">${esc(i.value)}</div></td><td class="small">${esc(i.funnel_status)}</td></tr>`).join("")
        || `<tr><td colspan="5">${empty("Không có item config nào được lưu cho attempt này.")}</td></tr>`}</tbody></table></div>`,
      `<label class="field"><span>Trạng thái phễu</span><select data-param="funnel">${funnelOpts.map((f) => `<option value="${esc(f)}"${f === (p.funnel || "") ? " selected" : ""}>${f || "Tất cả"}</option>`).join("")}</select></label>`)}`;
};

// ---------------------------------------------------------------- Tầng 2 (v2: quét mã + tác nhân + bộ kiểm)
const GROUP = { R: ["Đề xuất cho phép", "c-strong"], Q: ["Cần người xem", "c-weak"], X: ["Đề xuất loại", "c-none"] };
const CONFIG = { B0: "C0 · chỉ Tầng 1", B1: "C1 · máy quét, không LLM", B2: "C2 · LLM một lần gọi", B3: "C3 · tác nhân, tắt E3", B4: "C4 · tác nhân, đủ E1–E4" };
const ORIGIN = { static: "máy quét", agent: "tác nhân", traffic: "lưu lượng", config: "config" };
const SITE = { RESOLVED: ["Máy quét tự phân giải", "c-strong"], UNRESOLVED: ["Thành câu hỏi", "c-weak"], OPAQUE: ["Không phân tích được", "c-none"] };
const grp = (g) => `<span class="sq ${GROUP[g]?.[1] || "c-idle"}"><span><b>${esc(g)}</b> ${esc(GROUP[g]?.[0] || "")}</span></span>`;
const checkMark = (v) => {
  const s = v?.status;
  const [ch, cls] = s === "PASS" ? ["✓", "c-strong"] : s === "FAIL" ? ["✕", "c-none"] : ["?", "c-weak"];
  return `<span class="${cls}" title="${esc(v?.detail || s || "")}">${ch}</span>`;
};
function bestVerification(e) {
  const vs = e.verifications || [];
  return vs.find((v) => ["E1", "E2", "E3", "E4"].every((k) => v[k]?.status === "PASS")) || vs[0] || null;
}
const checks = (v) => (v ? ["E1", "E2", "E3", "E4"].map((k) => `<span class="small dim">${k}</span>${checkMark(v[k])}`).join(" ") : `<span class="dim">–</span>`);
let tier2Cache = null;
async function tier2RunData(key) {
  if (!tier2Cache || tier2Cache.run_key !== key) tier2Cache = await api.tier2Run(key);
  return tier2Cache;
}
function siteLink(file, line) { return `<span class="id">${esc(file)}:${esc(line)}</span>`; }
function chainHtml(ev) {
  const step = (x) => x.config
    ? `<li><span class="small dim">giá trị cấu hình</span> <span class="id">${esc(x.config)}</span> = <span class="id">${esc(x.value_host || "")}</span></li>`
    : `<li>${siteLink(x.file, x.line)}${x.symbol ? ` <span class="small dim">${esc(x.symbol)}</span>` : ""}<div class="quote">${esc(x.quote || "")}</div></li>`;
  return `<div class="small dim" style="margin-top:12px">Chuỗi gọi, từ điểm vào tới lời gọi mạng</div><ol class="small">${(ev.chain || []).map(step).join("")}</ol>
    <div class="small dim">Đường đi của địa chỉ</div><ol class="small">${(ev.address_trace || []).map(step).join("")}</ol>`;
}
function traceHtml(trace) {
  if (!trace?.length) return "";
  return `<details><summary>${trace.length} lời gọi công cụ của tác nhân</summary><ol class="small">${trace.map((t) =>
    `<li><b>${esc(t.name)}</b> <span class="id dim">${esc(JSON.stringify(t.input))}</span>${t.blocked ? ` <span class="c-none">bị chặn</span>` : ""}${t.error ? ` <span class="c-none">lỗi</span>` : ""}<pre class="block">${esc(t.output)}</pre></li>`).join("")}</ol></details>`;
}
views.tier2 = async (p, arg) => {
  if (arg) return sessionView(arg);
  const runs = await api.tier2Runs({});
  if (!runs.length) {
    return head("Tầng 2") + `<div class="note"><b>Chưa nạp lần chạy Tầng 2 nào.</b> Chạy <code>python -m orchestration.cli_tier2_import</code> với thư mục kết quả của <code>tier2_agent.v2.run</code>.</div>
      <p class="small"><a href="#/tier2old">Phiên của Tầng 2 bản cũ</a></p>`;
  }
  const scopes = [...new Map(runs.map((r) => [`${r.dataset}|${r.trial_id || ""}`, r])).values()];
  const scope = p.scope && scopes.some((r) => `${r.dataset}|${r.trial_id || ""}` === p.scope) ? p.scope
    : `${(scopes.find((r) => r.dataset === "D2") || scopes[0]).dataset}|${(scopes.find((r) => r.dataset === "D2") || scopes[0]).trial_id || ""}`;
  const inScope = runs.filter((r) => `${r.dataset}|${r.trial_id || ""}` === scope);
  const cfgs = [...new Set(inScope.map((r) => r.config))].sort();
  const cfg = cfgs.includes(p.cfg) ? p.cfg : (cfgs.includes("B4") ? "B4" : cfgs[cfgs.length - 1]);
  const reps = inScope.filter((r) => r.config === cfg).map((r) => r.rep);
  const rep = reps.includes(Number(p.rep)) ? Number(p.rep) : reps[0];
  const key = inScope.find((r) => r.config === cfg && r.rep === rep).run_key;
  const run = await tier2RunData(key);
  const sel = (name, value, opts) => `<label class="field"><span>${name}</span><select data-param="${name === "Dữ liệu" ? "scope" : name === "Cấu hình" ? "cfg" : name === "Lần chạy" ? "rep" : "grp"}">${opts.map(([v, l]) =>
    `<option value="${esc(v)}"${String(v) === String(value) ? " selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`;
  const tools = sel("Dữ liệu", scope, scopes.map((r) => [`${r.dataset}|${r.trial_id || ""}`, `${r.dataset}${r.trial_id ? " · " + r.trial_id : " · bộ mã khó"}`])) +
    sel("Cấu hình", cfg, cfgs.map((c) => [c, CONFIG[c] || c])) + sel("Lần chạy", rep, reps.map((r) => [r, `lần ${r}`])) +
    sel("Nhóm", p.grp || "", [["", "Mọi nhóm"], ["R", "R"], ["Q", "Q"], ["X", "X"]]) + refreshBtn;
  const ev = run.evidence.filter((e) => !p.grp || e.grp === p.grp);
  const siteCount = {}; for (const c of run.call_sites) siteCount[c.status] = (siteCount[c.status] || 0) + 1;
  const blind = run.coverage.filter((c) => c.blind);
  const cost = run.input_tokens ? (run.input_tokens * 2 + run.output_tokens * 8) / 1e6 : 0;
  const summary = `<div class="strip3">
    ${sect("Kết luận", `<dl class="facts">${["R", "Q", "X"].map((g) => `<dt>${grp(g)}</dt><dd><a href="#" data-grp="${g}">${run.group_counts[g] || 0}</a></dd>`).join("")}</dl>`)}
    ${sect("Điểm gọi mạng trong mã", `<dl class="facts">${Object.keys(SITE).map((k) => `<dt><span class="sq ${SITE[k][1]}"><span>${SITE[k][0]}</span></span></dt><dd>${siteCount[k] || 0}</dd>`).join("")}
      <dt>Câu hỏi còn bỏ ngỏ</dt><dd>${run.open_questions.length}</dd></dl>`)}
    ${sect("Lần chạy", `<dl class="facts small"><dt>Cấu hình</dt><dd>${esc(CONFIG[run.config] || run.config)}</dd>
      <dt>Mô hình</dt><dd>${esc(run.model || "không dùng LLM")}</dd>
      <dt>Token vào, ra</dt><dd>${run.input_tokens ? `${num(run.input_tokens)}, ${num(run.output_tokens)} <span class="dim">(~${cost.toFixed(2)} USD)</span>` : "0"}</dd>
      <dt>Service mù</dt><dd>${blind.length} / ${run.coverage.length}</dd></dl>`)}
  </div>`;
  const rows = ev.map((e) => {
    const v = bestVerification(e);
    return `<tr class="go-row" data-t2edge="${e.id}"><td>${edgeLabel(e.source, e.destination, { proto: e.protocol, port: e.port })}</td>
      <td>${grp(e.grp)}</td><td>${(e.origins || []).map((o) => `<span class="tag">${esc(ORIGIN[o] || o)}</span>`).join(" ")}</td>
      <td class="small">${checks(v)}</td><td>${tags(e.flags)}${e.never_observed ? `<span class="tag">never_observed</span>` : ""}</td></tr>`;
  }).join("");
  const sites = run.call_sites.filter((c) => c.status !== "RESOLVED").map((c) => `<tr class="go-row" data-t2site="${c.id}">
    <td>${siteLink(c.service + "/" + c.file, c.line)}</td><td><span class="sq ${SITE[c.status][1]}"><span>${SITE[c.status][0]}</span></span></td>
    <td class="small">${esc(c.hint || "")}</td><td class="small">${esc(c.stop_reason || "–")}</td><td class="num">${c.tool_calls ?? "–"}</td>
    <td class="num">${c.evidences.length}</td></tr>`).join("");
  return head("Tầng 2", "Khám phá phụ thuộc từ mã nguồn: máy quét tìm lời gọi mạng, tác nhân AI trả lời phần máy quét không tự phân giải được, bộ kiểm E1–E4 và bảng luật quyết định nhóm.", tools) +
    summary +
    sect("Ứng viên", `<div class="tbl"><table><thead><tr><th>Cạnh</th><th>Nhóm</th><th>Tìm thấy bởi</th><th>Bộ kiểm</th><th>Cờ</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="5">${empty("Không có ứng viên nào khớp bộ lọc.")}</td></tr>`}</tbody></table></div>`, `<span class="small dim">${ev.length} trên ${run.evidence.length}</span>`) +
    sect("Điểm gọi máy quét chưa tự phân giải", sites ? `<div class="tbl"><table><thead><tr><th>Vị trí</th><th>Trạng thái</th><th>Máy quét dừng ở</th><th>Tác nhân dừng vì</th><th class="num">Công cụ</th><th class="num">Phát hiện</th></tr></thead><tbody>${sites}</tbody></table></div>`
      : `<p class="dim">Máy quét tự phân giải được mọi điểm gọi; tác nhân không nhận câu hỏi nào.</p>`) +
    (blind.length ? sect("Service mù", `<div class="tbl"><table><thead><tr><th>Service</th><th>Lý do</th><th>Khuyến nghị</th></tr></thead><tbody>${blind.map((c) =>
      `<tr><td class="id">${esc(c.service)}</td><td class="small">${tags(c.reasons)}<div class="dim">${esc((c.details || []).join("; "))}</div></td><td class="small">${esc(c.recommendation)}</td></tr>`).join("")}</tbody></table></div>`) : "") +
    `<p class="small dim" style="margin-top:12px">Nạp từ ${Object.keys(run.source_files).map(esc).join(", ")}. <a href="#/tier2old">Phiên của Tầng 2 bản cũ</a></p>`;
};
views.tier2old = async () => {
  const sessions = await api.sessions({});
  return head("Tầng 2 bản cũ", "Phiên của tác nhân ReAct trước khi thiết kế lại, giữ để tra cứu.", refreshBtn) + `<div class="tbl"><table>
    <thead><tr><th>Cạnh</th><th>Phiên</th><th>Kết quả</th><th class="num">Vòng</th><th class="num">Tool</th><th>Dừng vì</th><th>Bắt đầu</th></tr></thead><tbody>
    ${sessions.map((s) => `<tr class="go-row" data-href="#/tier2/${encodeURIComponent(s.run_id)}"><td>${fromIdentity(s.edge_identity_key)}</td><td class="id small">${esc(s.run_id)}</td>
      <td>${s.phase === "RUNNING" ? sq("RUNNING") : sq(s.tier2_status || s.phase)}${s.manual_abort_flag ? `<div class="small c-weak">đã yêu cầu dừng</div>` : ""}</td>
      <td class="num">${s.rounds}</td><td class="num">${s.tool_calls}${s.tool_errors ? ` <span class="c-none">(${s.tool_errors} lỗi)</span>` : ""}${s.injection_flags ? ` <span class="c-none">${s.injection_flags} cờ injection</span>` : ""}</td>
      <td class="small">${esc(s.stop_reason || s.stopped_by || "–")}</td><td class="small">${esc(when(s.session_started_at))}</td></tr>`).join("")
      || `<tr><td colspan="7">${empty("Chưa có phiên Tầng 2 bản cũ nào.")}</td></tr>`}</tbody></table></div>`;
};
function openTier2Edge(id) {
  const e = tier2Cache?.evidence.find((x) => String(x.id) === String(id));
  if (!e) return;
  const sites = tier2Cache.call_sites;
  const blocks = (e.verifications || []).map((v) => {
    const site = v.question_id ? sites.find((c) => c.question_id === v.question_id) : null;
    const found = site?.evidences.find((x) => x.destination && x.destination.service === e.destination) || null;
    return `<section><h3>Chứng cứ từ ${esc(ORIGIN[v.source] || v.source)}${v.site_ids?.length ? `: ${v.site_ids.map((s) => `<span class="id">${esc(s)}</span>`).join(", ")}` : ""}</h3>
      <dl class="facts small">${["E1", "E2", "E3", "E4"].map((k) => `<dt>${k} ${checkMark(v[k])}</dt><dd>${esc(v[k]?.detail || v[k]?.status || "")}</dd>`).join("")}
      ${v.static_dead ? `<dt>Đồ thị tĩnh</dt><dd class="c-none">khẳng định là code chết</dd>` : ""}</dl>
      ${found ? chainHtml(found) : ""}${site ? traceHtml(site.tool_trace) : ""}</section>`;
  }).join("");
  openDrawer(`<div class="drawer-head"><div><h2 style="font-size:22px;margin-bottom:6px">${edgeLabel(e.source, e.destination, { proto: e.protocol, port: e.port })}</h2>
      <div class="tools">${grp(e.grp)}${e.tier1_status ? st(e.tier1_status) : ""}<span class="small dim">${esc(CONFIG[tier2Cache.config] || "")}, lần ${tier2Cache.rep}</span></div></div>${closeBtn}</div>
    <section><h3>Vì sao xếp nhóm ${esc(e.grp)}</h3><ul class="small">${(e.reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
      <dl class="facts small"><dt>Tìm thấy bởi</dt><dd>${(e.origins || []).map((o) => esc(ORIGIN[o] || o)).join(", ")}</dd>
      <dt>Lưu lượng</dt><dd>${e.traffic_seen === null ? "không có dữ liệu" : e.traffic_seen ? "có" : "chưa từng thấy"}</dd>${tags(e.flags) ? `<dt>Cờ</dt><dd>${tags(e.flags)}</dd>` : ""}</dl></section>
    ${blocks}`);
}
function openTier2Site(id) {
  const c = tier2Cache?.call_sites.find((x) => String(x.id) === String(id));
  if (!c) return;
  openDrawer(`<div class="drawer-head"><div><h2 style="font-size:20px;margin-bottom:6px">${siteLink(c.service + "/" + c.file, c.line)}</h2>
      <div class="tools"><span class="sq ${SITE[c.status][1]}"><span>${SITE[c.status][0]}</span></span></div></div>${closeBtn}</div>
    <section><dl class="facts small"><dt>Máy quét dừng ở</dt><dd>${esc(c.hint || "–")}</dd><dt>Tác nhân dừng vì</dt><dd>${esc(c.stop_reason || "chưa chạy tác nhân")}</dd>
      <dt>Token vào, ra</dt><dd>${c.input_tokens ? `${num(c.input_tokens)}, ${num(c.output_tokens)}` : "–"}</dd></dl></section>
    ${c.evidences.map((x) => `<section><h3>Phát hiện: ${esc(x.verdict)}${x.destination ? ` tới <span class="id">${esc(x.destination.service)}:${esc(x.destination.port)}</span>` : ""}</h3>${x.verdict === "CALLS" ? chainHtml(x) : `<p class="small">${esc(x.note || "")}</p>`}</section>`).join("")
      || `<section><p class="dim">Không có phát hiện nào.</p></section>`}
    <section>${traceHtml(c.tool_trace) || `<p class="dim">Không có lời gọi công cụ.</p>`}</section>`);
}
async function sessionView(id) {
  const s = await api.session(id);
  const byIter = {};
  for (const t of s.trace) (byIter[t.iteration] ||= []).push(t);
  const rounds = s.rounds.map((r) => `<div class="round${r.reasoning_injection_flagged ? " flag" : ""}">
    <h3>Vòng ${r.iteration}${r.action ? `: <span class="id">${esc(typeof r.action === "string" ? r.action : JSON.stringify(r.action))}</span>` : ""}</h3>
    ${r.reasoning ? `<p>${esc(r.reasoning)}</p>` : ""}
    ${(r.system_notices || []).length ? `<div class="note w small">${r.system_notices.map(esc).join("<br>")}</div>` : ""}
    ${r.new_hypotheses ? `<details><summary>Giả thuyết mới</summary><pre class="block">${esc(JSON.stringify(r.new_hypotheses, null, 2))}</pre></details>` : ""}
    ${r.stance_updates ? `<details><summary>Cập nhật lập trường</summary><pre class="block">${esc(JSON.stringify(r.stance_updates, null, 2))}</pre></details>` : ""}
    ${(byIter[r.iteration] || []).map((t) => `<div class="call"><span class="id">${esc(t.tool_name)}</span> ${sq(t.status)} <span class="small dim">giả thuyết ${esc(t.hypothesis_id)}${t.stance ? `, ${esc(t.stance)}` : ""}</span>
      ${t.injection_flagged ? ` <span class="small c-none">cờ injection</span>` : ""}${t.sanitized_flagged ? ` <span class="small c-weak">đã làm sạch</span>` : ""}${t.truncated ? ` <span class="small dim">bị cắt</span>` : ""}
      ${t.error_message ? `<div class="small c-none">${esc(t.error_message)}</div>` : ""}
      <details><summary>Đầu vào và kết quả</summary><pre class="block">${esc(JSON.stringify(t.tool_input, null, 2))}</pre><pre class="block">${esc(t.tool_output || "")}</pre></details></div>`).join("")}
    ${r.stopped_by ? `<p class="small"><b>Dừng:</b> ${esc(r.stopped_by)} ${esc(r.stop_reason || "")}</p>` : ""}</div>`).join("");
  const canAbort = s.phase === "RUNNING" && !s.manual_abort_flag;
  return head("Phiên Tầng 2", `${fromIdentity(s.edge_identity_key)} <span class="id dim">${esc(s.run_id)}</span>`,
    `<a class="btn" href="#/tier2">Danh sách phiên</a>${canAbort ? `<button type="button" class="warn-btn" data-act="abort" data-id="${esc(s.run_id)}">Dừng phiên này</button>` : ""}${refreshBtn}`) +
    (s.manual_abort_flag ? `<div class="note w"><b>Đã yêu cầu dừng.</b> Tầng 2 dừng ở cuối vòng đang chạy; các cạnh khác vẫn chạy tiếp.</div>` : "") +
    (rounds || empty("Phiên chưa có vòng nào."));
}

// ---------------------------------------------------------------- quyết định
function fieldsFor(reason, action) {
  const f = [];
  if (action === "SUBMIT_SELECTOR") {
    f.push({ name: "pod_selector", label: "Nhãn pod đích, mỗi dòng key=value", type: "textarea", placeholder: "app=cartservice" });
    f.push({ name: "ip_block", label: "Hoặc dải IP (CIDR)", placeholder: "10.0.0.0/24" });
  }
  if (action === "EXTEND_EXCEPTION") {
    f.push({ name: "new_expires_at", label: "Hạn mới", type: "datetime-local", required: true, hint: "Tối đa 7 ngày kể từ bây giờ." });
    f.push({ name: "reason", label: "Lý do gia hạn", required: true });
  }
  if (action === "MAKE_PERMANENT") f.push({ name: "gitops_ref", label: "PR hoặc commit hợp thức hoá", required: true, placeholder: "https://github.com/…/pull/42" });
  if (action === "OVERRIDE_WITH_JUSTIFICATION") f.push({ name: "justification", label: "Lý do ghi đè, ít nhất 10 ký tự", type: "textarea", required: true });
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
    ? `<label class="check" style="margin-top:10px"><input type="checkbox" name="__all_trials"> Áp dụng cho cạnh này ở mọi trial, không chỉ ${esc(item.target_ref.run_id)}</label>` : "";
  return `<form class="decision" data-item='${esc(JSON.stringify({ reason_code: item.reason_code, target_ref: item.target_ref }))}' data-action="${action}">
    <div class="form-grid">${fields}</div>${allTrials}
    <div class="tools" style="margin-top:12px"><button class="go" type="submit">${esc(actionLabel(item.reason_code, action))}</button><button type="button" data-act="cancel-form">Huỷ</button></div></form>`;
}
function payloadFrom(form) {
  const out = {};
  for (const [k, v] of new FormData(form).entries()) {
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
function itemTarget(i) {
  if (i.identity_key) return `${fromIdentity(i.identity_key)}${i.run_id ? ` <span class="small dim">${esc(i.run_id)}</span>` : ""}`;
  if (i.exception) { const e = i.exception; return `${edgeLabel(e.source_service, e.destination_service, { srcNs: e.source_namespace, dstNs: e.destination_namespace, proto: e.protocol, port: e.port })} <span class="id dim">${esc(i.target_ref.exception_id)}</span>`; }
  if (i.blocked) { const b = i.blocked; return edgeLabel(b.source_workload, b.destination_workload, { srcNs: b.source_namespace, dstNs: b.destination_namespace, proto: b.protocol, port: b.port }); }
  if (i.change || i.policy_report) return `<span class="id">${esc(i.target_ref.resource_kind)}/${esc(i.target_ref.namespace)}/${esc(i.target_ref.name)}</span>`;
  if (i.tier2_session_id) return `<span class="id">${esc(i.tier2_session_id)}</span>`;
  return `<span class="id">${esc(JSON.stringify(i.target_ref))}</span>`;
}
function itemContext(i) {
  const bits = [];
  if (i.dependency_status) bits.push(st(i.dependency_status));
  if (i.tier2_status) bits.push(sq(i.tier2_status));
  if (i.manual_selector_reason) bits.push(`<span class="small dim">${esc(i.manual_selector_reason)}</span>`);
  if (i.exception) bits.push(`<span class="small dim">Người mở ${esc(i.exception.requested_by)}, phiếu ${esc(i.exception.ticket)}, hết hạn ${esc(when(i.exception.effective_expires_at))}. ${i.traffic_support ? "Vẫn còn lưu lượng thật." : "Không còn lưu lượng thật."}</span>`);
  if (i.change) bits.push(`<span class="small dim">${esc(i.change.change_type)} bởi <span class="id">${esc(i.change.actor)}</span> lúc ${esc(when(i.change.changed_at))}, nguồn ${esc(i.change.source)}</span>`);
  if (i.blocked) bits.push(`<span class="small dim">Bị chặn ${num(i.blocked.block_count)} lần, gần nhất ${esc(when(i.blocked.last_seen))}, báo bởi ${esc(i.blocked.reporters)}</span>`);
  if (i.policy_report) {
    const r = i.policy_report;
    bits.push(`<span class="small dim">${i.reason_code === "POLICY_WOULD_BREAK" ? `Chặn ${num(i.detail_count)} quan hệ thật` : `Mở ${num(i.detail_count)} luật không có bằng chứng`}, theo lần kiểm <a href="#/policy/${encodeURIComponent(r.report_id)}">${esc(r.report_id)}</a> lúc ${esc(when(r.created_at))}</span>`);
  }
  if (i.consecutive_errors) bits.push(`<span class="small dim">Tool <span class="id">${esc(i.tool_name)}</span> lỗi ${i.consecutive_errors} lần liên tiếp: ${esc(i.last_error || "")}</span>`);
  const quotes = (i.config_evidence || []).flatMap((c) => (c.evidence_refs || []).map((r) =>
    `<div class="small dim" style="margin-top:6px">${esc(r.source_kind)} <span class="id">${esc(r.key)}</span> trong ${esc(r.container)}</div><div class="quote">${esc(r.quote)}</div>`)).join("");
  return `<div class="tools" style="margin-top:4px">${bits.join("")}</div>${quotes}`;
}
function queueRow(i) {
  const [ul, uc] = URGENCY[i.urgency] || [i.urgency, ""];
  const r = i.resolved_by;
  return `<div class="item" data-qid="${esc(i.queue_item_id)}"><div class="item-top"><div>
      <h3><span class="urg ${uc}">${esc(ul)}</span>${esc(REASON[i.reason_code] || i.reason_code)}</h3><div>${itemTarget(i)}</div></div>
      <div class="tools">${r ? sq(null, `Đã quyết: ${actionLabel(i.reason_code, r.action)}, ${r.decided_by}`)
        : i.allowed_actions.map((a) => `<button type="button" data-act="open-form" data-action="${a}">${esc(actionLabel(i.reason_code, a))}</button>`).join("")}
        ${i.evidence_id ? `<button type="button" data-edge="${i.evidence_id}">Bằng chứng</button>` : ""}
        ${i.tier2_session_id ? `<a class="btn" href="#/tier2/${encodeURIComponent(i.tier2_session_id)}">Phiên Tầng 2</a>` : ""}</div></div>
    ${itemContext(i)}<div class="form-slot"></div></div>`;
}
let queueCache = [];
views.review = async (p) => {
  const ov = await getOverview();
  const items = await api.reviewQueue({ run_id: p.run, reason_code: p.reason, include_resolved: p.resolved ? "true" : "" });
  queueCache = items;
  const by = ov.review.by_reason;
  const reasonOpts = ["", ...Object.keys(REASON)].map((r) => `<option value="${r}"${r === (p.reason || "") ? " selected" : ""}>${r ? `${REASON[r]}${by[r] ? ` (${by[r]})` : ""}` : "Mọi loại việc"}</option>`).join("");
  return head("Hàng đợi duyệt", "Quyết định được ghi thêm, không sửa hay xoá quyết định cũ.",
    `${trialSelect(ov, p.run)}<label class="field"><span>Loại việc</span><select data-param="reason">${reasonOpts}</select></label>
     <label class="field"><span>Hiển thị</span><select data-param="resolved"><option value="">Chưa xử lý</option><option value="1"${p.resolved ? " selected" : ""}>Gồm đã xử lý</option></select></label>${refreshBtn}`) +
    (items.length ? `<div style="border-top:1px solid var(--hair-2)">${items.map(queueRow).join("")}</div>` : empty("Không còn việc nào chờ duyệt.", "<p>Việc mới xuất hiện khi có lần chạy mới hoặc Continuity Monitor phát hiện thay đổi.</p>"));
};
views.alerts = async (p) => {
  const items = await api.opsAlerts({ include_resolved: p.resolved ? "true" : "" });
  queueCache = items.map((a) => ({ ...a, queue_item_id: `alert:${a.tier2_session_id}:${a.tool_name}`, urgency: "high" }));
  return head("Cảnh báo vận hành", "Lỗi hạ tầng của Tầng 2 như tool hỏng hay token hết hạn, tách khỏi quyết định về phụ thuộc.",
    `<label class="field"><span>Hiển thị</span><select data-param="resolved"><option value="">Chưa xử lý</option><option value="1"${p.resolved ? " selected" : ""}>Gồm đã xử lý</option></select></label>${refreshBtn}`) +
    (queueCache.length ? `<div style="border-top:1px solid var(--hair-2)">${queueCache.map(queueRow).join("")}</div>` : empty("Không có cảnh báo vận hành."));
};

// ---------------------------------------------------------------- Continuity
views.exceptions = async (p, arg) => {
  if (arg === "new") return exceptionForm(p);
  const list = await api.exceptions({ status: p.status });
  const opts = ["", "ACTIVE", "EXPIRED", "REVOKED", "MADE_PERMANENT"].map((s) => `<option value="${s}"${s === (p.status || "") ? " selected" : ""}>${s ? STATE[s][0] : "Mọi trạng thái"}</option>`).join("");
  return head("Ngoại lệ khẩn cấp", "Mở tạm đúng 1 cổng khi có sự cố, có người chịu trách nhiệm và hạn tối đa 7 ngày. Quá hạn thì vào hàng đợi duyệt, không tự gỡ.",
    `<label class="field"><span>Trạng thái</span><select data-param="status">${opts}</select></label><a class="btn go" href="#/exceptions/new">Khai báo ngoại lệ</a>${refreshBtn}`) +
    `<div class="tbl"><table><thead><tr><th>Ngoại lệ</th><th>Kết nối được mở</th><th>Người mở, phiếu</th><th>Lý do</th><th>Trạng thái</th><th>Hạn</th></tr></thead><tbody>
    ${list.map((e) => `<tr class="go-row" data-exc="${esc(e.exception_id)}"><td class="id">${esc(e.exception_id)}<div class="dim">${esc(e.resource_name)}</div></td>
      <td>${edgeLabel(e.source_service, e.destination_service, { srcNs: e.source_namespace, dstNs: e.destination_namespace, proto: e.protocol, port: e.port })}</td>
      <td>${esc(e.requested_by)}<div class="small dim">${esc(e.ticket)}</div></td><td class="small">${esc(e.reason)}</td><td>${sq(e.status)}</td>
      <td class="small">${esc(when(e.effective_expires_at))}<div class="${e.status === "EXPIRED" ? "c-none" : "dim"}">${["ACTIVE", "EXPIRED"].includes(e.status) ? esc(ago(e.effective_expires_at)) : ""}</div></td></tr>`).join("")
      || `<tr><td colspan="6">${empty("Chưa có ngoại lệ nào.")}</td></tr>`}</tbody></table></div>`;
};
function exceptionForm(p) {
  const max = new Date(Date.now() + 7 * 86400000), def = new Date(Date.now() + 86400000);
  const local = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const f = (name, label, o = {}) => `<label class="field${o.wide ? " wide" : ""}"><span>${esc(label)}${o.required !== false ? " <b>*</b>" : ""}</span>
    ${o.type === "select" ? `<select name="${name}">${o.options.map((x) => `<option>${x}</option>`).join("")}</select>`
      : o.type === "textarea" ? `<textarea name="${name}" ${o.required !== false ? "required" : ""} placeholder="${esc(o.placeholder || "")}"></textarea>`
      : `<input name="${name}" type="${o.type || "text"}" ${o.required !== false ? "required" : ""} value="${esc(o.value || "")}" placeholder="${esc(o.placeholder || "")}" ${o.attrs || ""}>`}
    ${o.hint ? `<span class="hint">${esc(o.hint)}</span>` : ""}</label>`;
  return head("Khai báo ngoại lệ", "Hệ thống sinh 2 NetworkPolicy (ingress ở namespace đích, egress ở namespace nguồn) để bạn tự áp dụng. Công cụ không ghi vào cụm.",
    `<a class="btn" href="#/exceptions">Danh sách ngoại lệ</a>`) + `<form id="exc-form">
    ${sect("Ai mở và vì sao", `<div class="form-grid">${f("requested_by", "Người mở", { value: reviewerName() })}${f("ticket", "Mã phiếu sự cố", { placeholder: "INC-1024" })}
      ${f("reason", "Lý do cụ thể", { type: "textarea", wide: true, placeholder: "Thanh toán lỗi sau khi áp chính sách, cần mở checkout tới payment trong lúc sửa" })}</div>`)}
    ${sect("Kết nối được mở", `<div class="form-grid">
      ${f("source_namespace", "Namespace nguồn", { value: p.src_ns || "shared-eval" })}${f("source_service", "Service nguồn", { value: p.src || "" })}
      ${f("source_service_account", "ServiceAccount nguồn", { required: false, hint: "Điền thì ingress chỉ nhận đúng danh tính này." })}
      ${f("destination_namespace", "Namespace đích", { value: p.dst_ns || "shared-eval" })}${f("destination_service", "Service đích", { value: p.dst || "" })}
      ${f("protocol", "Giao thức", { type: "select", options: ["TCP", "UDP", "SCTP", "HTTP", "HTTPS", "GRPC"] })}
      ${f("port", "Cổng", { type: "number", attrs: 'min="1" max="65535"', value: p.port || "" })}
      ${f("expires_at", "Hết hạn lúc", { type: "datetime-local", value: local(def), attrs: `max="${local(max)}"`, hint: "Không có ngoại lệ vô thời hạn." })}
      ${f("blocked_flow_key", "Kết nối bị chặn liên quan", { required: false, value: p.flow || "", placeholder: "ns|workload|ns|workload|proto|port" })}</div>`)}
    <div class="tools"><button class="go" type="submit">Mở ngoại lệ</button><a class="btn" href="#/exceptions">Huỷ</a></div></form>`;
}
views.changes = async (p) => {
  const list = await api.configChanges({ unattributed_only: p.all ? "" : "true" });
  return head("Thay đổi chính sách", "Đọc từ Kubernetes Audit Log. Thay đổi không đến từ GitOps và không nằm trong ngoại lệ còn hạn cần người xác nhận.",
    `<label class="field"><span>Hiển thị</span><select data-param="all"><option value="">Không rõ nguồn</option><option value="1"${p.all ? " selected" : ""}>Mọi thay đổi</option></select></label>${refreshBtn}`) +
    `<div class="tbl"><table><thead><tr><th>Tài nguyên</th><th>Thay đổi</th><th>Bởi</th><th>Nguồn</th><th>Quy về</th><th>Lúc</th></tr></thead><tbody>
    ${list.map((c) => `<tr><td class="id">${esc(c.resource_kind)}/${esc(c.resource_namespace)}/${esc(c.resource_name)}</td><td>${esc(c.change_type)}</td><td class="id">${esc(c.actor)}</td>
      <td class="small">${esc(c.source)}${c.git_commit_sha ? `<div class="id dim">${esc(c.git_commit_sha.slice(0, 10))}</div>` : ""}</td>
      <td>${c.attributed_to ? sq("ACTIVE", c.attributed_to === "gitops" ? "GitOps" : c.attributed_to.replace("exception:", "ngoại lệ ")) : sq("EXPIRED", "không rõ nguồn")}</td>
      <td class="small">${esc(when(c.changed_at))}</td></tr>`).join("")
      || `<tr><td colspan="6">${empty(p.all ? "Chưa ghi nhận thay đổi nào." : "Mọi thay đổi đều đã quy được nguồn.")}</td></tr>`}</tbody></table></div>`;
};
views.blocked = async (p) => {
  const flows = await api.blocked({});
  let events = "";
  if (p.flow) {
    const ev = await api.blocked({ flow_key: p.flow });
    events = sect("Các lần chặn của kết nối đã chọn", `<div class="tbl"><table><thead><tr><th>Lúc</th><th>IP nguồn → đích</th><th>Báo bởi</th><th>Chi tiết</th></tr></thead><tbody>
      ${ev.map((e) => `<tr><td class="small">${esc(when(e.observed_at))}</td><td class="id">${esc(e.source_ip || "?")} → ${esc(e.destination_ip || "?")}</td><td>${esc(e.reporter)}</td><td><pre class="block" style="margin:0">${esc(JSON.stringify(e.detail || {}, null, 1))}</pre></td></tr>`).join("")}
      </tbody></table></div>`, `<a href="#/blocked">Bỏ chọn</a>`);
  }
  return head("Kết nối bị chặn", "Bị NetworkPolicy chặn sau khi áp dụng, đọc từ log của CNI hoặc ztunnel. Hợp lệ thì mở ngoại lệ, không hợp lệ thì ghi sự cố.", refreshBtn) + events +
    `<div class="tbl"><table><thead><tr><th>Kết nối</th><th class="num">Số lần</th><th>Lần đầu, gần nhất</th><th>Báo bởi</th><th></th></tr></thead><tbody>
    ${flows.map((f) => `<tr class="go-row${p.flow === f.flow_key ? " on" : ""}" data-href="#/blocked?flow=${encodeURIComponent(f.flow_key)}">
      <td>${edgeLabel(f.source_workload, f.destination_workload, { srcNs: f.source_namespace, dstNs: f.destination_namespace, proto: f.protocol, port: f.port })}</td>
      <td class="num">${num(f.block_count)}</td><td class="small">${esc(when(f.first_seen))}<div class="dim">${esc(when(f.last_seen))}</div></td><td class="small">${esc(f.reporters)}</td>
      <td><a class="btn" href="#/exceptions/new?src_ns=${encodeURIComponent(f.source_namespace || "")}&src=${encodeURIComponent(f.source_workload || "")}&dst_ns=${encodeURIComponent(f.destination_namespace || "")}&dst=${encodeURIComponent(f.destination_workload || "")}&port=${encodeURIComponent(f.port || "")}&flow=${encodeURIComponent(f.flow_key)}">Mở ngoại lệ</a></td></tr>`).join("")
      || `<tr><td colspan="5">${empty("Chưa ghi nhận kết nối bị chặn nào.")}</td></tr>`}</tbody></table></div>`;
};

// ---------------------------------------------------------------- Trước khi áp dụng: sinh và kiểm NetworkPolicy
const VERDICT = { PASSED: ["c-strong", "Đạt"], PASSED_WITH_WARNINGS: ["c-weak", "Đạt, có cảnh báo"], BLOCKED: ["c-none", "Chặn, không được áp"] };
const verdictTag = (v) => `<span class="sq ${VERDICT[v]?.[0] || "c-idle"}"><span>${esc(VERDICT[v]?.[1] || v)}</span></span>`;
const BASIS = { OBSERVED_STRONG: "Tầng 1 kết luận", VERIFIED_MONITORING: "giám sát đã xác minh", ADMIN_APPROVE: "admin duyệt",
  ADMIN_SUBMIT_PORT: "admin nhập port", ADMIN_OVERRIDE_WITH_JUSTIFICATION: "admin ghi đè" };
const fromKey = (k) => { const p = (k || "").split("|"); return edgeLabel(p[1], p[4], { srcNs: p[0], dstNs: p[3], proto: p[5], port: p[6] }); };
let policyDraft = null;      // kết quả gần nhất trong phiên (YAML + report), không lưu trình duyệt

views.policy = async (p, arg) => {
  const [ov, reports] = await Promise.all([getOverview(), api.policyReports()]);
  let shown = policyDraft;
  if (arg) {
    const r = await api.policyReport(arg);
    shown = { report_id: r.report_id, verdict: r.verdict, report: JSON.parse(r.report), policy_yaml: r.policy_yaml, meta: r };
  }
  const trialOpts = [`<option value="">Mọi trial (cả namespace)</option>`, ...trialIds(ov).map((t) => `<option value="${esc(t)}">${esc(t)}</option>`)].join("");
  return head("Sinh và kiểm NetworkPolicy",
    "Sinh chính sách cho các quan hệ đã được phép, rồi kiểm lại bằng chính dữ liệu quan hệ trước khi người quản trị áp. Có thể dán một chính sách viết tay để kiểm. Công cụ không ghi vào cụm.", refreshBtn) +
    `<div class="cols-2">${sect("Sinh từ quan hệ đã được phép", `<form id="policy-gen" class="form-grid">
        <label class="field"><span>Phạm vi</span><select name="run_id">${trialOpts}</select></label>
        <label class="field"><span>Cụm chạy Istio ambient</span><select name="ambient"><option value="1">Có, mở thêm cổng 15008</option><option value="">Không</option></select></label>
        <label class="field wide"><span>Danh sách pod (không bắt buộc)</span><textarea name="inventory" placeholder="Dán kết quả kubectl get pods -A -o json. Để trống thì dùng file cấu hình lúc khởi động API."></textarea></label>
        <div class="tools wide"><button class="go" type="submit">Sinh và kiểm</button></div></form>`)}
      ${sect("Kiểm một chính sách có sẵn", `<form id="policy-check" class="form-grid">
        <label class="field wide"><span>NetworkPolicy YAML <b>*</b></span><textarea name="policy_yaml" required style="min-height:150px" placeholder="apiVersion: networking.k8s.io/v1&#10;kind: NetworkPolicy&#10;…"></textarea></label>
        <label class="field"><span>Cụm chạy Istio ambient</span><select name="ambient"><option value="1">Có</option><option value="">Không</option></select></label>
        <div class="tools wide"><button class="go" type="submit">Kiểm</button></div></form>`)}</div>` +
    (shown ? policyResult(shown) : "") +
    sect("Các lần kiểm", `<div class="tbl"><table><thead><tr><th>Lần kiểm</th><th>Nguồn</th><th>Phạm vi</th><th>Kết luận</th><th class="num">Chặn</th><th class="num">Thiếu bằng chứng</th><th class="num">Vẫn đi được</th><th>Lúc</th></tr></thead><tbody>
      ${reports.map((r) => { const c = JSON.parse(r.counts); return `<tr class="go-row${arg === r.report_id ? " on" : ""}" data-href="#/policy/${encodeURIComponent(r.report_id)}"><td class="id">${esc(r.report_id)}</td>
        <td>${r.origin === "GENERATED" ? "Tự sinh" : "Gửi kiểm"}</td><td class="small">${esc(r.run_id || "mọi trial")}${r.ambient ? `<div class="dim">ambient</div>` : ""}</td><td>${verdictTag(r.verdict)}</td>
        <td class="num">${num(c.would_break)}</td><td class="num">${num(c.unsupported_by_evidence)}</td><td class="num">${num(c.covered)}</td><td class="small">${esc(when(r.created_at))}<div class="dim">${esc(r.requested_by)}</div></td></tr>`; }).join("")
        || `<tr><td colspan="8">${empty("Chưa kiểm lần nào.", "Bấm Sinh và kiểm để có bộ chính sách đầu tiên.")}</td></tr>`}</tbody></table></div>`);
};

function policyResult(d) {
  const r = d.report, g = r.generation, c = r.counts;
  const row = (cells) => `<tr>${cells.map((x) => `<td>${x}</td>`).join("")}</tr>`;
  const table = (heads, rows, none) => `<div class="tbl"><table><thead><tr>${heads.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("") || `<tr><td colspan="${heads.length}">${empty(none)}</td></tr>`}</tbody></table></div>`;
  const parts = [];
  parts.push(`<dl class="facts"><dt>Kết luận</dt><dd>${verdictTag(r.verdict)} <span class="id dim">${esc(d.report_id)}</span></dd>
    <dt>Quan hệ thật bị chặn</dt><dd>${num(c.would_break)}</dd>
    <dt>Luật không có bằng chứng</dt><dd>${num(c.unsupported_by_evidence)}</dd>
    <dt>Quan hệ thật vẫn đi được</dt><dd>${num(c.covered)}</dd>
    <dt>Quan hệ không bị chạm tới</dt><dd>${num(c.unaffected_real_edges)}</dd></dl>`);
  if (g) parts.push(`<p class="small">Đã sinh ${num(g.policies)} NetworkPolicy cho ${num(g.edges_in_yaml)} quan hệ (${Object.entries(g.basis).map(([k, v]) => `${num(v)} ${esc(BASIS[k] || k)}`).join(", ")}).
    ${num(g.pending_review)} quan hệ còn chờ duyệt và ${num(g.rejected)} quan hệ admin đã loại không được đưa vào. ${g.skipped.length ? `${num(g.skipped.length)} quan hệ được phép nhưng chưa sinh được luật, xem bên dưới.` : ""}</p>`);
  if (r.would_break.length) parts.push(sect("Quan hệ thật sẽ bị chặn", table(["Quan hệ", "Căn cứ", "Lưu lượng", "Bị chặn ở", "Chính sách liên quan"],
    r.would_break.map((w) => row([fromKey(w.identity_key) + (w.run_id ? ` <span class="small dim">${esc(w.run_id)}</span>` : ""), esc(BASIS[w.basis] || w.basis),
      `<span class="num">${num(w.count)}</span> <span class="small dim">${num(w.distinct_days)} ngày</span>`, `${esc(w.blocked_by.side)}<div class="id dim">${esc(w.blocked_by.pod)}</div>`,
      `<span class="id">${w.blocked_by.policies.map(esc).join("<br>")}</span>`])), "")));
  if (r.unsupported_by_evidence.length) parts.push(sect("Luật mở cho cặp không có bằng chứng", table(["Chính sách", "Chiều", "Cặp được mở", "Cổng", "Ghi chú"],
    r.unsupported_by_evidence.map((u) => row([`<span class="id">${esc(u.policy)}</span>`, u.direction === "ingress" ? "vào" : "ra", esc(u.proposed_edge), esc((u.ports || []).join(", ")), `<span class="small">${esc(u.note)}</span>`])), "")));
  const manual = [...(r.needs_manual_selector || []).map((m) => row([`<span class="id">${esc(m.policy)}</span>`, esc(m.reason)])),
    ...((g && g.needs_manual_selector) || []).map((m) => row([`${esc(m.side)} <span class="id">${esc(m.namespace)}/${esc(m.service)}</span>`, esc(m.reason)])),
    ...((g && g.skipped) || []).map((m) => row([fromKey(m.identity_key), `${esc(m.reason)}: ${esc(m.note)}`])),
    ...(r.unverifiable || []).map((m) => row([fromKey(m.identity_key), esc(m.reason)]))];
  if (manual.length) parts.push(sect("Cần người xem", table(["Đối tượng", "Lý do"], manual, "")));
  if (r.covered.length) parts.push(sect("Quan hệ thật vẫn đi được", `<details><summary>${num(r.covered.length)} quan hệ</summary>${table(["Quan hệ", "Căn cứ", "Lưu lượng"],
    r.covered.map((w) => row([fromKey(w.identity_key), esc(BASIS[w.basis] || w.basis), `<span class="num">${num(w.count)}</span>`])), "")}</details>`));
  if ((r.notes || []).length) parts.push(`<div class="note">${r.notes.map(esc).join("<br>")}</div>`);
  parts.push(sect("YAML", `<pre class="block" style="max-height:420px;overflow:auto">${esc(d.policy_yaml || "")}</pre>`,
    `<a class="btn" href="${api.policyYamlUrl(d.report_id)}" download>Tải YAML</a>`));
  return sect(`Kết quả ${d.report.generation ? "sinh và kiểm" : "kiểm"}`, parts.join(""));
}

// ---------------------------------------------------------------- Vận hành: chạy, job, snapshot, cấu hình
views.run = async () => {
  const [ov, cfg, snaps] = await Promise.all([getOverview(), api.settings(), api.snapshots()]);
  const cur = cfg.current;
  const known = [...new Set([...trialIds(ov), ...snaps.map((s) => s.trial_id)])].sort();
  const summary = cur ? `<dl class="facts small"><dt>Phiên bản</dt><dd>${cur.version}, lưu bởi ${esc(cur.saved_by)} lúc ${esc(when(cur.saved_at))}</dd>
      <dt>Prometheus</dt><dd class="id">${esc(cur.settings.prometheus_url)}</dd><dt>Namespace</dt><dd class="id">${esc(cur.settings.namespace)}</dd>
      <dt>Cửa sổ</dt><dd>${cur.settings.window_days} ngày${cur.settings.end_time ? `, kết thúc ${esc(cur.settings.end_time)}` : ", tính tới lúc chạy"}</dd>
      <dt>Tầng 2</dt><dd>${cur.settings.skip_tier2 ? "bỏ qua" : "chạy"}</dd></dl>`
    : `<div class="note w"><b>Chưa có cấu hình.</b> Lưu cấu hình ở <a href="#/settings">Cấu hình</a> trước khi chạy với Prometheus.</div>`;
  return head("Chạy", "Mỗi lần chạy là 1 job, các job chạy lần lượt. Theo dõi, dừng và xem log ở trang Job.") + `<div class="cols-2">
    <div>${sect("Chạy với Prometheus", `${summary}
      <form id="run-batch" style="margin-top:14px"><div class="field"><span>Trial</span>
        <div style="display:flex;flex-wrap:wrap;gap:6px 16px;margin:4px 0 8px">${known.map((t) => `<label class="check"><input type="checkbox" name="trial" value="${esc(t)}">${esc(t)}</label>`).join("") || `<span class="dim">Chưa biết trial nào</span>`}</div>
        <input name="extra" placeholder="hoặc gõ: trial-01, trial-02"></div>
        <div class="tools" style="margin-top:12px"><button class="go" type="submit" ${cur ? "" : "disabled"}>Xếp hàng</button></div></form>`)}</div>
    <div>${sect("Chụp snapshot từ Prometheus", `<p>Chạy <span class="id">08_export_trial_data.py</span> với cấu hình hiện hành. Mỗi file trial xuất ra thành 1 snapshot, dùng lại được khi cụm đã xoá.</p>
      <button type="button" class="go" data-act="export" ${cur ? "" : "disabled"}>Chụp snapshot</button>`)}
      ${sect("Chạy lại Tầng 1 từ snapshot", `<p>Không cần cụm. Kết quả ghi như 1 lần chạy thường, kèm nguồn là file và hash của file.</p><a class="btn" href="#/snapshots">Chọn snapshot</a>`)}</div></div>
    ${sect("Chạy Tầng 2 trên mã nguồn", `<p>Không cần cụm: quét mã nguồn và manifest, tác nhân trả lời phần máy quét chưa tự phân giải, rồi nạp kết quả vào trang <a href="#/tier2">Tầng 2</a>.
      Chế độ chỉ quét không gọi LLM. Chạy tác nhân dùng khoá API đặt trong biến môi trường lúc khởi động API Server.</p>
      <form id="run-tier2" class="form-grid" style="margin-top:10px">
        <label class="field"><span>Tên bộ dữ liệu</span><input name="dataset" value="D2"></label>
        <label class="field"><span>Namespace</span><input name="namespace" value="d2"></label>
        <label class="field wide"><span>Thư mục mã nguồn (tính từ gốc repo)</span><input name="src" value="infra/d2/build/d2/src"></label>
        <label class="field wide"><span>Manifest, cách nhau bởi dấu cách</span><input name="manifests" value="infra/d2/build/d2/manifests.yaml"></label>
        <label class="field"><span>Bố cục mã nguồn</span><select name="layout"><option value="flat">Một thư mục service</option><option value="trial">Mỗi trial một thư mục</option></select></label>
        <label class="field"><span>Thư mục file trial (nếu có)</span><input name="trial_dir" placeholder="infra/trial_data_dot2"></label>
        <label class="field"><span>Chế độ</span><select name="mode"><option value="scan">Chỉ quét, không gọi LLM</option><option value="agent">Quét và chạy tác nhân</option></select></label>
        <label class="field"><span>Trần tổng token đầu vào</span><input name="max_total_input_tokens" inputmode="numeric" placeholder="ví dụ 700000"></label>
        <div class="tools wide"><button class="go" type="submit">Xếp hàng</button></div>
      </form>`)}`;
};

views.jobs = async (p) => {
  const jobs = await api.jobs();
  const sel = p.job ? jobs.find((j) => j.job_id === p.job) : null;
  let log = "";
  if (sel) {
    const text = await api.jobLog(sel.job_id);
    log = sect(`Log của <span class="id">${esc(sel.job_id)}</span>`, `<pre class="log" id="joblog">${esc(text || "(chưa có log)")}</pre>`, `<a href="#/jobs">Đóng</a>`);
  }
  const kind = { batch: "Chạy với Prometheus", replay: "Chạy lại từ snapshot", export: "Chụp snapshot" };
  const actions = (j) => j.state === "QUEUED" ? `<button type="button" data-act="job" data-op="cancel" data-id="${j.job_id}">Huỷ</button>`
    : j.state === "RUNNING" ? `<button type="button" data-act="job" data-op="stop" data-id="${j.job_id}">Dừng</button><button type="button" class="warn-btn" data-act="job" data-op="kill" data-id="${j.job_id}" title="Gửi SIGKILL, lần chạy đang dở bị bỏ">Dừng ngay</button>` : "";
  const note = (j) => j.state === "RUNNING" || !j.message ? "" : esc(j.message);
  return head("Job", "Dừng: lần chạy được ghi là \"dừng theo yêu cầu\" và không được tính. Dừng ngay: ngắt tiến trình tức thì, chỉ dùng khi job treo.",
    `<a class="btn go" href="#/run">Chạy mới</a>${refreshBtn}`) + log +
    `<div class="tbl"><table><thead><tr><th>Job</th><th>Loại</th><th>Trial</th><th>Kết quả</th><th>Xếp hàng</th><th>Thời gian chạy</th><th>Ghi chú</th><th></th></tr></thead><tbody>
    ${jobs.map((j) => `<tr class="go-row${sel && sel.job_id === j.job_id ? " on" : ""}" data-href="#/jobs?job=${j.job_id}">
      <td class="id small">${esc(j.job_id)}<div class="dim">${esc(j.requested_by)}</div></td><td>${kind[j.kind] || j.kind}</td><td class="id">${esc(j.run_id || "–")}</td>
      <td>${sq(j.result)}${j.state === "EXITED" && j.exit_code !== null && j.exit_code !== undefined ? ` <span class="small dim">mã ${j.exit_code}</span>` : ""}</td>
      <td class="small">${esc(when(j.queued_at))}</td><td class="small">${j.started_at ? span(j.started_at, j.finished_at) : "–"}</td>
      <td class="small">${note(j)}${(j.controls || []).map((c) => `<div class="dim">${esc(c.requested_by)} bấm ${esc({ cancel: "Huỷ", stop: "Dừng", kill: "Dừng ngay" }[c.action])}${c.reason ? `: ${esc(c.reason)}` : ""}</div>`).join("")}</td>
      <td><span class="tools">${actions(j)}</span></td></tr>`).join("")
      || `<tr><td colspan="8">${empty("Chưa có job nào.", `<p><a href="#/run">Chạy</a> hoặc chạy lại từ <a href="#/snapshots">snapshot</a>.</p>`)}</td></tr>`}</tbody></table></div>`;
};
views.jobs.poll = 2000;

views.snapshots = async () => {
  const snaps = await api.snapshots();
  return head("Snapshot", "File trial JSON do 08_export_trial_data.py xuất. File tải lên được kiểm bằng chính bộ đọc của Tầng 1; cùng nội dung thì là cùng 1 snapshot.",
    `<label class="btn go" style="cursor:pointer">Tải lên file .json<input type="file" id="snap-file" accept=".json,application/json" multiple hidden></label>${refreshBtn}`) +
    `<form id="snap-run"><div class="tbl"><table><thead><tr><th></th><th>Trial</th><th>Nguồn</th><th class="num">Series</th><th class="num">Bằng chứng config</th><th class="num">Cặp có nhãn</th><th>Dung lượng</th><th>Lúc, bởi</th><th>Hash</th><th></th></tr></thead><tbody>
    ${snaps.map((s) => `<tr><td><input type="checkbox" name="snap" value="${esc(s.snapshot_id)}" aria-label="Chọn ${esc(s.trial_id)}"></td><td class="id">${esc(s.trial_id)}</td>
      <td>${sq(s.origin)}${s.note ? `<div class="small dim">${esc(s.note)}</div>` : ""}</td><td class="num">${num(s.series_count)}</td><td class="num">${num(s.config_count)}</td>
      <td class="num">${num(s.labelled_pairs)}</td><td class="small">${bytes(s.size_bytes)}</td><td class="small">${esc(when(s.created_at))}<div class="dim">${esc(s.created_by)}</div></td>
      <td class="id small dim" title="${esc(s.sha256)}">${esc(s.sha256.slice(0, 10))}</td><td><a class="btn" href="/snapshots/${encodeURIComponent(s.snapshot_id)}/file" download>Tải về</a></td></tr>`).join("")
      || `<tr><td colspan="10">${empty("Chưa có snapshot nào.", "<p>Tải lên file trial-XX.json đã export, hoặc chụp từ Prometheus ở trang Chạy.</p>")}</td></tr>`}</tbody></table></div>
    ${snaps.length ? `<div class="tools" style="margin-top:14px"><button class="go" type="submit">Chạy lại Tầng 1 cho snapshot đã chọn</button></div>` : ""}</form>`;
};

views.settings = async () => {
  const cfg = await api.settings();
  const cur = cfg.current?.settings || cfg.defaults;
  const SHORT = { prometheus_url: "Prometheus URL", metrics_backend: "Backend metrics", logs_url: "VictoriaLogs URL", namespace: "Namespace",
    window_days: "Số ngày quan sát", end_time: "Mốc cuối cửa sổ (UTC)", kubeconfig: "kubeconfig", ground_truth_dir: "Thư mục ground truth",
    synth_manifest: "Manifest đợt dữ liệu mới", owner_map: "owner_map.json", source_root: "Mã nguồn cho Tầng 2", api_server: "API Server cho gatekeeper" };
  const field = (f) => {
    const v = cur[f.name];
    const extra = SHORT[f.name] && !f.label.toLowerCase().startsWith(SHORT[f.name].toLowerCase()) ? `${esc(f.label)}. ` : "";
    const hint = `<span class="hint">${extra}<span class="id">${esc(f.cli_flag)}</span></span>`;
    if (f.type === "bool") return `<label class="check"><input type="checkbox" name="${f.name}" ${v ? "checked" : ""}><span>${esc(f.label)}<br>${hint}</span></label>`;
    const label = `<span>${esc(SHORT[f.name] || f.label)}${f.type.endsWith("?") ? "" : " <b>*</b>"}</span>`;
    if (f.type.startsWith("enum:")) return `<label class="field">${label}<select name="${f.name}">${f.type.slice(5).split("|").map((o) => `<option${o === v ? " selected" : ""}>${o}</option>`).join("")}</select>${hint}</label>`;
    const t = f.type.startsWith("int") ? "number" : "text";
    return `<label class="field">${label}<input name="${f.name}" type="${t}" value="${esc(v ?? "")}" ${f.type.endsWith("?") ? "" : "required"} ${t === "number" ? 'min="1" max="30"' : ""}>${hint}</label>`;
  };
  const groups = [["Nguồn dữ liệu", ["prometheus_url", "metrics_backend", "logs_url", "namespace", "window_days", "end_time", "kubeconfig"]],
    ["Ground truth và tách trial", ["ground_truth_dir", "synth_manifest", "owner_map"]],
    ["Tầng 1 và Tầng 2", ["stateful", "fail_on_scrape_gap", "image_config", "allow_short_window", "skip_tier2", "source_root", "api_server"]]];
  const byName = Object.fromEntries(cfg.fields.map((f) => [f.name, f]));
  const hist = cfg.history.map((h, i) => {
    const prev = cfg.history[i + 1]?.settings;
    const diff = prev ? Object.keys(h.settings).filter((k) => JSON.stringify(h.settings[k]) !== JSON.stringify(prev[k])).map((k) => `${k}: ${JSON.stringify(prev[k])} → ${JSON.stringify(h.settings[k])}`) : ["bản đầu tiên"];
    return `<tr><td class="num">${h.version}</td><td class="small">${esc(when(h.saved_at))}</td><td>${esc(h.saved_by)}</td><td class="small">${esc(h.note || "")}</td><td class="id small">${diff.map(esc).join("<br>") || "không đổi"}</td></tr>`;
  }).join("");
  return head("Cấu hình", cfg.current ? `Đang dùng phiên bản ${cfg.current.version}. Lưu là tạo phiên bản mới; job đã xếp hàng giữ phiên bản lúc xếp.` : "Chưa lưu lần nào, đang hiện giá trị mặc định.",
    `<button type="button" data-act="check-prom">Kiểm tra kết nối Prometheus</button>`) + `<div id="prom-result"></div><form id="settings-form">
    ${groups.map(([title, names]) => sect(title, `<div class="form-grid">${names.map((n) => field(byName[n])).join("")}</div>`)).join("")}
    <div class="form-grid" style="margin-bottom:12px"><label class="field wide"><span>Ghi chú cho phiên bản này</span><input name="__note" placeholder="vd. cửa sổ 11 tới 17/12"></label></div>
    <div class="tools"><button class="go" type="submit">Lưu thành phiên bản mới</button></div></form>
    ${cfg.history.length ? sect("Lịch sử", `<div class="tbl"><table><thead><tr><th class="num">Bản</th><th>Lúc</th><th>Bởi</th><th>Ghi chú</th><th>Thay đổi so với bản trước</th></tr></thead><tbody>${hist}</tbody></table></div>`) : ""}`;
};

views.gatekeeper = async () => {
  const calls = await api.toolCalls(300);
  return head("Nhật ký gatekeeper", "Mọi lời gọi tool của Tầng 2 đi qua API Server, kể cả lời gọi bị từ chối hoặc bị giới hạn.", refreshBtn) +
    `<div class="tbl"><table><thead><tr><th>Lúc</th><th>Tool</th><th>Phiên</th><th>Kết quả</th><th class="num">Số kết quả</th><th class="num">Thời gian</th><th>Yêu cầu</th></tr></thead><tbody>
    ${calls.map((c) => `<tr><td class="small">${esc(when(c.created_at))}</td><td class="id">${esc(c.tool_name)}</td><td class="id small">${esc(c.caller || "–")}</td>
      <td>${sq(c.status)}${c.reason ? `<div class="small dim">${esc(c.reason)}</div>` : ""}</td><td class="num">${num(c.result_count)}</td>
      <td class="num">${c.latency_ms === null || c.latency_ms === undefined ? "–" : `${Math.round(c.latency_ms)} ms`}</td><td><code class="small">${esc(String(c.request_json).slice(0, 120))}</code></td></tr>`).join("")
      || `<tr><td colspan="7">${empty("Chưa có lời gọi tool nào.")}</td></tr>`}</tbody></table></div>`;
};

// ---------------------------------------------------------------- ngăn chi tiết
function closeDrawer() { $("#layer").innerHTML = ""; }
function openDrawer(html) {
  $("#layer").innerHTML = `<div class="veil" data-act="close"></div><aside class="drawer" role="dialog" aria-modal="true" tabindex="-1">${html}</aside>`;
  $(".drawer").focus();
}
const closeBtn = `<button type="button" data-act="close">Đóng</button>`;
async function openEdge(id) {
  openDrawer(`<p class="dim">Đang tải…</p>`);
  try {
    const [d, trace] = await Promise.all([api.dependency(id), api.configTrace(id)]);
    const t2 = await api.tier2Edge({ trial_id: d.run_id, source: d.source_canonical_service, destination: d.destination_canonical_service }).catch(() => []);
    const ser = d.attempt_id ? await api.trafficSeries({ attempt_id: d.attempt_id, identity_key: d.identity_key }) : { series: [] };
    const win = windowDays([d]);
    const sum = {};
    for (const s of ser.series) for (const [k, v] of Object.entries(s.daily_counts || {})) sum[k] = (sum[k] || 0) + v;
    const evidence = trace.config_evidence.map((c) => `<div style="margin-bottom:12px"><div class="small"><b>${esc(c.config_finding)}</b> <span class="dim">tìm bởi ${esc(c.extraction_method)}${c.raw_host ? `, host <span class="id">${esc(c.raw_host)}</span>` : ""}${c.unresolved_reason ? `, ${esc(c.unresolved_reason)}` : ""}</span></div>
      ${(c.evidence_refs || []).map((r) => `<div class="small dim" style="margin-top:4px">${esc(r.source_kind)} <span class="id">${esc(r.key)}</span> trong container ${esc(r.container)}</div><div class="quote">${esc(r.quote)}</div>`).join("")}
      ${c.raw_items.map((i) => `<div class="small dim">Gốc: ${esc(i.source_ref || i.source_kind)}</div>`).join("")}</div>`).join("");
    const decisions = d.decisions.map((x) => `<li>${esc(when(x.decided_at))}: <b>${esc(actionLabel(x.reason_code, x.action))}</b>, ${esc(REASON[x.reason_code] || x.reason_code)}, bởi ${esc(x.decided_by)}${x.payload?.note ? `. ${esc(x.payload.note)}` : ""}</li>`).join("");
    openDrawer(`<div class="drawer-head"><div><h2 style="font-size:22px;margin-bottom:6px">${depEdge(d)}</h2>
        <div class="tools">${st(d.dependency_status)}${d.tier2_status ? sq(d.tier2_status) : ""}<span class="small dim">${esc(d.attempt_id)}${d.is_official_attempt ? "" : ", không phải lần chạy chính thức"}</span></div></div>${closeBtn}</div>
      <section><h3>Đặc trưng Tầng 1</h3><dl class="facts">
        <dt>Điểm</dt><dd>${d.score === null || d.score === undefined ? "–" : Number(d.score).toFixed(3)}</dd><dt>Request</dt><dd>${num(d.count)}</dd>
        <dt>7 ngày</dt><dd>${daysStrip(d, win)}</dd><dt>Tỉ lệ lỗi</dt><dd>${pct(d.error_ratio)}${d.unstable ? ` <span class="c-weak">không ổn định</span>` : ""}</dd>
        <dt>Port</dt><dd>${esc(d.port ?? "chưa biết")} <span class="small dim">${esc(d.port_source || "")}</span></dd>
        <dt>Phạm vi, loại</dt><dd>${esc(d.scope)}, ${esc(d.traffic_class)}</dd>
        <dt>Config</dt><dd>${esc(d.config_finding || "không có")}${d.config_match_level ? ` <span class="small dim">(${esc(d.config_match_level)})</span>` : ""}</dd>
        ${d.escalation_reason ? `<dt>Chuyển Tầng 2 vì</dt><dd>${esc(d.escalation_reason)}</dd>` : ""}
        ${d.manual_selector_reason ? `<dt>Cần selector vì</dt><dd>${esc(d.manual_selector_reason)}</dd>` : ""}
        ${d.auto_allow_reason ? `<dt>Tự cho phép vì</dt><dd>${esc(d.auto_allow_reason)}</dd>` : ""}
        <dt>Cờ</dt><dd>${tags(d.flags) || "–"}</dd><dt>Định danh</dt><dd class="id small">${esc(d.identity_key)}</dd></dl></section>
      <section><h3>Bằng chứng config</h3>${evidence || `<p class="dim">Không có dòng config nào trỏ tới cạnh này.</p>`}</section>
      <section><h3>Lưu lượng theo ngày</h3>${ser.series.length ? dailyBars(win || Object.keys(sum).sort(), sum) + `<div class="tbl"><table><thead><tr><th>Path</th><th class="num">Request</th><th class="num">Lỗi</th></tr></thead><tbody>
        ${ser.series.map((s) => `<tr><td class="id">${esc(s.path || "(không có path)")}</td><td class="num">${num(s.count)}</td><td class="num">${num(s.error_count)}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="dim">Không có series nào được lưu cho cạnh này.</p>`}</section>
      ${t2.length ? `<section><h3>Tầng 2: đọc mã nguồn</h3><p>${grp(t2[0].grp)} <span class="small dim">${esc(CONFIG[t2[0].config] || t2[0].config)}</span></p>
        <ul class="small">${(t2[0].reasons || []).map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
        <p class="small"><a href="#/tier2?scope=${encodeURIComponent(`${t2[0].dataset}|${d.run_id}`)}&cfg=${encodeURIComponent(t2[0].config)}">Xem trên trang Tầng 2</a></p></section>` : ""}
      ${d.tier2_session ? `<section><h3>Tầng 2</h3><p>${sq(d.tier2_status)} sau ${d.tier2_session.rounds.length} vòng. <a href="#/tier2/${encodeURIComponent(d.tier2_session_id)}">Xem phiên</a></p></section>` : ""}
      <section><h3>Quyết định</h3>${decisions ? `<ul class="small">${decisions}</ul>` : `<p class="dim">Chưa có quyết định nào cho cạnh này.</p>`}</section>`);
  } catch (e) { openDrawer(errorBox(e) + closeBtn); }
}
async function openException(id) {
  openDrawer(`<p class="dim">Đang tải…</p>`);
  try {
    const [e, yaml] = await Promise.all([api.exception(id), api.exceptionPolicy(id)]);
    const actions = ["ACTIVE", "EXPIRED"].includes(e.status) ? ["EXTEND_EXCEPTION", "REVOKE", "MAKE_PERMANENT"] : [];
    queueCache = [{ reason_code: "EMERGENCY_EXCEPTION_EXPIRED", target_ref: { exception_id: e.exception_id }, queue_item_id: `exc:${e.exception_id}` }];
    openDrawer(`<div class="drawer-head"><div><h2 style="font-size:22px;margin-bottom:6px">${edgeLabel(e.source_service, e.destination_service, { srcNs: e.source_namespace, dstNs: e.destination_namespace, proto: e.protocol, port: e.port })}</h2>
      <div class="tools">${sq(e.status)}<span class="id small dim">${esc(e.exception_id)}</span></div></div>${closeBtn}</div>
      <section><dl class="facts"><dt>Người mở</dt><dd>${esc(e.requested_by)}</dd><dt>Phiếu</dt><dd>${esc(e.ticket)}</dd><dt>Lý do</dt><dd>${esc(e.reason)}</dd>
        <dt>Mở lúc</dt><dd>${esc(when(e.created_at))}</dd><dt>Hết hạn</dt><dd>${esc(when(e.effective_expires_at))} <span class="dim">${esc(ago(e.effective_expires_at))}</span></dd>
        <dt>Lưu lượng thật</dt><dd>${e.traffic_support ? "Tầng 1 vẫn thấy cạnh này" : "Không thấy"}</dd></dl></section>
      ${actions.length ? `<section data-qid="exc:${esc(e.exception_id)}"><h3>Xử lý</h3><div class="tools">${actions.map((a) => `<button type="button" data-act="open-form" data-action="${a}">${esc(ACTION[a])}</button>`).join("")}</div><div class="form-slot"></div></section>` : ""}
      <section><div class="item-top"><h3>NetworkPolicy cần áp dụng</h3><a class="btn" href="${api.exceptionPolicyUrl(e.exception_id)}" download="${esc(e.resource_name)}.yaml">Tải YAML</a></div>
        <p class="small dim">Áp dụng bằng <code>kubectl apply -f ${esc(e.resource_name)}.yaml</code>.</p><pre class="block">${esc(yaml)}</pre></section>
      <section><h3>Lịch sử quyết định</h3>${e.decisions.length ? `<ul class="small">${e.decisions.map((x) => `<li>${esc(when(x.decided_at))}: <b>${esc(ACTION[x.action] || x.action)}</b> bởi ${esc(x.decided_by)}${x.payload?.reason ? `. ${esc(x.payload.reason)}` : ""}</li>`).join("")}</ul>` : `<p class="dim">Chưa có.</p>`}</section>`);
  } catch (err) { openDrawer(errorBox(err) + closeBtn); }
}

// ---------------------------------------------------------------- router
let current = { route: "overview", arg: null, params: {} };
let pollTimer;
function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "") || "overview";
  const [path, query = ""] = raw.split("?");
  const [route, ...rest] = path.split("/");
  return { route: views[route] ? route : "overview", arg: rest.length ? decodeURIComponent(rest.join("/")) : null, params: Object.fromEntries(new URLSearchParams(query)) };
}
function setParam(name, value) {
  const params = { ...current.params };
  if (value) params[name] = value; else delete params[name];
  if (name === "run") delete params.key;
  const qs = new URLSearchParams(params).toString();
  location.hash = `#/${current.route}${current.arg ? "/" + encodeURIComponent(current.arg) : ""}${qs ? "?" + qs : ""}`;
}
function setSync(ok, text) { $("#sync").innerHTML = `<span class="sync-dot${ok ? "" : " off"}"></span>${esc(text)}`; }
async function render({ quiet = false } = {}) {
  current = parseHash();
  document.querySelectorAll("#nav a").forEach((a) => (a.dataset.route === current.route ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  const main = $("#main");
  if (!quiet) main.innerHTML = `<p class="dim">Đang tải…</p>`;
  try {
    const html = await views[current.route](current.params, current.arg);
    const busy = main.contains(document.activeElement) && document.activeElement.matches("input, select, textarea");
    if (quiet && (busy || main.querySelector(".form-slot:not(:empty)"))) return;
    const y = window.scrollY, logBox = $("#joblog"), atBottom = logBox && logBox.scrollTop + logBox.clientHeight >= logBox.scrollHeight - 8;
    main.innerHTML = html;
    if (quiet) window.scrollTo(0, y);
    const nl = $("#joblog");
    if (nl && (atBottom || !quiet)) nl.scrollTop = nl.scrollHeight;
    setSync(true, `Cập nhật ${new Date().toLocaleTimeString("vi-VN")}`);
  } catch (e) {
    if (!quiet) main.innerHTML = head("Lỗi") + errorBox(e);
    setSync(false, e instanceof ApiError && e.status === 0 ? "Mất kết nối API" : "Lỗi khi tải");
  }
  clearInterval(pollTimer);
  const every = views[current.route].poll;
  if (every) pollTimer = setInterval(() => { if (!document.hidden && !$("#layer").innerHTML) render({ quiet: true }); }, every);
}
async function refreshCounts() {
  try {
    const ov = await getOverview(true);
    const set = (k, n, level) => { const el = document.querySelector(`[data-count="${k}"]`); if (el) { el.textContent = n || ""; el.className = `n${n ? ` ${level}` : ""}`; } };
    set("review", ov.review.total, ov.review.by_urgency.high ? "alarm" : "hot");
    set("alerts", ov.ops_alerts, "alarm");
    set("exceptions", (ov.exceptions.ACTIVE || 0) + (ov.exceptions.EXPIRED || 0), ov.exceptions.EXPIRED ? "alarm" : "hot");
    set("changes", ov.unattributed_changes, "alarm");
    set("blocked", ov.blocked_flows, "alarm");
    set("jobs", ov.jobs.running + ov.jobs.queued, "hot");
  } catch { /* trang chính tự báo lỗi */ }
}

// ---------------------------------------------------------------- sự kiện
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-act], [data-edge], [data-exc], [data-t2edge], [data-t2site], [data-grp], tr[data-href]");
  if (!t) return;
  if (t.dataset.t2edge) { openTier2Edge(t.dataset.t2edge); return; }
  if (t.dataset.t2site) { openTier2Site(t.dataset.t2site); return; }
  if (t.dataset.grp) { ev.preventDefault(); setParam("grp", t.dataset.grp); return; }
  if (t.matches("tr[data-href]") && !ev.target.closest("a, button, input, label")) { location.hash = t.dataset.href; return; }
  if (t.dataset.edge && !ev.target.closest("a")) { openEdge(t.dataset.edge); return; }
  if (t.dataset.exc && !ev.target.closest("a, button")) { openException(t.dataset.exc); return; }
  const act = t.dataset.act;
  try {
    if (act === "refresh") { overviewCache = null; render(); refreshCounts(); }
    else if (act === "close") closeDrawer();
    else if (act === "menu") $("#rail").classList.toggle("open");
    else if (act === "open-form") {
      const box = t.closest("[data-qid]");
      const item = queueCache.find((i) => i.queue_item_id === box.dataset.qid);
      if (item) { box.querySelector(".form-slot").innerHTML = decisionForm(item, t.dataset.action); box.querySelector(".form-slot input, .form-slot textarea")?.focus(); }
    } else if (act === "cancel-form") t.closest(".form-slot").innerHTML = "";
    else if (act === "abort") {
      t.disabled = true;
      await api.abortSession(t.dataset.id);
      toast("Đã yêu cầu dừng phiên. Tầng 2 dừng ở cuối vòng đang chạy."); render();
    } else if (act === "job") {
      const by = reviewer();
      t.disabled = true;
      await api.jobControl(t.dataset.id, t.dataset.op, { requested_by: by });
      toast({ cancel: "Đã huỷ job.", stop: "Đã gửi yêu cầu dừng.", kill: "Đã dừng ngay." }[t.dataset.op]);
      render(); refreshCounts();
    } else if (act === "export") {
      const by = reviewer();
      t.disabled = true;
      const r = await api.createJobs({ kind: "export", requested_by: by });
      toast(`Đã xếp hàng ${r.job_ids[0]}.`); location.hash = `#/jobs?job=${r.job_ids[0]}`;
    } else if (act === "check-prom") {
      const url = $("#settings-form [name=prometheus_url]")?.value;
      $("#prom-result").innerHTML = `<p class="dim">Đang kiểm tra…</p>`;
      const r = await api.checkPrometheus(url);
      $("#prom-result").innerHTML = r.ok
        ? `<div class="note"><b>Kết nối được ${esc(r.url)}</b> trong ${r.latency_ms} ms: ${r.targets} target${r.targets_down.length ? `, ${r.targets_down.length} đang down (${esc(r.targets_down.join(", "))})` : ", tất cả đang up"}.</div>`
        : `<div class="note x"><b>Không kết nối được ${esc(r.url)}.</b> ${esc(r.error)}</div>`;
    }
  } catch (e) { toast(e.message, true); t.disabled = false; }
});
document.addEventListener("change", async (ev) => {
  const el = ev.target.closest("[data-param]");
  if (el && el.tagName === "SELECT") setParam(el.dataset.param, el.value);
  if (ev.target.id === "snap-file") {
    const files = [...ev.target.files];
    let by;
    try { by = reviewer(); } catch (e) { toast(e.message, true); return; }
    let ok = 0;
    for (const f of files) {
      try {
        const r = await api.uploadSnapshot({ content: await f.text(), uploaded_by: by, filename: f.name });
        ok++;
        if (r.duplicate) toast(`${f.name} trùng nội dung với snapshot ${r.snapshot_id} đã có.`);
      } catch (e) { toast(`${f.name}: ${e.message}`, true); }
    }
    if (ok) { toast(`Đã nhận ${ok} trên ${files.length} file.`); render(); }
  }
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && $("#layer").innerHTML) closeDrawer();
  const el = ev.target.closest("input[data-param]");
  if (el && ev.key === "Enter") setParam(el.dataset.param, el.value.trim());
  const g = ev.target.closest("g[data-edge]");
  if (g && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); openEdge(g.dataset.edge); }
});
document.addEventListener("submit", async (ev) => {
  if (ev.target.id === "policy-gen" || ev.target.id === "policy-check") {
    ev.preventDefault();
    const btn = ev.target.querySelector("button[type=submit]");
    btn.disabled = true;
    try {
      const f = Object.fromEntries(new FormData(ev.target).entries());
      const body = { requested_by: reviewer(), ambient: !!f.ambient, inventory: f.inventory || null, run_id: f.run_id || null };
      const r = ev.target.id === "policy-gen" ? await api.policyGenerate(body) : await api.policyCheck({ ...body, policy_yaml: f.policy_yaml });
      if (!r.policy_yaml) r.policy_yaml = f.policy_yaml;
      policyDraft = r;
      toast(`${VERDICT[r.verdict][1]}: ${r.report_id}`, r.verdict === "BLOCKED");
      location.hash = `#/policy/${r.report_id}`;
    } catch (e) { toast(e.message, true); btn.disabled = false; }
    return;
  }
  if (ev.target.id === "run-tier2") {
    ev.preventDefault();
    try {
      const f = Object.fromEntries(new FormData(ev.target).entries());
      const r = await api.createJobs({ kind: "tier2", requested_by: reviewer(), params: f });
      toast(`Đã xếp hàng ${r.job_ids[0]}.`); location.hash = `#/jobs?job=${r.job_ids[0]}`;
    } catch (e) { toast(e.message, true); }
    return;
  }
  const form = ev.target;
  ev.preventDefault();
  const btn = form.querySelector("button[type=submit]");
  try {
    if (form.matches("form.decision")) {
      const { reason_code, target_ref: ref } = JSON.parse(form.dataset.item);
      const target_ref = { ...ref };
      if (form.elements.__all_trials?.checked) delete target_ref.run_id;
      const body = { reason_code, target_ref, action: form.dataset.action, decided_by: reviewer(), payload: payloadFrom(form) };
      btn.disabled = true;
      await api.decide(body);
      toast(`Đã ghi: ${actionLabel(reason_code, body.action)}.`);
      overviewCache = null;
      if ($("#layer").innerHTML && reason_code === "EMERGENCY_EXCEPTION_EXPIRED") openException(target_ref.exception_id);
      else render();
      refreshCounts();
    } else if (form.id === "exc-form") {
      const data = Object.fromEntries(new FormData(form).entries());
      const body = {};
      for (const [k, v] of Object.entries(data)) if (String(v).trim()) body[k] = String(v).trim();
      body.port = Number(body.port);
      body.expires_at = new Date(data.expires_at).toISOString();
      btn.disabled = true;
      const rec = await api.createException(body);
      toast(`Đã mở ngoại lệ ${rec.exception_id}. Tải YAML và áp dụng để có hiệu lực.`);
      refreshCounts();
      location.hash = "#/exceptions";
      setTimeout(() => openException(rec.exception_id), 350);
    } else if (form.id === "run-batch") {
      const picked = [...form.querySelectorAll("input[name=trial]:checked")].map((x) => x.value);
      const extra = (form.elements.extra.value || "").split(/[\s,]+/).filter(Boolean);
      const runs = [...new Set([...picked, ...extra])];
      if (!runs.length) throw new Error("Chọn hoặc gõ ít nhất 1 trial.");
      btn.disabled = true;
      const r = await api.createJobs({ kind: "batch", run_ids: runs, requested_by: reviewer() });
      toast(`Đã xếp hàng ${r.job_ids.length} job.`); location.hash = "#/jobs";
    } else if (form.id === "snap-run") {
      const ids = [...form.querySelectorAll("input[name=snap]:checked")].map((x) => x.value);
      if (!ids.length) throw new Error("Chọn ít nhất 1 snapshot.");
      btn.disabled = true;
      const r = await api.createJobs({ kind: "replay", snapshot_ids: ids, requested_by: reviewer() });
      toast(`Đã xếp hàng ${r.job_ids.length} job chạy lại Tầng 1.`); location.hash = "#/jobs";
    } else if (form.id === "settings-form") {
      const cfg = await api.settings();
      const settings = {};
      for (const f of cfg.fields) {
        const el = form.elements[f.name];
        if (!el) continue;
        if (f.type === "bool") settings[f.name] = el.checked;
        else if (f.type.startsWith("int")) settings[f.name] = Number(el.value);
        else settings[f.name] = el.value.trim() || null;
      }
      btn.disabled = true;
      const r = await api.saveSettings({ settings, saved_by: reviewer(), note: form.elements.__note.value.trim() || null });
      toast(`Đã lưu phiên bản ${r.version}.`); render();
    }
  } catch (e) { toast(e.message, true); if (btn) btn.disabled = false; }
});

const rv = $("#reviewer");
rv.value = store.get("kltn.reviewer");
rv.addEventListener("change", () => store.set("kltn.reviewer", rv.value.trim()));
$("#theme").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark" || (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "light" : "dark";
  store.set("kltn.theme", document.documentElement.dataset.theme);
});
const savedTheme = store.get("kltn.theme");
if (savedTheme) document.documentElement.dataset.theme = savedTheme;
window.addEventListener("hashchange", () => { closeDrawer(); $("#rail").classList.remove("open"); render(); });
render();
refreshCounts();
setInterval(() => { if (!document.hidden) refreshCounts(); }, 5000);
