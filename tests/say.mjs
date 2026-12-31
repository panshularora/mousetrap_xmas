// Prints every sentence the page would show for the runs it gets on stdin. No browser needed.
globalThis.matchMedia = () => ({ matches: true, addEventListener() {} });
const { STEPS, tell, result, move } = await import("../main/static/js/words.js"), { HUNT } = await import("../main/static/js/hunt.js");
const { Feed } = await import("../main/static/js/feed.js");

let text = "";
for await (const piece of process.stdin) text += piece;
const { runs, hunts } = JSON.parse(text), said = [];

for (const [name, events] of Object.entries(runs)) {
  for (let n = 0; n <= events.length; n++) {                  // a live run grows one event at a time
    const feed = new Feed(events.slice(0, n));
    for (const step of STEPS) {
      const label = result(step.id, feed.events);             // asked for at any moment, so it must cope with half a run
      if (feed.has(...(step.to ?? [step.id, 1]), "done")) said.push([`${name}, ${n} events, ${step.id}`, label[0], ...Object.values(tell(step.id, feed.events))]);
    }
  }
}
const moves = Object.entries(runs).flatMap(([name, events]) => events.map((event, i) => [`${name}, move ${i}`, move(event)]));
for (const [name, found] of Object.entries(hunts)) {
  for (const { step } of HUNT.events(found)) said.push([`${name}, ${step}`, HUNT.result(step, [{ data: found }])[0], ...Object.values(HUNT.tell(step, [], { found }))]);
}
console.log(JSON.stringify({ said, moves }));
