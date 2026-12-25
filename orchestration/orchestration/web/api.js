// Gọi API Server cùng origin (giao diện phục vụ ở /ui, API ở gốc).
export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function request(method, path, body) {
  const opts = { method, headers: { Accept: "application/json" } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new ApiError(0, "Không kết nối được API Server. Kiểm tra tiến trình cli_api còn chạy không.");
  }
  const text = await res.text();
  let data = text;
  try { data = text ? JSON.parse(text) : null; } catch { /* YAML / text thường */ }
  if (!res.ok) {
    const detail = data && typeof data === "object" ? (data.detail ?? data.reason ?? text) : text;
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

const q = (params) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) if (v !== undefined && v !== null && v !== "") s.set(k, v);
  const str = s.toString();
  return str ? `?${str}` : "";
};

export const api = {
  overview: () => request("GET", "/overview"),
  dependencies: (p) => request("GET", `/dependencies${q(p)}`),
  dependency: (id) => request("GET", `/dependencies/${id}`),
  pipelineRuns: (p) => request("GET", `/pipeline-runs${q(p)}`),
  pipelineRun: (runId) => request("GET", `/pipeline-runs/${encodeURIComponent(runId)}`),
  quality: (p) => request("GET", `/collection-quality${q(p)}`),
  sessions: (p) => request("GET", `/agent-sessions${q(p)}`),
  session: (id) => request("GET", `/agent-sessions/${encodeURIComponent(id)}`),
  abortSession: (id) => request("POST", `/agent-sessions/${encodeURIComponent(id)}/abort`),
  toolCalls: (limit = 300) => request("GET", `/agent-tool-call-log${q({ limit })}`),
  reviewQueue: (p) => request("GET", `/review-queue${q(p)}`),
  opsAlerts: (p) => request("GET", `/ops-alerts${q(p)}`),
  reasonCodes: () => request("GET", "/reason-codes"),
  decisions: (p) => request("GET", `/decisions${q(p)}`),
  decide: (body) => request("POST", "/decisions", body),
  exceptions: (p) => request("GET", `/exceptions${q(p)}`),
  exception: (id) => request("GET", `/exceptions/${encodeURIComponent(id)}`),
  exceptionPolicyUrl: (id) => `/exceptions/${encodeURIComponent(id)}/policy`,
  exceptionPolicy: (id) => request("GET", `/exceptions/${encodeURIComponent(id)}/policy`),
  createException: (body) => request("POST", "/exceptions", body),
  configChanges: (p) => request("GET", `/config-changes${q(p)}`),
  blocked: (p) => request("GET", `/blocked-connections${q(p)}`),
  configTrace: (id) => request("GET", `/config-trace/${id}`),
  configItems: (p) => request("GET", `/config-items${q(p)}`),
  configExtractions: (p) => request("GET", `/config-extractions${q(p)}`),
  trafficSeries: (p) => request("GET", `/traffic-series${q(p)}`),
  settings: () => request("GET", "/settings"),
  saveSettings: (body) => request("POST", "/settings", body),
  checkPrometheus: (url) => request("GET", `/settings/check-prometheus${q({ url })}`),
  jobs: () => request("GET", "/jobs"),
  jobLog: (id) => request("GET", `/jobs/${encodeURIComponent(id)}/log`),
  createJobs: (body) => request("POST", "/jobs", body),
  policyGenerate: (body) => request("POST", "/policy/generate", body),
  policyCheck: (body) => request("POST", "/policy-impact-check", body),
  policyReports: () => request("GET", "/policy/reports"),
  policyReport: (id) => request("GET", `/policy/reports/${encodeURIComponent(id)}`),
  policyYamlUrl: (id) => `/policy/reports/${encodeURIComponent(id)}/yaml`,
  jobControl: (id, op, body) => request("POST", `/jobs/${encodeURIComponent(id)}/${op}`, body),
  snapshots: () => request("GET", "/snapshots"),
  uploadSnapshot: (body) => request("POST", "/snapshots", body),
  tier2Runs: (p) => request("GET", `/tier2/runs${q(p)}`),
  tier2Run: (key) => request("GET", `/tier2/run${q({ run_key: key })}`),
  tier2Edge: (p) => request("GET", `/tier2/edge${q(p)}`),
};
