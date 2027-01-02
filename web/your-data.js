// What owners can do with their record: export it, erase it, and see the receipts.
import { Problem, call, download } from "./api.js";
import { $, clockOf, dayOf, element, erased, showDay, whileBusy, withOffset } from "./page.js";

const LONGEST_WAIT = 10_000;
const pause = (time) => new Promise((done) => setTimeout(done, time));
// Times from the server are in UTC. Show them on this browser's clock.
const showTime = (time) => {
  const here = withOffset(new Date(time));
  return `${showDay(dayOf(here))}, ${clockOf(here)}`;
};
const count = (number, one, many = `${one}s`) => `${number} ${number === 1 ? one : many}`;

// --- Export

let exportId = null;

function showExport(text, isReady = false) {
  $("export-state").textContent = text;
  $("download").hidden = !isReady;
}

// Asks until the export is finished. Waits a little longer each time.
async function followExport() {
  const followed = exportId;
  for (let wait = 500; followed && followed === exportId; wait = Math.min(wait * 2, LONGEST_WAIT)) {
    let found;
    try {
      found = await call("GET", `/v1/exports/${followed}`);
    } catch (problem) {
      if (problem.code !== "NOT_FOUND") throw problem;
      exportId = null;
      showExport("That export is gone. It expired, or it contained words you erased.");
      return;
    }
    if (found.status === "READY") {
      showExport(`Ready. You can download it until ${showTime(found.expiresAt)}.`, true);
      return;
    }
    if (found.status === "FAILED") {
      exportId = null;
      showExport("The export could not be written. Start it again.");
      return;
    }
    showExport(found.status === "QUEUED" ? "Waiting to start…" : "Being written…");
    await pause(wait);
  }
}

$("start-export").addEventListener("click", (event) =>
  whileBusy(event.currentTarget, "Exporting…", "data-problem", async () => {
    exportId = (await call("POST", "/v1/exports")).exportId;
    await followExport();
  }),
);

$("download").addEventListener("click", (event) =>
  whileBusy(event.currentTarget, "Downloading…", "data-problem", async () => {
    // A plain link cannot send the login token, so we fetch the file and hand it over.
    const link = element("a");
    link.href = URL.createObjectURL(await download(`/v1/exports/${exportId}/file`));
    link.download = "gawah-export.zip";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
  }),
);

// --- Receipts

async function showReceipts() {
  const { receipts } = await call("GET", "/v1/audit");
  $("no-receipts").hidden = receipts.length > 0;
  $("receipts").replaceChildren(
    ...receipts.map((receipt) => {
      const row = element("li");
      const removed = [
        count(receipt.events, "event"),
        count(receipt.memories, "memory", "memories"),
        count(receipt.answers, "answer"),
        count(receipt.devices, "device"),
      ];
      row.append(element("p", "", `${showTime(receipt.erasedAt)}: ${removed.join(", ")}`), element("p", "hash", receipt.hash));
      return row;
    }),
  );
}

// --- Erase everything

let requestId = null; // Kept until the erase is confirmed, so trying again never starts a second one.

// We got no answer. The request may still have arrived, so ask about that same request.
async function checkErase(problem) {
  for (let wait = 1000; wait <= 2 * LONGEST_WAIT; wait *= 2) {
    $("erase-problem").textContent = "Not confirmed yet. Checking the same request…";
    await pause(wait);
    try {
      const found = await call("GET", `/v1/erasures/${requestId}`);
      if (found.status === "DONE") return found;
    } catch (stillWrong) {
      if (stillWrong.code === "NOT_FOUND") throw problem; // It never arrived.
      if (!stillWrong.retryable) throw stillWrong;
    }
  }
  throw new Problem(0, "NOT_CONFIRMED", "Not confirmed yet. Press the button again to check the same request.", true);
}

$("erase-all").addEventListener("submit", (event) => {
  event.preventDefault();
  whileBusy(event.submitter, "Erasing…", "erase-problem", async () => {
    requestId ??= crypto.randomUUID();
    const wanted = { requestId, password: $("erase-password").value };
    const done = await call("POST", "/v1/erasures", wanted).catch((problem) => {
      if (problem.retryable) return checkErase(problem);
      throw problem;
    });
    requestId = null;
    $("erase-all").reset();
    $("erase-problem").textContent = "";
    await erased(true);
    $("notice").textContent = `Everything was erased: ${count(done.receipt.events, "event")} and all that came from them.`;
    window.scrollTo({ top: 0 });
  });
});

// Called after signing in and after every erase, because both can change all of this.
export async function loadYourData() {
  await showReceipts();
  // While an export is being written, the button is already following it.
  if (!$("start-export").hasAttribute("aria-disabled")) await followExport();
}

export function clearYourData() {
  exportId = null;
  requestId = null;
  showExport("");
  $("receipts").replaceChildren();
  $("erase-all").reset();
  for (const id of ["data-problem", "erase-problem"]) $(id).textContent = "";
}
