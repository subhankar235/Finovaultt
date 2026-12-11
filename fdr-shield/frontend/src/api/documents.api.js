import { client } from './client';

export const uploadDocument = (fdrId, file, docType) => {
  const body = new FormData();
  body.append('file', file);
  return client.post(`/documents/${fdrId}`, body, { params: { doc_type: docType } }).then((r) => r.data);
};
export const listDocuments = (fdrId) => client.get(`/documents/${fdrId}`).then((r) => r.data);
