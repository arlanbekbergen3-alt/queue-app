function plural(count, one, few, many) {
  const n = Math.abs(Math.trunc(count));
  const last = n % 10;
  const tail = n % 100;
  if (last === 1 && tail !== 11) return one;
  if (last >= 2 && last <= 4 && (tail < 12 || tail > 14)) return few;
  return many;
}

function sessionName(title, group) {
  if (!group || title.toLowerCase().includes(group.toLowerCase())) return title;
  return title + " · " + group;
}

function bankNote(assignment) {
  if (!assignment || assignment.question_count >= assignment.questions_per_submission) return "";
  return "В банке " + counted(assignment.question_count, "вопрос", "вопроса", "вопросов") +
    ", а на сдачу нужно " + assignment.questions_per_submission + ": каждый студент получит " +
    assignment.question_count + ". Добавьте вопросы в банк.";
}

function counted(count, one, few, many) {
  return count + " " + plural(count, one, few, many);
}

function pointsLabel(count) {
  return counted(count, "балл", "балла", "баллов");
}

// Idempotency-Key for an action: a repeat with the same key gets the saved result.
function requestKey() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}
// One key per submission for "complete": a second press after a lost answer is a repeat.
const completeKeys = new Map();
function completeKey(submissionId) {
  if (!completeKeys.has(submissionId)) completeKeys.set(submissionId, requestKey());
  return completeKeys.get(submissionId);
}

// Retry for 429/503 with Retry-After, shared by the pages without their own copy
// (/protocol, /students, /spaces, /practice). Same rules as / and /teacher: only GET
// or a request rejected before its handler ran (rate_limited, overloaded) is repeated,
// at most RETRY_ATTEMPTS times, and only when the wait is short.
const RETRY_ATTEMPTS = 4;
const RETRY_NOW_MAX_S = 15;
const RETRY_LIMIT_MAX_S = 65;
const NEVER_RETRY = new Set(["login_locked", "presence_locked"]);

function retryDelaySeconds(response, code) {
  if (NEVER_RETRY.has(code)) return null;
  const header = Number(response.headers.get("Retry-After"));
  const wait = Number.isFinite(header) && header > 0 ? header : 2;
  const longest = response.status === 429 ? RETRY_LIMIT_MAX_S : RETRY_NOW_MAX_S;
  return wait > longest ? null : wait + Math.random() * 1.5;
}

function retryNote() {
  let note = document.getElementById("retry-note");
  if (!note) {
    note = document.createElement("div");
    note.id = "retry-note";
    note.className = "alert warn hidden";
    note.setAttribute("role", "status");
    note.style.cssText = "position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:1000;padding:10px 16px;font-weight:600;box-shadow:0 2px 8px rgba(0,0,0,.2)";
    document.body.append(note);
  }
  return note;
}

async function waitWithNote(seconds) {
  const note = retryNote();
  const until = Date.now() + seconds * 1000;
  for (;;) {
    const left = Math.ceil((until - Date.now()) / 1000);
    if (left <= 0) break;
    note.textContent = "Сервер занят, повторяем через " + left + " с…";
    note.classList.remove("hidden");
    await new Promise((resolve) => setTimeout(resolve, Math.min(1000, Math.max(50, until - Date.now()))));
  }
  note.classList.add("hidden");
}

// fetch() that waits out short 429/503 answers. Network errors are thrown as fetch throws them.
async function fetchRetrying(url, init = {}) {
  const method = (init.method || "GET").toUpperCase();
  for (let attempt = 1; ; attempt++) {
    const response = await fetch(url, init);
    if (response.ok || (response.status !== 429 && response.status !== 503) || attempt >= RETRY_ATTEMPTS) {
      return response;
    }
    let code;
    try { code = (await response.clone().json())?.code; } catch {}
    const safe = method === "GET" || code === "rate_limited" || code === "overloaded";
    const seconds = safe ? retryDelaySeconds(response, code) : null;
    if (seconds === null) return response;
    await waitWithNote(seconds);
  }
}

function retryHint(response) {
  const wait = Number(response.headers.get("Retry-After"));
  if ((response.status !== 429 && response.status !== 503) || !(wait > 0)) return "";
  return " (через " + (wait > 90 ? Math.ceil(wait / 60) + " мин" : wait + " с") + ")";
}
