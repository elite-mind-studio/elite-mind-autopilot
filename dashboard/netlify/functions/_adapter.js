// Runs the dashboard's Vercel-style handlers (api/*.js: handler(req, res)) as Netlify Functions,
// so the same code works on both hosts (Vercel was blocked in Dec 2026, the dashboard moved to Netlify).
module.exports = handler => event => new Promise(resolve => {
  const headers = {};
  let statusCode = 200;
  const done = (body, type) => {
    if (type && !headers["Content-Type"]) headers["Content-Type"] = type;
    resolve({ statusCode, headers, body });
  };
  const res = {
    setHeader: (key, value) => { headers[key] = value; return res; },
    status: code => { statusCode = code; return res; },
    json: data => done(JSON.stringify(data), "application/json"),
    send: body => done(String(body)),
    end: body => done(body || ""),
  };
  let body = event.isBase64Encoded ? Buffer.from(event.body || "", "base64").toString() : event.body;
  // Vercel parses JSON bodies for the handler; do the same
  if (body && /json/i.test((event.headers || {})["content-type"] || "")) {
    try { body = JSON.parse(body); } catch { /* keep the raw text */ }
  }
  const req = { method: event.httpMethod, headers: event.headers || {}, query: event.queryStringParameters || {}, body };
  Promise.resolve(handler(req, res)).catch(err => {
    statusCode = 500;
    done(JSON.stringify({ error: String((err && err.message) || err) }), "application/json");
  });
});
