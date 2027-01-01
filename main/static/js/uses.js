// What a repo on GitHub uses: the models a visitor can have tested, and the engines that run them.

import { el, RISE, Show } from "./motion.js";
import { bytes, plural } from "./words.js";

const places = at => at.map(p => `${p.file}, line ${p.line}`).join(" and ");

const row = (name, at, ...end) => el("li", {}, el("b", {}, name), el("span", { class: "aside" }, places(at)), el("div", { class: "uses-end" }, end));

function model(m, test) {
  if (m.why) return row(m.repo, m.at, el("span", { class: "aside" }, m.why));
  const size = m.part === "template" ? "" : ` (${bytes(m.total)})`, link = `https://huggingface.co/${m.repo}${/\.gguf$/i.test(m.file) ? `/blob/main/${m.file}` : ""}`;
  return row(`${m.repo}${size}`, m.at, el("button", { class: "button small", type: "button", onclick: () => test(link) }, "Test it"));
}

function engine(e) {
  const all = e.problems, bad = all?.filter(severity => severity === "critical" || severity === "high").length;
  return row(`${e.engine} ${e.version}`, e.at, !all ? el("span", { class: "aside" }, "I couldn't read its security notices just now.") : !all.length ? el("span", {}, "No known security problem")
    : el("a", { class: bad ? "bad" : "", href: `https://github.com/${e.project}/security/advisories` }, `${plural(all.length, "known security problem")}${bad ? `, ${bad} of them serious` : ""}`));
}

/** The list, one row after the other. `test` gets the link of the model that somebody picks. */
export async function showUses(root, uses, test) {
  const rows = [...uses.models.map(m => model(m, test)), ...uses.engines.map(engine)], files = plural(uses.read, "file");
  const names = [uses.models.length && plural(uses.models.length + uses.more, "model"), uses.engines.length && plural(uses.engines.length, "engine")].filter(Boolean).join(" and ");
  const top = el("p", {}, `I read ${uses.cut ? `the first ${files}` : files} of `, el("a", { href: `https://github.com/${uses.repo}` }, uses.repo), names ? `. ${uses.cut ? "So far I found" : "It uses"} ${names}.` : ". None of them names a model on Hugging Face.");
  root.replaceChildren(top, el("ul", {}, rows), ...(uses.more ? [el("p", { class: "aside" }, `And ${plural(uses.more, "more model")}.`)] : []));
  root.hidden = false;
  const show = new Show();
  for (const item of [top, ...rows]) { show.play(item, RISE, 320); await show.sleep(70); }
}
