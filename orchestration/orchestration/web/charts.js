// Biểu đồ SVG tự vẽ (không thư viện ngoài, chạy được trên máy không có mạng).
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e4 ? `${Math.round(n / 1e3)}k` : String(Math.round(n)));

/** Cột theo ngày. `days`: danh sách ngày (thứ tự hiển thị); `values`: {ngày: số}. */
export function dailyBars(days, values, { height = 150, color = "var(--ok)" } = {}) {
  if (!days.length) return `<p class="muted">Không có số liệu theo ngày cho series này.</p>`;
  const w = 560, padL = 8, padB = 34, padT = 18;
  const max = Math.max(1, ...days.map((d) => values[d] || 0));
  const slot = (w - padL * 2) / days.length;
  const bw = Math.min(46, slot * 0.66);
  const bars = days.map((d, i) => {
    const v = values[d] || 0;
    const h = ((height - padB - padT) * v) / max;
    const x = padL + i * slot + (slot - bw) / 2;
    const y = height - padB - h;
    const label = d.slice(5).split("-").reverse().join("/");
    return `<g><title>${esc(d)}: ${v}</title>
      ${v ? `<rect x="${x}" y="${y}" width="${bw}" height="${Math.max(h, 1.5)}" rx="1.5" fill="${color}"/>`
          : `<rect x="${x}" y="${height - padB - 2}" width="${bw}" height="2" fill="var(--line-strong)"/>`}
      <text x="${x + bw / 2}" y="${y - 5}" text-anchor="middle" class="val">${v ? fmt(v) : ""}</text>
      <text x="${x + bw / 2}" y="${height - padB + 16}" text-anchor="middle">${esc(label)}</text></g>`;
  }).join("");
  return `<div class="chart"><svg viewBox="0 0 ${w} ${height}" role="img" aria-label="Số request theo ngày">
    <line class="axis" x1="${padL}" x2="${w - padL}" y1="${height - padB}" y2="${height - padB}"/>${bars}</svg></div>`;
}

/** Phân bố số cạnh theo số ngày có lưu lượng (1..7) — nhóm thưa nằm bên trái. */
export function daysHistogram(counts, { height = 140 } = {}) {
  const keys = [1, 2, 3, 4, 5, 6, 7];
  const vals = Object.fromEntries(keys.map((k) => [String(k), counts[k] || 0]));
  const labels = keys.map(String);
  const max = Math.max(1, ...Object.values(vals));
  const w = 560, padB = 34, padT = 18, slot = w / keys.length, bw = slot * 0.6;
  const bars = labels.map((k, i) => {
    const v = vals[k];
    const h = ((height - padB - padT) * v) / max;
    const x = i * slot + (slot - bw) / 2, y = height - padB - h;
    const color = Number(k) <= 2 ? "var(--warn)" : "var(--ok)";
    return `<g><title>${v} cạnh có lưu lượng ${k}/7 ngày</title>
      <rect x="${x}" y="${y}" width="${bw}" height="${Math.max(h, v ? 1.5 : 0)}" rx="1.5" fill="${color}"/>
      <text x="${x + bw / 2}" y="${y - 5}" text-anchor="middle" class="val">${v || ""}</text>
      <text x="${x + bw / 2}" y="${height - padB + 16}" text-anchor="middle">${k} ngày</text></g>`;
  }).join("");
  return `<div class="chart"><svg viewBox="0 0 ${w} ${height}" role="img" aria-label="Phân bố số ngày có lưu lượng">
    <line class="axis" x1="0" x2="${w}" y1="${height - padB}" y2="${height - padB}"/>${bars}</svg></div>`;
}

/** Cột ngang thang log: so được cạnh 3 request với cạnh 900 nghìn request trên cùng 1 hình. */
export function logBars(items, { width = 560 } = {}) {
  if (!items.length) return "";
  const rowH = 22, labelW = 230, w = width, h = items.length * rowH + 6;
  const maxLog = Math.log10(Math.max(10, ...items.map((i) => i.value)));
  const rows = items.map((it, idx) => {
    const lv = Math.log10(Math.max(1, it.value));
    const bw = ((w - labelW - 60) * lv) / maxLog;
    const y = idx * rowH + 4;
    return `<g><title>${esc(it.label)}: ${it.value}</title>
      <text x="${labelW - 8}" y="${y + 13}" text-anchor="end">${esc(it.label.length > 34 ? it.label.slice(0, 33) + "…" : it.label)}</text>
      <rect x="${labelW}" y="${y + 3}" width="${Math.max(bw, 2)}" height="12" rx="1.5" fill="${it.color || "var(--info)"}"/>
      <text x="${labelW + Math.max(bw, 2) + 6}" y="${y + 13}" class="val">${fmt(it.value)}</text></g>`;
  }).join("");
  return `<div class="chart"><svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Số request theo cạnh, thang log">${rows}</svg></div>`;
}
