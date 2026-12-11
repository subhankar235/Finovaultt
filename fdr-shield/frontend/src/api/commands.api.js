import { client } from './client';

export const interpretCommand = (body) => client.post('/commands/interpret', body).then((r) => r.data);
export const confirmCommand = (id, planHash) => client.post(`/commands/${id}/confirm`, { plan_hash: planHash }).then((r) => r.data);
export const cancelCommand = (id, reason) => client.post(`/commands/${id}/cancel`, { reason }).then((r) => r.data);
export const listCommands = (params) => client.get('/commands', { params }).then((r) => r.data);
export const getCommand = (id) => client.get(`/commands/${id}`).then((r) => r.data);
export const commandStreamUrl = (id) => `${client.defaults.baseURL}/commands/${id}/stream`;
