import { call, setToken } from "./api.js";
import { $, clockOf, dayOf, element, onErased, onSignedOut, showDay, whileBusy, withOffset } from "./page.js";
import { clearRecord, loadTranscript } from "./record.js";
import { Wearable } from "./wearable.js";
import { clearYourData, loadYourData } from "./your-data.js";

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

let wearable = null;
let sentLines = []; // What this page sent, oldest first, with the result of each line.
let nextSequence = 0;

// --- Account

function signOut(message) {
  setToken(null);
  wearable = null;
  sentLines = [];
  showSentLines();
  showWearable();
  clearRecord();
  clearYourData();
  for (const id of ["signed-in", "account"]) $(id).hidden = true;
  $("signed-out").hidden = false;
  $("password").value = "";
  $("notice").textContent = message;
  $("email").focus();
}

onSignedOut(() => signOut("You were signed out. Log in again."));

onErased(async (everything) => {
  sentLines = [];
  showSentLines();
  if (everything) {
    wearable = null;
    showWearable();
    clearRecord();
    await Promise.all([showDevices(), loadTranscript()]);
  }
  await loadYourData();
});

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
    await Promise.all([showDevices(), loadTranscript(), loadYourData()]);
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
  // showWearable last: whileBusy puts the old label back, and the state may have changed.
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
  }).then(showWearable);
});

// --- Sending

function showSentLines() {
  $("sent").hidden = sentLines.length === 0;
  $("sent-lines").replaceChildren(
    ...sentLines.map(({ event, result, failed }) => {
      const line = element("li");
      if (result.startsWith("Refused")) line.className = "refused";
      const when = `${showDay(dayOf(event.capturedAt))}, ${clockOf(event.capturedAt)}`;
      line.append(element("p", "help", when), element("p", "words", event.text), element("p", "result", failed ? `Not confirmed. ${result}` : result));
      return line;
    }),
  );
  $("sent-lines").scrollTop = $("sent-lines").scrollHeight; // The newest line is at the bottom.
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
  if (stored > 0) await loadTranscript();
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
