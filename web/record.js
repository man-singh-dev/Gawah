// The owner's record: the transcript, questions, and answers beside their witnesses.
import { call } from "./api.js";
import { $, clockOf, dayOf, element, showDay, whileBusy, withOffset } from "./page.js";

let events = []; // Newest first, as the server sends them.
let olderThan = null; // Where the next page starts. Null means we have everything.

// --- Transcript

function showTranscript() {
  const days = Map.groupBy(events, (event) => dayOf(event.capturedAt));
  $("days").replaceChildren(
    ...[...days].sort(([a], [b]) => b.localeCompare(a)).map(([day, said]) => {
      const section = element("section");
      const lines = element("ol", "transcript");
      // Within a day we read from morning to evening.
      for (const event of said.toReversed()) {
        const line = element("li");
        line.id = `event-${event.eventId}`;
        line.tabIndex = -1; // So a citation can move the keyboard focus here.
        line.append(element("time", "", clockOf(event.capturedAt)), element("p", "words", event.text));
        lines.append(line);
      }
      section.append(element("h3", "", showDay(day, "long", "long")), lines);
      return section;
    }),
  );
  $("nothing-said").hidden = events.length > 0;
  $("older").hidden = olderThan === null;
}

async function loadOlder() {
  const page = await call("GET", `/v1/events?before=${olderThan}`);
  events.push(...page.events);
  olderThan = page.before;
}

export async function loadTranscript() {
  const page = await call("GET", "/v1/events");
  events = page.events;
  olderThan = page.before;
  showTranscript();
}

$("older").addEventListener("click", (event) =>
  whileBusy(event.currentTarget, "Loading…", "record-problem", async () => {
    await loadOlder();
    showTranscript();
  }),
);

async function lightUp(citation) {
  const said = Date.parse(citation.capturedAt);
  const isLoaded = () => events.some((event) => event.eventId === citation.eventId);
  while (!isLoaded() && olderThan && Date.parse(events.at(-1).capturedAt) >= said) await loadOlder();
  showTranscript(); // Also clears the line that was lit before.
  const line = $(`event-${citation.eventId}`);
  if (!line) {
    $("record-problem").textContent = "This line is no longer in the transcript.";
    return;
  }
  const words = line.querySelector(".words");
  const text = words.textContent;
  const start = text.indexOf(citation.quote);
  const end = start + citation.quote.length;
  words.replaceChildren(text.slice(0, start), element("mark", "", citation.quote), text.slice(end));
  line.classList.add("lit");
  line.focus({ preventScroll: true });
  line.scrollIntoView({ block: "center" });
}

// --- Answers

// A, B, … Z, AA, AB, like exhibits in court.
function exhibitName(place) {
  const last = String.fromCharCode(65 + (place % 26));
  return place < 26 ? last : exhibitName(Math.floor(place / 26) - 1) + last;
}

function exhibitButton(citation, name, text) {
  const button = element("button", "exhibit", text);
  button.type = "button";
  button.setAttribute("aria-label", `Exhibit ${name}: show this line in the transcript`);
  button.addEventListener("click", () => whileBusy(button, text, "record-problem", () => lightUp(citation)));
  return button;
}

// One line of the answer. The quote inside it gets the typewriter face, like all the owner's words.
function answerLine(text, citations) {
  const line = element("li");
  const quote = `"${citations[0].quote}"`;
  const start = text.indexOf(quote);
  line.append(text.slice(0, start), element("q", "words", citations[0].quote), text.slice(start + quote.length), " ");
  for (const citation of citations) line.append(exhibitButton(citation, citation.name, citation.name));
  return line;
}

function witnessCard(citation) {
  const card = element("li");
  const when = `${showDay(dayOf(citation.capturedAt))}, ${clockOf(citation.capturedAt)}`;
  card.append(exhibitButton(citation, citation.name, `Exhibit ${citation.name}`), element("p", "help", when), element("p", "words", citation.quote));
  return card;
}

function showAnswer(reply) {
  const citations = reply.citations.map((citation, place) => ({ ...citation, name: exhibitName(place) }));
  const byMemory = [...Map.groupBy(citations, (citation) => citation.memoryId).values()];
  const lines = reply.answer.split("\n");
  $("asked").textContent = reply.question;
  // The server writes one line per memory, in the same order as the citations.
  $("answer-lines").replaceChildren(
    ...lines.map((text, place) => (byMemory[place] ? answerLine(text, byMemory[place]) : element("li", "", text))),
  );
  $("witnesses").replaceChildren(...citations.map(witnessCard));
  $("witness-side").hidden = citations.length === 0;
  const notes = [];
  if (reply.interpretedRange) {
    const { from, to } = reply.interpretedRange;
    notes.push(`I looked at ${from === to ? showDay(from) : `${showDay(from)} to ${showDay(to)}`}.`);
  }
  if (reply.moreFound) notes.push("More memories match. These are the newest 20.");
  if (reply.mayBeIncomplete) notes.push("Some recent words are still being read. Ask again in a moment.");
  $("answer-notes").textContent = notes.join(" ");
  $("answer").hidden = false;
}

$("ask").addEventListener("submit", (event) => {
  event.preventDefault();
  whileBusy(event.submitter, "Looking for witnesses…", "record-problem", async () => {
    const reply = await call("POST", "/v1/questions", { text: $("question").value, askedAt: withOffset(new Date()) });
    showAnswer(reply);
    $("answer").focus({ preventScroll: true });
  });
});

export function clearRecord() {
  events = [];
  olderThan = null;
  showTranscript();
  $("answer").hidden = true;
  $("question").value = "";
  for (const id of ["asked", "answer-notes", "record-problem"]) $(id).textContent = "";
  for (const id of ["answer-lines", "witnesses"]) $(id).replaceChildren();
}
