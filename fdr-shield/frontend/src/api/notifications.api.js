import { client } from './client';

export const listNotifications = (params) => client.get('/notifications', { params }).then((r) => r.data);
export const getNotificationAttempts = (id) => client.get(`/notifications/${id}/attempts`).then((r) => r.data);
export const sendTestAlert = (fdrId, stage) => client.post('/notifications/test', null, { params: { fdr_id: fdrId, stage } }).then((r) => r.data);
export const retryNotification = (id, idempotencyKey = crypto.randomUUID()) =>
  client.post(`/notifications/${id}/retry`, null, { headers: { 'Idempotency-Key': idempotencyKey } }).then((r) => r.data);
export const markNotificationRead = (id) => client.post(`/notifications/${id}/read`).then((r) => r.data);
export const markAllNotificationsRead = () => client.post('/notifications/read-all').then((r) => r.data);
export const getUnreadCount = () => client.get('/notifications/unread-count').then((r) => r.data);

