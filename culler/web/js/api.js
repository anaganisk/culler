// Every request to Culler, and the only place that sends the launch token.

const meta = (name) => document.querySelector(`meta[name="${name}"]`).content;
const token = meta("culler-token");
const run = meta("culler-run"); // which run of Culler this page is from

/** ms: how long to wait for an answer that comes at once, unless something is wrong. */
export const LIMIT = 10_000;
const LOOK_AGAIN = 1000; // ms

const GONE = "Culler isn't running. Start it again, then reload this page.";
export const NO_ANSWER = "Culler didn't answer. Try again.";
const OLD_PAGE = "This page is from an earlier run of Culler. Reload it."; // as the server says it
export const UNEXPECTED = "Something went wrong in Culler. Try again."; // as the server says it

/** Why a request came to nothing. `message` is for the user. Without an answer, `status` is 0. */
export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

let lost = null;
let tellLost = () => {};

/** Whether this page is of no more use: Culler is gone, or another run of it has started. */
export function pageIsLost() {
  return lost !== null;
}

/** `handler` gets the ApiError, once, when this page is lost. It shows the full-page notice. */
export function onLost(handler) {
  tellLost = handler;
}

function lose(error) {
  if (!lost) {
    lost = error;
    tellLost(error);
  }
  return error;
}

/**
 * These resolve to the answer's JSON, or throw an ApiError. With a `limit` in ms, reading gives
 * up after that. A change has none, as Culler may still be at it when the page gives up, unless
 * it is answered at once, such as a request that starts a job.
 */
export const get = (path, limit) => ask("GET", path, { limit });
export const post = (path, body, limit) => ask("POST", path, { body, limit });
export const put = (path, body) => ask("PUT", path, { body });
export const del = (path) => ask("DELETE", path, {});

async function ask(method, path, { body, limit }) {
  if (lost) throw lost;
  let response;
  let text;
  try {
    ({ response, text } = await send(method, path, { body, limit }));
  } catch (error) {
    // Look before the whole page goes: the computer may just have changed networks. Something
    // that took the request and is slow isn't gone either.
    const found = error.name === "AbortError" ? {} : await lookTwice();
    if (!found) throw lose(new ApiError(0, "gone", GONE));
    checkRun(found);
    throw new ApiError(0, "no_answer", NO_ANSWER);
  }
  const answer = parse(text);
  checkRun(answer);
  if (response.ok && answer !== undefined) return answer;
  const { code, message } = answer?.error ?? {};
  if (!code || !message) throw new ApiError(response.status, "unexpected", UNEXPECTED);
  const error = new ApiError(response.status, code, message);
  throw code === "old_page" ? lose(error) : error;
}

/** Only the answers that tell of the running job name the run. */
function checkRun(answer) {
  if (answer?.run === undefined || answer.run === run) return;
  throw lose(new ApiError(403, "old_page", OLD_PAGE));
}

/** The answer and all of its text: unread, an answer keeps its connection open. */
async function send(method, path, { body, limit } = {}) {
  const headers = method === "GET" ? {} : { "X-Culler-Token": token };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timer = limit && setTimeout(() => controller.abort(), limit);
  try {
    const response = await fetch(path, {
      method,
      headers,
      body: JSON.stringify(body),
      mode: "same-origin", // with `redirect`: never to another address, so the token stays here
      redirect: "error",
      signal: controller.signal,
    });
    return { response, text: await response.text() };
  } finally {
    clearTimeout(timer);
  }
}

function parse(text) {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

/** Whether a Culler answers at this address, this run or another. */
export async function isRunning() {
  return (await look()) !== null;
}

/** What the Culler at this address says of itself, or null if none answers. */
async function look() {
  try {
    const { response, text } = await send("GET", "/api/status", { limit: LIMIT });
    return response.ok ? (parse(text) ?? {}) : null;
  } catch {
    return null;
  }
}

let looking = null;

/** The same, with a second look a moment later. One for all requests that fail together. */
function lookTwice() {
  looking ??= (async () => {
    const found = await look();
    if (found) return found;
    await new Promise((done) => {
      setTimeout(done, LOOK_AGAIN);
    });
    return look();
  })().finally(() => {
    looking = null;
  });
  return looking;
}
