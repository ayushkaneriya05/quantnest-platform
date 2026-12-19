import api from "./api";

export const executionReportsApi = {
  overview: (signal) => api.get("/analytics/reports/overview/", { signal }),
  overviewReview: (signal) => api.get("/analytics/reports/overview-review/", { signal }),
  report: (params, signal) => api.get("/analytics/reports/", { params, signal }),
  trades: (params, signal) => api.get("/analytics/reports/trades/", { params, signal }),
  export: (params) => api.get("/analytics/reports/export/", { params }),
  researchContext: (payload) => api.post("/analytics/reports/research-context/", payload),
};
