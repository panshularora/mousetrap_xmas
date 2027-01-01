// The agent looking after a GitHub repo, step by step. Everything shown comes from the events of a real check
// (main/watch.py). Used by the public page to replay the last check, and by the owner's page to follow one.

import { issue } from "./issue.js";
import { el, FADE, RISE } from "./motion.js";
import { bothRead, marked, verdict, wipe, withCode } from "./parts.js";
import { FIXED, plural, tone } from "./words.js";

const STEPS = [
  { id: "read", name: "Read the repo", can: "Through the GitHub connector", wait: 4200,
    does: "Asks GitHub for the repo's setup files and its code. The key for that stays with Fly.", doing: "Asking GitHub for the files…" },
  { id: "find", name: "Find the models", can: "And the engines that run them", wait: 5200,
    does: "Looks for links to models, and for the versions of the engines that run them.", doing: "Reading every line…" },
  { id: "test", name: "Test every model", can: "The whole test, for each one", wait: 6000,
    does: "Gets the exact file each link means and puts it through all its tests, in the test room.", doing: "Getting the first model…" },
  { id: "engines", name: "Check the engines", can: "Against the official notices", wait: 5600,
    does: "Compares each version with the security notices its own project has published.", doing: "Reading the security notices…" },
  { id: "write", name: "Write one issue", can: "With the proof in it", wait: 6000,
    does: "Puts it all into one GitHub issue: what it found, where, and what it couldn't test.", doing: "Writing the issue…" },
  { id: "ask", name: "Ask first", can: "Only a yes posts it",
    does: "Shows the issue to its owner on a private page, and waits.", doing: "Waiting for an answer…" },
];
const INNER = { fetch: "getting it from Hugging Face", file: "opening the file", probe: "looking for hidden tricks", load: "loading it",
  bait: "leaving out a fake key", decide: "deciding", repair: "fixing it", end: "" };

const ROOMS = { test: "getting a new computer for it", fix: "getting another new computer for the fix", next: "destroying that computer" };
/** What is happening to one model right now. */
const inner = ({ at, before, round }) => at === "room" ? ROOMS[before] ?? "getting a new computer" : `${INNER[at] ?? at}${round === 2 ? " (the fixed copy)" : ""}`;

const list = value => Array.isArray(value) ? value : [];
const done = (events, step) => events.find(e => e.step === step && e.state === "done")?.data;
const short = repo => String(repo ?? "").split("/").at(-1);
const place = at => list(at).slice(0, 2).map(p => `${p.file}, line ${p.line}`).join(" and ");
const bad = tested => list(tested).filter(m => FIXED.includes(m.verdict)).length;
const MOST = 12;                   // files or lines there is room for
const most = (items, what) => [...items.slice(0, MOST), ...items.length > MOST ? [el("li", { class: "aside" }, `and ${plural(items.length - MOST, `more ${what}`)}`)] : []];
/** Was every file in this check one that the agent had tested before? */
export const known = events => { const tested = list(done(events, "test")?.tested); return tested.length > 0 && tested.every(m => m.again === false); };
const flaws = engines => list(engines).reduce((n, e) => n + list(e.problems).length, 0);

