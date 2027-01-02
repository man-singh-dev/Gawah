import { Problem, call, setToken } from "./api.js";
import { Wearable } from "./wearable.js";

const EVENTS_PER_BATCH = 200;
const RESULTS = {
  stored: "Stored.",
  duplicate: "Already stored. Nothing was added twice.",
  conflict: "Refused. This event was sent before with other words, and the first version stays.",
  erased: "Refused. You erased this event.",
  DEVICE_SWITCH_OFF: "Refused. The switch is off.",
  CAPTURED_WHILE_OFF: "Refused. The switch was off when this was said.",
  CAPTURED_BEFORE_ERASE: "Refused. This was said before you erased everything.",
  TIME_OUT_OF_RANGE: "Refused. This time is in the future, or too long ago.",
  PAYLOAD_TOO_LARGE: "Refused. This line is too long. Split it into shorter ones.",
};

const $ = (id) => document.getElementById(id);
let wearable = null;
let sentLines = []; // What this page sent, oldest first, with the result of each line.
let nextSequence = 0;

function element(tag, className, text) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  // textContent, never innerHTML: these can be anybody's words.
  if (text !== undefined) made.textContent = text;
  return made;
}

// Runs one action at a time per button, and shows what is happening while we wait.
async function whileBusy(button, label, problemPlace, action) {
  if (button.getAttribute("aria-disabled") === "true") return;
  const shown = button.id === "switch" ? $("switch-state") : button;
  const before = shown.textContent;
  button.setAttribute("aria-disabled", "true");
  shown.textContent = label;
  $(problemPlace).textContent = "";
  try {
    await action();
  } catch (problem) {
    if (!(problem instanceof Problem)) throw problem;
    if (problem.code === "NOT_SIGNED_IN") signOut("You were signed out. Log in again.");
    else $(problemPlace).textContent = problem.message;
  } finally {
    button.removeAttribute("aria-disabled");
    shown.textContent = before;
    showWearable();
  }
}

// --- Account

function signOut(message) {
  setToken(null);
  wearable = null;
  sentLines = [];
  showSentLines();
  for (const id of ["signed-in", "account"]) $(id).hidden = true;
  $("signed-out").hidden = false;
  $("password").value = "";
  $("notice").textContent = message;
  $("email").focus();
}

$("sign-in").addEventListener("submit", (event) => {
  event.preventDefault();
  const button = event.submitter;
  whileBusy(button, "Checking…", "sign-in-problem", async () => {
    const email = $("email").value;
    const session = await call("POST", `/v1/${button.value}`, { email, password: $("password").value });
    setToken(session.token);
    $("password").value = "";
    $("signed-in-as").textContent = email;
    $("signed-out").hidden = true;
    for (const id of ["signed-in", "account"]) $(id).hidden = false;
    $("notice").textContent = "";
    await showDevices();
  });
});

$("log-out").addEventListener("click", (event) =>
  whileBusy(event.currentTarget, "Logging out…", "wearable-problem", async () => {
    await call("POST", "/v1/logout");
    signOut("You are logged out.");
  }),
);

// --- Wearable

const deviceName = (id) => `Wearable ${id.slice(0, 8)}`;

async function showDevices() {
  const { devices } = await call("GET", "/v1/devices");
  $("devices").replaceChildren(
    ...devices.filter((device) => !device.revokedAt).map((device) => {
      const row = element("li");
      const button = element("button", "plain", "Connect");
      button.setAttribute("aria-label", `Connect ${deviceName(device.deviceId)}`);
      button.addEventListener("click", () =>
        whileBusy(button, "Connecting…", "wearable-problem", async () => {
          // We cannot read the old secret back, so the wearable gets a new one.
          const { secret } = await call("POST", `/v1/devices/${device.deviceId}/secret`);
          await connect(device.deviceId, secret, device.state === "on", device.switchVersion);
        }),
      );
      row.append(element("span", "", `${deviceName(device.deviceId)}, ${device.state}`), button);
      return row;
    }),
  );
}

async function connect(id, secret, isOn, switchVersion) {
  wearable = await Wearable.connect(id, secret, isOn, switchVersion);
  nextSequence = Date.now(); // Higher than before a reload.
  showWearable();
  $("switch").focus();
}

function showWearable() {
  $("no-wearable").hidden = wearable !== null;
  $("has-wearable").hidden = wearable === null;
  if (!wearable) return;
  $("switch").setAttribute("aria-checked", String(wearable.isOn));
  $("switch-state").textContent = wearable.isOn ? "On. Chronis is recording." : "Off. Chronis cannot record.";
  $("device-name").textContent = deviceName(wearable.id);
}

