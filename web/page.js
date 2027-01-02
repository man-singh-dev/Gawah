// Small helpers that both halves of the page use.
import { Problem } from "./api.js";

export const $ = (id) => document.getElementById(id);

let whenSignedOut = () => {};
export function onSignedOut(action) {
  whenSignedOut = action;
}

let afterErase = async () => {};
export function onErased(action) {
  afterErase = action;
}
// Erased words must also leave the page, wherever they are shown.
export const erased = (everything) => afterErase(everything);

export function element(tag, className, text) {
  const made = document.createElement(tag);
  if (className) made.className = className;
  // textContent, never innerHTML: these can be anybody's words.
  if (text !== undefined) made.textContent = text;
  return made;
}

// Runs one action at a time per button, and shows what is happening while we wait.
export async function whileBusy(button, label, problemPlace, action) {
  if (button.getAttribute("aria-disabled") === "true") return;
  const shown = button.querySelector(".label") ?? button;
  const before = shown.textContent;
  button.setAttribute("aria-disabled", "true");
  shown.textContent = label;
  $(problemPlace).textContent = "";
  try {
    await action();
  } catch (problem) {
    if (!(problem instanceof Problem)) throw problem;
    if (problem.code === "NOT_SIGNED_IN") whenSignedOut();
    else $(problemPlace).textContent = problem.message;
  } finally {
    button.removeAttribute("aria-disabled");
    shown.textContent = before;
  }
}

const pad = (number, length = 2) => String(Math.trunc(number)).padStart(length, "0");

// The server needs the offset from UTC, to know which day it was for the owner.
export function withOffset(date) {
  const offset = -date.getTimezoneOffset();
  const day = [date.getFullYear(), pad(date.getMonth() + 1), pad(date.getDate())].join("-");
  // With milliseconds. Words said just after switching on would otherwise look older than the switch.
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}.${pad(date.getMilliseconds(), 3)}`;
  return `${day}T${time}${offset < 0 ? "-" : "+"}${pad(Math.abs(offset) / 60)}:${pad(Math.abs(offset) % 60)}`;
}

// The day and time where the owner was, not where this browser is now. So we cut them
// out of the text instead of letting the browser convert them.
export const dayOf = (time) => time.slice(0, 10);
export const clockOf = (time) => time.slice(11, 16);
export function showDay(day, weekday = "short", month = "short") {
  const options = { weekday, day: "numeric", month, year: "numeric", timeZone: "UTC" };
  return new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", options).replace(",", "");
}
