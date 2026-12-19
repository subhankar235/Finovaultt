import{client}from'./client';
export const createRenewal=body=>client.post('/renewals',body).then(r=>r.data);
export const listRenewals=params=>client.get('/renewals',{params}).then(r=>r.data);
export const getRenewal=id=>client.get(`/renewals/${id}`).then(r=>r.data);
export const decideRenewal=(id,body)=>client.post(`/renewals/${id}/decision`,body).then(r=>r.data);