$("register").addEventListener("click", (event) =>
  whileBusy(event.currentTarget, "Creating device…", "wearable-problem", async () => {
    const made = await call("POST", "/v1/devices");
    await connect(made.deviceId, made.secret, false, made.switchVersion);
  }),
);

$("switch").addEventListener("click", (event) => {
  const wanted = wearable.isOn ? "off" : "on";
  whileBusy(event.currentTarget, `Turning ${wanted}…`, "wearable-problem", async () => {
    try {
      await wearable.turn(wanted);
    } catch (problem) {
      // The request may have arrived although we got no answer, so ask for the real state.
      const { devices } = await call("GET", "/v1/devices");
      const real = devices.find((device) => device.deviceId === wearable.id);
      if (real) {
        wearable.isOn = real.state === "on";
        wearable.switchVersion = real.switchVersion;
      }
      if (real?.state !== wanted) throw problem;
    }
    $("notice").textContent = `The server confirmed it: the switch is ${wanted}.`;
  });
});

// --- Sending

// The server needs the offset from UTC, to know which day it was for the owner.
function withOffset(date) {
  const pad = (number) => String(Math.trunc(number)).padStart(2, "0");
  const offset = -date.getTimezoneOffset();
  const day = [date.getFullYear(), pad(date.getMonth() + 1), pad(date.getDate())].join("-");
  const time = [pad(date.getHours()), pad(date.getMinutes()), pad(date.getSeconds())].join(":");
  // With milliseconds. Words said just after switching on would otherwise look older than the switch.
  const millis = String(date.getMilliseconds()).padStart(3, "0");
  return `${day}T${time}.${millis}${offset < 0 ? "-" : "+"}${pad(Math.abs(offset) / 60)}:${pad(Math.abs(offset) % 60)}`;
}

function showSentLines() {
  $("nothing-sent").hidden = sentLines.length > 0;
  $("sent-lines").replaceChildren(
    ...sentLines.map(({ event, result, failed }) => {
      const line = element("li");
      const time = element("time", "", new Date(event.capturedAt).toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }));
      time.dateTime = event.capturedAt;
      const what = element("div", result.startsWith("Refused") ? "refused" : "");
      what.append(element("p", "words", event.text), element("p", "result", failed ? `Not confirmed. ${result}` : result));
      line.append(time, what);
      return line;
    }),
  );
  $("resend").hidden = !sentLines.some((line) => line.failed);
}

async function upload(lines) {
  for (let start = 0; start < lines.length; start += EVENTS_PER_BATCH) {
    const batch = lines.slice(start, start + EVENTS_PER_BATCH);
    $("notice").textContent = `Sending ${start + batch.length} of ${lines.length}…`;
    try {
      const results = await wearable.upload(batch.map((line) => line.event));
      batch.forEach((line, place) => {
        const { status, code } = results[place];
        line.failed = false;
        line.result = RESULTS[code ?? status] ?? `Refused. ${code}`;
      });
    } catch (problem) {
      for (const line of batch) {
        // The same event ID is used again, so sending twice can never store it twice.
        line.failed = problem.code !== "DEVICE_SWITCH_OFF";
        line.result = RESULTS[problem.code] ?? problem.message;
      }
    }
    showSentLines();
  }
  const stored = lines.filter((line) => line.result === RESULTS.stored).length;
  $("notice").textContent = `${stored} of ${lines.length} stored.`;
}

$("speak").addEventListener("submit", (event) => {
  event.preventDefault();
  const saidAt = $("said-at").value ? new Date($("said-at").value) : new Date();
  const lines = $("words").value.split("\n").map((line) => line.trim()).filter(Boolean).map((words) => ({
    event: { eventId: crypto.randomUUID(), sequence: nextSequence++, capturedAt: withOffset(saidAt), text: words },
    result: "Sending…",
    failed: false,
  }));
  if (lines.length === 0) return;
  whileBusy(event.submitter, "Sending…", "wearable-problem", async () => {
    sentLines.push(...lines);
    showSentLines();
    $("words").value = "";
    await upload(lines);
  });
});

$("resend").addEventListener("click", (event) =>
  whileBusy(event.currentTarget, "Sending…", "wearable-problem", () => upload(sentLines.filter((line) => line.failed))),
);
