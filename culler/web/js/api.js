// Every request to Culler, and the only place that sends the launch token.

const token = document.querySelector('meta[name="culler-token"]').content;

const GONE = "Culler isn't running. Start it again, then reload this page.";
const NO_ANSWER = "Culler didn't answer. Try again.";
const UNEXPECTED = "Something went wrong in Culler. Try again."; // as the server says it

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

/** These resolve to the answer's JSON, or throw an ApiError. */
export const get = (path) => ask("GET", path);
export const post = (path, body) => ask("POST", path, body);
export const put = (path, body) => ask("PUT", path, body);

async function ask(method, path, body) {
  if (lost) throw lost;
  const headers = method === "GET" ? {} : { "X-Culler-Token": token };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const request = { method, headers, body: JSON.stringify(body) };
  let response;
  let text;
  try {
    // Never to another address, so that the token stays here.
    response = await fetch(path, { ...request, mode: "same-origin", redirect: "error" });
    text = await response.text(); // always: unread, an answer keeps its connection open
  } catch {
    // Look again before the whole page goes: the computer may just have changed networks.
    if (await isRunning()) throw new ApiError(0, "no_answer", NO_ANSWER);
    throw lose(new ApiError(0, "gone", GONE));
  }
  const answer = parse(text);
  if (response.ok && answer !== undefined) return answer;
  const { code, message } = answer?.error ?? {};
  if (!code || !message) throw new ApiError(response.status, "unexpected", UNEXPECTED);
  const error = new ApiError(response.status, code, message);
  throw code === "old_page" ? lose(error) : error;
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
  try {
    const response = await fetch("/api/status");
    await response.text();
    return response.ok;
  } catch {
    return false;
  }
}
