// The owner's page: start a check, follow it, read the report or the draft, say yes or no.

import { issue } from "./issue.js";
import { el } from "./motion.js";
import { verdict } from "./parts.js";
import { sentence } from "./repo.js";
import { plural } from "./words.js";

const $ = selector => document.querySelector(selector);
const STATES = { draft: "waiting for your answer", posted: "posted", no: "you said no", same: "same as last time", old: "replaced by a newer check", nothing: "nothing to report" };
const form = $(".owner-form"), button = form.querySelector("button"), problem = $(".owner-problem"), log = $(".owner-log");

async function send(url, body) {
  const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });
  const answer = await response.json();
  if (!response.ok) throw new Error(answer.detail ?? "That didn't work.");
  return answer;
}

/** Follow a check while it runs. */
function follow(id) {
  $(".owner-now").hidden = false;
  $(".owner-draft").hidden = button.disabled = true;
  log.replaceChildren();
  const source = new EventSource(`/api/live/${id}`);
  const finish = why => { source.close(); button.disabled = false; problem.textContent = why ?? ""; refresh(); };
  source.onmessage = e => {
    const event = JSON.parse(e.data), text = sentence(event);
    if (!text) return;
    log.append(el("li", {}, el("time", {}, `${event.t.toFixed(1)} s`), el("span", {}, text)));
    log.scrollTo({ top: log.scrollHeight });
  };
  source.addEventListener("end", e => finish(JSON.parse(e.data).error));
  source.onerror = () => finish("The connection was lost. Reload the page to see where it got to.");
}

function showDraft(check) {
  $(".owner-draft").hidden = !check;
  if (!check) return;
  const where = $(".owner-where");
  where.textContent = check.repo;
  where.href = `https://github.com/${check.repo}`;
  $(".owner-paper").replaceChildren(issue(check.issue));
  for (const word of ["yes", "no"]) $(`.owner-${word}`).onclick = async () => {
    document.querySelectorAll(".owner-draft button").forEach(b => { b.disabled = true; });
    try { await send(`/api/answer/${check.id}/${word}`); problem.textContent = ""; }
    catch (error) { problem.textContent = error.message; }
    document.querySelectorAll(".owner-draft button").forEach(b => { b.disabled = false; });
    refresh();
  };
}

/** The report on one model from a pasted link. */
function showReport(check) {
  $(".owner-report").hidden = !check;
  if (check) $(".owner-sheet").replaceChildren(issue(check.paper, "The report"));
}

async function refresh() {
  const state = await (await fetch("/api/state")).json();
  if (!form.repo.value) form.repo.value = state.repo;
  $(".owner-connector").textContent = state.connector ? "The GitHub connector is ready. The key stays with Fly, this agent never sees it."
    : "There is no GitHub connector here. Public repos can still be read, but nothing can be posted.";
  showDraft(state.checks.find(c => c.state === "draft"));
  showReport(state.checks[0]?.paper ? state.checks[0] : null);
  $(".owner-past").hidden = !state.checks.length;
  $(".owner-list").replaceChildren(...state.checks.map(c => el("li", {},
    el("time", {}, c.at.slice(0, 16)), el("b", {}, c.repo),
    el("span", {}, c.tested.map(m => el("span", { class: "past-model" }, m.repo, " ", verdict(m.verdict), m.copy && " ", m.copy && el("a", { href: `/api/fixed/${m.test}` }, "Download the fixed copy"))), c.engines.map(e => el("span", { class: "past-model" }, `${e.engine} ${e.version}: ${plural(e.problems, "known problem")}`))),
    c.url ? el("a", { href: c.url }, "Read the issue") : c.paper ? el("button", { class: "link", type: "button", onclick: () => { showReport(c); $(".owner-report").scrollIntoView({ behavior: "smooth" }); } }, "Read the report")
      : el("span", { class: "aside" }, STATES[c.state] ?? c.state))));
  return state;
}

form.addEventListener("submit", async e => {
  e.preventDefault();
  problem.textContent = "";
  try { follow((await send("/api/check", { repo: form.repo.value })).id); }
  catch (error) { problem.textContent = error.message; }
});
refresh().then(state => { if (state.running && state.busy?.startsWith("check of")) follow(state.running); });
