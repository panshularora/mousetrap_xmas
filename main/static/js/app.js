// Puts the page together. Each section starts on its own, so one that fails doesn't stop the others.

import { showProof, startHero } from "./hero.js";
import { showReach } from "./impact.js";
import { startLab } from "./lab.js";
import { startLens } from "./lens.js";
import { startLog } from "./log.js";
import { known, REPO } from "./repo.js";
import { startRooms } from "./rooms.js";
import { RUN } from "./scenes.js";
import { showScore } from "./score.js";
import { goLive, order, scrollToStage, Stage } from "./stage.js";
import { el, whenSeen } from "./motion.js";
import { showUses } from "./uses.js";
import { day, does, place as placeOf, ranOn, result, STEPS, tell, tone } from "./words.js";

const $ = selector => document.querySelector(selector);
const saved = {};
const get = url => saved[url] ??= fetch(url).then(r => { if (!r.ok) throw new Error(`${url} answered ${r.status}`); return r.json(); });

async function section(root, start) {
  try { await start(root); }
  catch (error) {
    console.error(error);
    root.append(el("p", { class: "sorry page" }, "This part didn't load. Reload the page to try again."));
  }
}

async function startStage(root) {
  const [about, runs] = await Promise.all([get("/api/about"), get("/api/runs")]);
  const place = root.querySelector(".stage"), problem = root.querySelector(".live-problem");
  const onFly = about.where === "sprite", stage = new Stage(place, { ...RUN, steps: STEPS, tell, result, does,
    place: (step, events, run) => placeOf(step, events, run.live && onFly),
    badge: run => run.live ? "Live. This is happening now." : run.pasted ? `Somebody tested this exact file before, on ${day(run.when)}. The real run took ${run.seconds} seconds.` : `Recorded ${day(run.when)} ${ranOn(run)}. The real run took ${run.seconds} seconds.` });
  const live = root.querySelector(".live-button"), choices = root.querySelector(".choices"), show = () => scrollToStage(place, choices);
  startLog(root.querySelector(".log"), stage);
  const LIVE = { "rigged-demo": "rigged", "clean-official": "official" };
  let chosen = runs[0].id;

  async function choose(id) {
    chosen = id;
    problem.textContent = "";
    choices.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.dataset.run === id));
    live.disabled = !about.live_models.includes(LIVE[id]);
    live.title = live.disabled ? "This one only has a recorded run here." : "";
    try {
      const run = await get(`/api/runs/${id}`);
      if (chosen === id) stage.open({ ...run, record: `/api/runs/${id}/full` });          // unless another one was picked meanwhile
    } catch { problem.textContent = "That run didn't load. Reload the page to try again."; }
  }
  choices.append(...runs.map(run => el("button", { type: "button", class: "choice", "data-run": run.id, "aria-pressed": "false", onclick: () => choose(run.id) },
    el("b", {}, run.title), el("span", {}, run.about), el("em", { class: tone(run.verdict) }, run.verdict))));

  live.addEventListener("click", async () => {
    live.disabled = true;
    problem.textContent = "";
    try { goLive(stage, await order(`/api/live/${LIVE[chosen]}`), { ...await get(`/api/runs/${chosen}`), onFly }); show(); }
    catch (error) { problem.textContent = error.message; }
    live.disabled = false;
  });

  // Any model from Hugging Face: a live run, or the saved one if somebody tested this exact file before. Any repo from GitHub: a list of its models.
  const form = root.querySelector(".paste"), send = form.querySelector("button"), answer = form.querySelector(".paste-answer"), uses = form.querySelector(".uses");
  const say = (text, busy = false) => { answer.textContent = text; answer.classList.toggle("busy", busy); };
  form.querySelectorAll("input, button").forEach(node => { node.disabled = !about.paste; });
  if (!about.paste) say("This works on the live page on Fly.io, where there is a sealed room for strange models.", true);
  form.addEventListener("submit", async e => {
    e.preventDefault();
    send.disabled = true;
    uses.hidden ||= e.submitter !== null;            // the list stays while somebody picks from it
    say(/github\.com/i.test(form.link.value) ? "Reading the repo…" : "Looking it up…", true);
    try {
      const found = await order("/api/paste", { link: form.link.value }), run = { ...found, pasted: true, onFly };
      if (found.uses) {
        say("");
        showUses(uses, found.uses, link => { form.link.value = link; form.requestSubmit(); });
        send.disabled = false;
        return;
      }
      const record = `/api/pasted/${found.known}`;
      if (found.known) stage.open({ ...run, ...await get(record), record }); else goLive(stage, found, run);
      say("");
      chosen = null;
      live.disabled = true;
      choices.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", false));
      scrollToStage(place);
    } catch (error) { say(error.message); }
    send.disabled = false;
  });

  // "Show me" buttons anywhere on the page jump to that step. Unless they name a run, it's the rigged one.
  for (const button of document.querySelectorAll("button[data-step]")) button.addEventListener("click", async () => {
    const wanted = button.dataset.run ?? "rigged-demo";
    if (chosen !== wanted || !stage.run || stage.run.live) await choose(wanted);
    stage.go(STEPS.findIndex(s => s.id === button.dataset.step), false);
    show();
  });
  // "Replay this test" in the repo check opens that model's own run up here.
  document.querySelector("#repo").addEventListener("click", async e => {
    const id = e.target.closest("button[data-test]")?.dataset.test;
    if (!id) return;
    chosen = null;
    live.disabled = true;
    choices.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", false));
    const record = `/api/repo/${id}`;
    stage.open({ ...await get(record), record });
    show();
  });
  for (const link of document.querySelectorAll(".to-stage")) link.addEventListener("click", e => { e.preventDefault(); show(); });
  whenSeen(place, () => { if (!stage.run) choose(chosen); }, .3);
}

async function startRepo(root) {
  const check = await get("/api/repo");
  if (!check) { root.hidden = true; return; }              // nothing checked yet, and nothing recorded
  const place = root.querySelector(".stage"), stage = new Stage(place, { ...REPO,
    badge: () => `Checked ${day(check.at)}. It took ${check.seconds} seconds${known(check.events) ? ", because no file was new" : ""}.` });
  whenSeen(place, () => stage.open(check), .3);
}

/** Mark the section being read in the menu. */
function followAlong(nav) {
  const links = new Map([...nav.querySelectorAll("a")].map(a => [document.querySelector(a.hash), a]));
  const watcher = new IntersectionObserver(entries => entries.forEach(e => links.get(e.target).setAttribute("aria-current", e.isIntersecting)),
    { rootMargin: "-45% 0px -54% 0px" });
  links.forEach((_, part) => watcher.observe(part));
}

section($(".hero"), async root => startHero(root, await get("/api/runs/rigged-demo")));
section($(".pitch"), async root => showProof(root, await get("/static/data/score.json"), await get("/api/runs/rigged-demo")));
section($("#trick"), async root => startLens(root, await get("/static/data/demo.json")));
section($("#impact"), async root => showReach(root, await get("/static/data/reuploads.json")));
section($("#watch"), startStage);
section($("#repo"), startRepo);
section($("#results"), async root => showScore(root, await get("/static/data/score.json")));
section($("#lab"), async root => startLab(root, await get("/static/data/demo.json")));
section($("#rooms"), async root => startRooms(root));
section($("#brief"), async () => {
  const { where } = await get("/api/about");      // what is built depends on where this runs
  document.querySelectorAll("[data-where]").forEach(node => { node.hidden = node.dataset.where !== where; });
});
followAlong($(".nav nav"));
