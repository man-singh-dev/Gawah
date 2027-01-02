// The demo wearable. It signs each request like a real one, and the secret itself is never sent.
import { Problem, readReply, send } from "./api.js";

const text = new TextEncoder();
const hex = (bytes) => [...new Uint8Array(bytes)].map((byte) => byte.toString(16).padStart(2, "0")).join("");

export class Wearable {
  #key;
  #clockError = 0; // Seconds between the server's clock and ours.

  constructor(id, key, isOn, switchVersion) {
    this.id = id;
    this.#key = key;
    this.isOn = isOn;
    this.switchVersion = switchVersion;
  }

  static async connect(id, secret, isOn, switchVersion) {
    const key = await crypto.subtle.importKey("raw", text.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
    return new Wearable(id, key, isOn, switchVersion);
  }

  async #sign(method, path, body) {
    const timestamp = Math.floor(Date.now() / 1000) + this.#clockError;
    const bodyHash = hex(await crypto.subtle.digest("SHA-256", text.encode(body)));
    const signed = [method, path, this.id, timestamp, bodyHash].join("\n");
    const signature = hex(await crypto.subtle.sign("HMAC", this.#key, text.encode(signed)));
    return `Gawah-HMAC device=${this.id}, ts=${timestamp}, sig=${signature}`;
  }

  async #send(method, path, content) {
    const body = JSON.stringify(content);
    let reply = await send(method, path, body, await this.#sign(method, path, body));
    const serverTime = reply.headers.get("Gawah-Server-Time");
    if (serverTime) {
      // Our clock is wrong. Use the server's time and sign once more.
      this.#clockError = Number(serverTime) - Math.floor(Date.now() / 1000);
      reply = await send(method, path, body, await this.#sign(method, path, body));
    }
    return reply;
  }

  async turn(state) {
    // "Off" needs no version, so it always works.
    const change = state === "on" ? { state, version: this.switchVersion } : { state };
    const now = await readReply(await this.#send("PUT", `/v1/devices/${this.id}/switch`, change));
    this.isOn = now.state === "on";
    this.switchVersion = now.version;
  }

  async upload(events) {
    const reply = await this.#send("POST", "/v1/events:batch", { events });
    if (reply.status !== 422) return (await readReply(reply)).results;
    // 422 with results means that every event was refused, each for its own reason.
    const content = await reply.json();
    if (content.results) return content.results;
    throw new Problem(422, content.code, content.message, false);
  }
}
