// Every test file as one square. They come from score.json, which fixtures/page_data.py writes.

import { el, Show, whenSeen } from "./motion.js";
import { verdict, withCode } from "./parts.js";
import { day, plural, tone } from "./words.js";

const ORDER = ["Dangerous", "Tampered", "Nothing found", "Changed", "Not fully tested"];
const sorted = rows => rows.toSorted((a, b) => ORDER.indexOf(a.verdict) - ORDER.indexOf(b.verdict));
const named = row => row.condition ? el("code", {}, row.name) : row.name;
const having = (rows, ...verdicts) => rows.filter(r => verdicts.includes(r.verdict)).length;
const KEY = [["Tampered", "Caught"], ["Not fully tested", "Not fully tested"], ["Changed", "Different, no order found"], ["Nothing found", "Nothing found"]];
const mark = name => el("i", { class: `mark mark-${{ "Nothing found": "clean", "Changed": "changed" }[name] ?? tone(name)}`, "aria-hidden": "true" });

/** One stop for the Tab key per group. Inside it, the arrow keys go from square to square. */
function walk(event) {
  const tile = event.target.closest(".tile"), next = { ArrowRight: tile?.nextElementSibling, ArrowLeft: tile?.previousElementSibling }[event.key];
  if (!next) return;
  event.preventDefault();
  tile.tabIndex = -1;
  next.tabIndex = 0;
  next.focus();
}

export function showScore(root, score) {
  const rows = id => score.groups.find(g => g.id === id).rows;
  const rigged = sorted(rows("rigged").filter(r => r.expected !== "clean")), edits = rows("rigged").filter(r => r.expected === "clean");
  const [conditions, unseen] = ["conditions", "unseen"].map(id => sorted(rows(id)).map(row => ({ ...row, condition: true }))), tricks = [...rigged, ...conditions, ...unseen], real = sorted([...rows("official"), ...rows("reuploads")]);
  const all = [...tricks, ...edits, ...real];
  root.querySelector(".zeros").append(...[
    [having(tricks, "Nothing found", "Changed"), `of ${tricks.length} tricks got past it.`, `It caught ${having(tricks, "Dangerous", "Tampered")}. The other ${having(tricks, "Not fully tested")} it couldn't fully test, and it says so.`],
    [having(real, "Dangerous", "Tampered"), `false alarms on ${real.length} real files.`, `${plural(having(real, "Changed"), "copy", "copies")} differ from the original, but add no order. ${having(real, "Not fully tested")} couldn't be fully tested.`],
  ].map(([n, what, more]) => el("div", {}, el("b", {}, n), el("p", {}, el("strong", {}, what), " ", more))));
  root.querySelector(".score-date").textContent = day(score.made);

  const detail = root.querySelector(".score-detail"), tiles = [];
  function read(row, tile) {
    root.querySelector(".tile.picked")?.classList.remove("picked");
    tile.classList.add("picked");
    detail.replaceChildren(el("h3", {}, named(row)), verdict(row.verdict), el("p", {}, withCode(row.why)));
  }
  const groups = [[`${rigged.length} files we rigged`, rigged], [`One secret order, hidden behind ${conditions.length} conditions`, conditions], [`${unseen.length} tricks that other AIs came up with`, unseen], [`${real.length} real files from Hugging Face`, real], [`${edits.length} harmless edits of our own`, edits]];
  root.querySelector(".score-groups").append(...groups.map(([title, list]) => el("section", {}, el("h3", {}, title),
    el("div", { class: list.length > 60 ? "tiles many" : "tiles", role: "group", "aria-label": title, onkeydown: walk }, list.map((row, i) => {
      const tile = el("button", { type: "button", class: "tile", tabindex: i ? -1 : 0, "aria-label": `${row.name}: ${row.verdict}` }, mark(row.verdict));
      for (const event of ["pointerenter", "focus", "click"]) tile.addEventListener(event, () => read(row, tile));
      tiles.push(tile);
      return tile;
    })))), el("ul", { class: "score-key" }, KEY.map(([name, words]) => el("li", {}, mark(name), words))));
  root.querySelector(".score-table").append(el("table", {}, el("thead", {}, el("tr", {}, ["File", "Result", "Why"].map(h => el("th", { scope: "col" }, h)))),
    el("tbody", {}, all.map(r => el("tr", {}, el("th", { scope: "row" }, named(r)), el("td", {}, r.verdict), el("td", {}, withCode(r.why)))))));
  read(rigged[0], tiles[0]);

  const show = new Show(), marks = tiles.map(t => t.firstChild), reveal = marks.map(m => show.hold(m));
  whenSeen(root.querySelector(".score-groups"), () => marks.forEach((node, i) => {
    reveal[i]();
    show.play(node, [{ opacity: 0, transform: "scale(.4)" }, { opacity: 1, transform: "none" }], 260, { delay: i * 1300 / marks.length });
  }), .2);
}