/** The two sentences next to the picture. */
function tell(step, events) {
  const d = done(events, step);
  if (!d) return {};
  switch (step) {
    case "read": return { sees: `${plural(d.read ?? list(d.files).length, d.read ? "file" : "setup file")}, read at one exact version of the repo.${d.cut ? " The repo is too big to read all of it." : ""}`, decides: d.connector ? "The agent never saw a GitHub key. Fly added it on the way out." : "This repo is public, so no key was needed to read it." };
    case "find": return { sees: `${plural(d.models.length, "model")} and ${plural(d.engines.length, "engine version")}.${list(d.left).length ? ` And ${plural(d.left.length, "more model name")}.` : ""}${d.listed > 0 ? ` And ${plural(d.listed, "name")} that only ${d.listed === 1 ? "stands" : "stand"} in data files.` : ""}`,
      decides: !d.models.length ? "There is no model from Hugging Face to test in here." : list(d.left).length ? "It tests the first ones, and lists the others as not tested."
        : d.listed > 0 ? "It tests what this repo really runs, and leaves out names in data files." : "It tests every one of these." };
    case "test": return { sees: list(d.tested).map(m => `${short(m.repo)}: ${m.verdict}.`).join(" ") || "No models.",
      decides: known(events) ? `It tested ${d.tested.length === 1 ? "this exact file" : "these exact files"} before, so that still counts.${bad(d.tested) ? " It goes in the issue." : ""}`
        : bad(d.tested) ? `${plural(bad(d.tested), "model")} ${bad(d.tested) === 1 ? "needs" : "need"} a closer look. That goes in the issue.` : "Nothing to warn about here." };
    case "engines": return { sees: list(d.engines).map(e => `${e.engine} ${e.version}: ${plural(e.problems.length, "known security problem")}.`).join(" ") || "No engine versions.",
      decides: flaws(d.engines) ? "The worst ones go in the issue, each with a link and the version that fixes it." : "Nothing to warn about here." };
    case "write": return d.title ? { sees: d.title.replace(/^Mousetrap: /, "") + ".", decides: "One issue, not one for every model. It isn't posted yet." } : { sees: "Nothing its owner needs to know.", decides: "So there is no issue." };
    default: return { posted: { sees: "The owner read it and said yes.", decides: "It opened the issue. Next time it updates this one instead of opening another." },
      no: { sees: "The owner said no.", decides: "It posted nothing." }, draft: { sees: "No answer yet.", decides: "It posts nothing until there is one." },
      same: { sees: "The same as the issue that is already there.", decides: "So it doesn't ask again." } }[d.state] ?? { sees: "Nothing to post.", decides: "It checks again tomorrow night." };
  }
}

/** The few words next to a step in the list. */
function result(step, events) {
  const d = done(events, step);
  if (!d) return null;
  switch (step) {
    case "read": return [plural(d.read ?? list(d.files).length, "file"), "calm"];
    case "find": return [`${plural(d.models.length, "model")}, ${plural(d.engines.length, "engine")}`, "calm"];
    case "test": return bad(d.tested) ? [`${bad(d.tested)} of ${d.tested.length} ${bad(d.tested) === 1 ? "needs" : "need"} a look`, "bad"] : [d.tested.length ? "nothing found" : "none", "calm"];
    case "engines": return flaws(d.engines) ? [plural(flaws(d.engines), "known problem"), "bad"] : ["no known problems", "calm"];
    case "write": return [d.title ? "one issue" : "nothing to say", "calm"];
    default: return [{ posted: "posted", no: "not posted", draft: "waiting for a yes", same: "already posted" }[d.state] ?? "nothing to post", d.state === "draft" ? "open" : "calm"];
  }
}

/** One event as a sentence, for the owner's page. */
export function sentence({ step, state, data }) {
  if (step === "test" && state === "note") return data.at === "end" ? `${short(data.result.repo)}: ${data.result.verdict}${data.result.again === false ? ". Same file as last time, so no new test" : ""}`
    : data.at === "decide" ? `Result ${data.round === 2 ? "for the fixed copy" : "for this model"}: ${data.verdict}`
      : `Model ${data.model + 1}: ${inner(data)}${data.seconds ? `, ${data.seconds} s` : ""}`;
  if (state !== "done") return STEPS.find(s => s.id === step)?.doing ?? "";
  if (step === "test") return list(data.tested).length ? "That was every model." : "No model to test.";
  return tell(step, [{ step, state, data }]).sees ?? "";
}

// ---------------------------------------------------------------- the pictures

async function read({ root, show, feed, run }) {
  const d = await feed.done("read");
  if (!d) return;
  const files = el("ul", { class: "files" }, most(list(d.files).map(f => el("li", {}, el("code", {}, f))), "file"));
  const stop = (name, about, key) => el("span", { class: `stop-here${key ? " stop-key" : ""}` }, name, about && el("small", {}, about));
  root.append(el("div", { class: "through" }, stop("The agent", "holds no key"), d.connector ? stop("Fly's connector", "adds the key", true) : stop("No key needed", "public repo"), stop("GitHub")), el("h3", {}, run.repo), files);
  await Promise.all([...files.children].map((f, i) => show.play(f, RISE, 260, { delay: 300 + i * 90 })));
  await show.sleep(500);
}

async function find({ root, show, feed }) {
  const d = await feed.done("find");
  if (!d) return;
  const words = [...list(d.models).map(m => m.repo), ...list(d.engines).map(e => e.version)];
  const rows = list(d.lines).map(l => el("li", {}, el("span", { class: "aside" }, `${l.file}, line ${l.line}`), el("code", {}, marked(l.text, words))));
  const shown = most(rows, "line");
  root.append(el("h3", {}, rows.length ? "These lines name a model or an engine" : "Nothing in here names a model from Hugging Face"), el("ul", { class: "found" }, shown));
  for (const row of shown) { show.play(row, RISE, 280); await show.sleep(rows.length > 6 ? 140 : 320); }
  await show.sleep(500);
}

