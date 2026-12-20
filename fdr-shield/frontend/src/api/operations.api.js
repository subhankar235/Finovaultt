import { client } from './client';

export const createOperation = (body) =>
  client.post('/operations/', body).then((r) => r.data);

export const runOperation = (operationId) =>
  client.post(`/operations/${operationId}/run`).then((r) => r.data);

export const getOperation = (operationId) =>
  client.get(`/operations/${operationId}`).then((r) => r.data);

export const getOperationStatus = (operationId) =>
  client.get(`/operations/${operationId}/status`).then((r) => r.data);

export const listOperations = (params) =>
  client.get('/operations/', { params }).then((r) => r.data);

export const requestOperationApproval = (operationId, body) =>
  client.post(`/operations/${operationId}/request-approval`, body).then((r) => r.data);

export const decideOperationApproval = (operationId, body) =>
  client.post(`/operations/${operationId}/approve`, body).then((r) => r.data);

export const getOperationToolCatalog = () =>
  client.get('/operations/catalog/tools').then((r) => r.data);

export const getOperationReport = (operationId, params) =>
  client.get(`/operations/${operationId}/report`, { params }).then((r) => r.data);
