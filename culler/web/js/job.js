// The running job. However many screens watch it, one timer asks for it.

import { get, LIMIT, pageIsLost, post } from "./api.js";

const EVERY = 500; // ms, while a job runs and the tab is visible; otherwise it isn't asked for
const AT_MOST = 8000; // ms, between tries while they keep failing

const ENDED = ["done", "failed"]; // a removal job can't be stopped
const watchers = new Set(); // {onChange, seen, waiting}: `waiting`, runJob's own, keeps asking
let timer = 0;
let asking = false;
let askAgain = false;
let failures = 0; // in a row

/**
 * Calls `onChange` with the job, now and each time it changes: the running one, else the last
 * one that ended, or null if there was none yet. Returns a function that stops that.
 * A screen isn't told when asking fails: it keeps what it has, and hears the next answer. The
 * tries go on, further apart each time. If Culler is gone, the full-page notice comes.
 */
export function watchJob(onChange) {
  const watcher = { onChange, seen: undefined };
  watchers.add(watcher);
  ask();
  return () => {
    watchers.delete(watcher);
  };
}

/** Sends the request that starts a job, such as an update, and has the watchers follow it. */
export async function startJob(path, body) {
  try {
    return await post(path, body);
  } finally {
    ask(); // also after a refusal: another tab may have started one
  }
}

/**
 * H7: sends the request that starts a removal job (answered at once, with the job), and
 * resolves with that job, by its id, once it is done or has failed. Jobs that ended before it,
 * and it while it runs, are passed by. A refusal throws the ApiError, as `post` does.
 * Only the running or last job can be asked for. Ids only grow within a run of Culler (another
 * run loses the page), so a newer job means this one ended unseen: it resolves as
 * `{...started, state: "lost", result: null}`. A caller then closes its dialog without a toast
 * and loads again what it shows, which tells what happened.
 */
export async function runJob(path, body) {
  let started;
  try {
    started = await post(path, body, LIMIT);
  } catch (error) {
    ask(); // another tab may have started one
    throw error;
  }
  return new Promise((resolve) => {
    const waiter = {
      seen: undefined,
      waiting: true,
      onChange: (job) => {
        const lost = job !== null && job.id > started.id;
        if (!lost && (job?.id !== started.id || !ENDED.includes(job.state))) return;
        watchers.delete(waiter);
        resolve(lost ? { ...started, state: "lost", result: null } : job);
      },
    };
    watchers.add(waiter);
    ask();
  });
}

/** Asks the job to stop. It goes on until its state is "stopped". */
export function stopJob(id) {
  return startJob(`/api/job/${id}/stop`);
}

/** Asks now. While an answer is still to come, right after that one. */
async function ask() {
  clearTimeout(timer);
  if (asking) {
    askAgain = true;
    return;
  }
  if (document.hidden || watchers.size === 0) return;
  asking = true;
  askAgain = false;
  const audience = [...watchers]; // whoever joins later gets an answer that isn't older
  let goOn = true; // after a failure too
  try {
    const { job } = await get("/api/job", LIMIT);
    goOn = job !== null && ["running", "stopping"].includes(job.state);
    goOn ||= [...watchers].some((watcher) => watcher.waiting); // a job that hasn't been seen
    failures = 0;
    audience.forEach((watcher) => tell(watcher, job));
  } catch {
    if (pageIsLost()) return; // the notice is all there is now
    failures += 1;
  } finally {
    asking = false;
  }
  if (askAgain) ask();
  else if (goOn) timer = setTimeout(ask, pause());
}

/** 500 ms, also after the first failure; then twice as long after each one more. */
function pause() {
  return Math.min(EVERY * 2 ** Math.max(failures - 1, 0), AT_MOST);
}

function tell(watcher, job) {
  const now = JSON.stringify(job);
  if (!watchers.has(watcher) || watcher.seen === now) return;
  watcher.seen = now;
  try {
    watcher.onChange(job);
  } catch (error) {
    reportError(error); // a mistake in one screen; the others still hear of the job
  }
}

document.addEventListener("visibilitychange", ask); // hidden, it only stops the timer
