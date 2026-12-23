// Minimal fetch helper replacing axios: post/get returning { data },
// errors carry .response like axios so existing handlers keep working.
async function request(method, url, body, config = {}) {
  const res = await fetch(url, {
    method,
    headers: { 'Content-Type': 'application/json', ...(config.headers || {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: config.timeout ? AbortSignal.timeout(config.timeout) : undefined,
  });
  const text = await res.text();
  let data = text;
  try { data = text ? JSON.parse(text) : null; } catch { /* plain text */ }
  if (!res.ok) {
    const err = new Error((data && data.error) || `Request failed with status ${res.status}`);
    err.response = { data, status: res.status };
    throw err;
  }
  return { data, status: res.status };
}
module.exports = {
  get: (url, config) => request('GET', url, undefined, config),
  post: (url, body, config) => request('POST', url, body, config),
};
