export async function readJson(response) {
  const text = await response.text();
  try {
    return JSON.parse(text);
  } catch (err) {
    const error = new Error(`Could not load prices (${response.status})`);
    error.status = response.status;
    throw error;
  }
}

export async function getJson(url) {
  const response = await fetch(url);
  const payload = await readJson(response);
  return { response, payload };
}

export async function sendJson(url, method, body) {
  const response = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let payload = {};
  try {
    payload = await readJson(response);
  } catch (err) {
    payload = { error: "request failed" };
  }
  return { response, payload };
}
