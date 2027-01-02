// Talks to the server. The login token stays in this variable and is never saved,
// so somebody who opens this browser later finds nothing.
let token = null;

export class Problem extends Error {
  constructor(status, code, message, retryable, headers) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryable = retryable;
    this.headers = headers;
  }
}

export function setToken(newToken) {
  token = newToken;
}

export async function send(method, path, body, authorization) {
  const headers = {};
  if (authorization) headers.Authorization = authorization;
  if (body) headers["Content-Type"] = "application/json";
  try {
    return await fetch(path, { method, headers, body });
  } catch {
    throw new Problem(0, "NO_CONNECTION", "Gawah did not answer. Check that it is running, then try again.", true);
  }
}

export async function readReply(reply) {
  const content = reply.status === 204 ? null : await reply.json().catch(() => ({}));
  if (!reply.ok) {
    throw new Problem(reply.status, content.code, content.message ?? "Something went wrong.", content.retryable ?? false, reply.headers);
  }
  return content;
}

// A request from the owner. Requests from the wearable are in wearable.js.
export async function call(method, path, content) {
  const body = content === undefined ? undefined : JSON.stringify(content);
  return readReply(await send(method, path, body, token && `Bearer ${token}`));
}