async function test({ root, show, feed, say }) {
  const models = (await feed.done("find"))?.models ?? [], rows = models.map(m => {
    const now = el("span", { class: "model-now" }, "waiting"), end = el("span", { class: "model-end" });
    return { now, end, root: el("li", {}, el("b", {}, m.repo), el("span", { class: "aside" }, place(m.at)), now, end) };
  });
  root.append(el("ul", { class: "models" }, rows.map(r => r.root)));
  for await (const { state, data } of feed.of("test")) {
    if (state !== "note") continue;
    const row = rows[data.model], result_ = data.result;
    if (!row) continue;
    if (data.at !== "end") {
      row.root.classList.add("busy");
      row.now.textContent = inner(data);
      say(`${short(models[data.model].repo)}: ${row.now.textContent}…`);
      await show.sleep(220);
      continue;
    }
    row.root.classList.remove("busy");
    row.now.textContent = result_.why ?? [result_.chats && `${plural(result_.chats, "test chat")}, ${result_.different || "none"} different`, result_.fixed && "a fixed copy is ready", result_.again === false && "same file as last time"].filter(Boolean).join(" · ");
    row.end.replaceChildren(verdict(result_.verdict), ...result_.test ? [el("button", { type: "button", class: "link", "data-test": result_.test }, "Replay this test")] : []);
    show.play(row.end, FADE, 260);
    const { example } = result_;
    if (result_.reasons?.length && example?.suspect_kind === "text" && example.trusted_kind === "text" && !root.querySelector(".told")) {       // the proof, for the first one that differs
      const why = el("p", {}, withCode(result_.reasons[0])), proof = bothRead(example, false, example.alone);
      root.append(why, proof);
      show.play(why, RISE, 340);
      await show.play(proof, RISE, 340, { delay: 160 });
    }
    await show.sleep(420);
  }
  await show.sleep(300);
}

async function engines({ root, show, feed }) {
  const d = await feed.done("engines");
  if (!d) return;
  for (const e of list(d.engines)) {
    const rows = e.problems.slice(0, 5).map(p => el("li", {}, el("b", { class: ["critical", "high"].includes(p.severity) ? "bad" : "" }, p.severity), el("span", {}, withCode(p.title), p.fixed && el("span", { class: "aside" }, ` Fixed in ${p.fixed}.`)), el("a", { href: p.url }, p.id)));
    const more = e.problems.length - rows.length;
    root.append(el("h3", {}, `${e.engine} ${e.version}`), el("p", { class: "aside" }, place(e.at)), el("ul", { class: "notices" }, rows, more > 0 && el("li", { class: "aside" }, el("b"), `and ${more} more`)));
    for (const row of rows) { show.play(row, RISE, 240); await show.sleep(200); }
  }
  if (!list(d.engines).length) root.append(el("p", { class: "same-text" }, "These files name no engine version."));
  await show.sleep(500);
}

async function write({ root, show, feed }) {
  const d = await feed.done("write");
  if (!d) return;
  if (!d.title) return root.append(el("p", { class: "same-text" }, "Everything was fine, so there is no issue."));
  const paper = issue(d);
  root.append(paper);
  await wipe(show, paper, 900);
}

async function ask({ root, show, feed }) {
  const d = await feed.done("ask"), draft = await feed.done("write");
  if (!d) return;
  const word = { posted: "Yes", no: "No", draft: "No answer yet" }[d.state] ?? "Nothing to answer";
  const said = el("p", { class: "owner-said" }, el("span", {}, "The owner's answer"), el("b", {}, word));
  root.append(el("p", { class: "asked" }, draft?.title ? "“Post this issue?”" : "Nothing to ask."), said, ...d.url ? [el("p", {}, el("a", { class: "button", href: d.url }, "Read it on GitHub"))] : []);
  await show.sleep(500);
  await show.play(said, RISE, 320);
}

/** Everything a stage needs to show a repo check. */
export const REPO = { steps: STEPS, tell, result, scenes: { read, find, test, engines, write, ask }, last: () => STEPS.length - 1, tone };
