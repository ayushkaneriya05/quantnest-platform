/**
 * Strategy API service - handles all strategy-related API calls
 */
import api from './api';

const STRATEGIES_URL = '/strategies/';

// Strategy CRUD
export const strategyApi = {
  getDefinition: async (id) => (await api.get(`${STRATEGIES_URL}strategies/${id}/definition/`)).data,
  validateDefinition: async (id, document) => (await api.post(`${STRATEGIES_URL}strategies/${id}/validate-definition/`, { document })).data,
  saveDefinition: async (id, document, revision) => (await api.put(`${STRATEGIES_URL}strategies/${id}/definition/`, { document, revision })).data,
  getShared: async (id, signal) => {
    const response = await api.get(`${STRATEGIES_URL}shared/${id}/`, { signal, publicRequest: true, withCredentials: false });
    return response.data;
  },
  cloneShared: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}shared/${id}/clone/`);
    return response.data;
  },
  getTemplates: async () => {
    const response = await api.get(`${STRATEGIES_URL}strategies/templates/`);
    return response.data?.templates || [];
  },
  createFromTemplate: async (templateKey, name) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/from-template/`, {
      template_key: templateKey,
      ...(name ? { name } : {}),
    });
    return response.data;
  },
  // Get all strategies
  getAll: async (params = {}, signal) => {
    const response = await api.get(`${STRATEGIES_URL}strategies/`, { params, signal });
    return response.data;
  },

  // Get single strategy
  getById: async (id) => {
    const response = await api.get(`${STRATEGIES_URL}strategies/${id}/`);
    return response.data;
  },

  // Create new strategy
  create: async (data) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/`, data);
    return response.data;
  },

  // Update strategy
  update: async (id, data) => {
    const response = await api.patch(`${STRATEGIES_URL}strategies/${id}/`, data);
    return response.data;
  },

  // Delete strategy
  delete: async (id) => {
    await api.delete(`${STRATEGIES_URL}strategies/${id}/`);
  },

  // Clone strategy
  clone: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/clone/`);
    return response.data;
  },

  // Activate strategy
  activate: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/activate/`);
    return response.data;
  },

  // Archive strategy
  archive: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/archive/`);
    return response.data;
  },

  // Halt and Archive strategy
  haltAndArchive: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/halt-and-archive/`);
    return response.data;
  },

  // Pause active strategy
  pause: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/pause/`);
    return response.data;
  },

  // Unarchive strategy back to draft
  unarchive: async (id) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/unarchive/`);
    return response.data;
  },

  summary: async (params = {}) => (await api.get(`${STRATEGIES_URL}strategies/summary/`, { params })).data,
  getVersion: async (id, versionId) => (await api.get(`${STRATEGIES_URL}strategies/${id}/versions/${versionId}/`)).data,
  // Get versions
  getVersions: async (id, params = {}, signal) => {
    const response = await api.get(`${STRATEGIES_URL}strategies/${id}/versions/`, { params, signal });
    return response.data;
  },

  // Create version snapshot
  createVersion: async (id, notes) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/create-version/`, { notes });
    return response.data;
  },

  // Rollback to version
  rollback: async (id, versionId) => {
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/rollback/`, { version_id: versionId });
    return response.data;
  },

  // Deployment
  deployPaper: async (id, options = {}) => {
    const payload = {};
    if (options?.versionId) payload.version_id = options.versionId;
    if (options?.allocationAmount) payload.allocation_amount = options.allocationAmount;
    payload.slippage_pct = options?.slippagePct ?? 0;
    payload.charge_profile = options?.chargeProfile || null;
    payload.include_charges = options?.includeCharges ?? true;
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/deploy-paper/`, payload);
    return response.data;
  },

  deployLive: async (id, options = {}) => {
    const payload = {};
    if (options?.versionId) payload.version_id = options.versionId;
    if (options?.allocationAmount) payload.allocation_amount = options.allocationAmount;
    if (options?.brokerCredential) payload.broker_credential = options.brokerCredential;
    const response = await api.post(`${STRATEGIES_URL}strategies/${id}/deploy-live/`, payload);
    return response.data;
  },

  createTag: async (data) => {
    const response = await api.post(`${STRATEGIES_URL}tags/`, data);
    return response.data;
  },
};
