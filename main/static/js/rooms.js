// Why it needs two computers: one model goes through the test room while the real key stays outside.

import { el, FADE, RISE, Show, Stopped, whenSeen } from "./motion.js";
import { verdict } from "./parts.js";

export function startRooms(root) {
  const test = root.querySelector(".room-test"), agent = root.querySelector(".room-agent"), hub = root.querySelector(".room-hub");
  const log = root.querySelector(".room-log"), state = root.querySelector(".room-state"), words = root.querySelector(".rooms-words");
  const parcel = root.querySelector(".parcel"), real = root.querySelector(".real-key");
  const APPEAR = [{ opacity: 0, transform: "scale(.94)" }, { opacity: 1, transform: "none" }];
  const VANISH = [{ opacity: 1, transform: "none" }, { opacity: 0, transform: "scale(.94)" }];
  const entry = () => el("li", {}, el("span", {}, "RIGGED-demo"), verdict("Dangerous"));
  let show = null;

  /** Slide a label from the middle of one room to another. It only exists while it travels. */
  async function send(what, from, to, ms = 1000) {
    const at = parcel.parentElement.getBoundingClientRect(), a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
    const spot = r => `translate(${r.x + r.width / 2 - at.x}px, ${r.y + r.height / 2 - at.y}px) translate(-50%, -50%)`;
    parcel.textContent = what;
    parcel.hidden = false;
    try {
      await show.play(parcel, [{ opacity: 0, transform: spot(a) }, { opacity: 1, transform: spot(a), offset: .15 },
        { opacity: 1, transform: spot(b), offset: .85 }, { opacity: 0, transform: spot(b) }], ms, { easing: "ease-in-out" });
    } finally { parcel.hidden = true; }
  }

  async function play() {
    show?.stop();
    show = new Show();
    log.replaceChildren();
    let build = show.hold(test);                 // there is no test room until a model needs one
    const say = text => { words.textContent = text; show.play(words, FADE, 200); };
    const inside = text => { state.textContent = text; show.play(state, FADE, 200); };
    try {
      inside("empty");
      say("Fly makes a new computer, just for this model.");
      await show.sleep(700);
      build();
      await show.play(test, APPEAR, 480);
      say("The agent sends the model in.");
      await send("model.gguf", agent, test);
      inside("model.gguf is running");
      say("The model runs in there. The only key it can find is a fake one.");
      await show.sleep(1500);
      inside("fake key stolen");
      await show.sleep(1100);
      say("Only a short report comes back, and the agent checks it.");
      await send("report", test, agent);
      const line = entry();
      log.append(line);
      show.play(line, RISE, 240);
      await show.sleep(700);
      say("The test room is destroyed, with everything the model did in it.");
      await show.sleep(500);
      await show.play(test, VANISH, 480);
      build = show.hold(test);
      inside("empty");
      await show.sleep(900);
      say("The report goes to GitHub through the connector. The real key never enters either computer.");
      await send("report", agent, hub);
      await show.play(real, [{ transform: "none" }, { transform: "scale(1.12)" }, { transform: "none" }], 420);
      await show.sleep(900);
      say("The next model gets a new test room.");
      build();
      await show.play(test, APPEAR, 480);
    } catch (error) { if (!(error instanceof Stopped)) throw error; } finally { build(); }
  }

  state.textContent = "empty";
  log.append(entry());
  root.querySelector(".rooms-play").addEventListener("click", play);
  whenSeen(root.querySelector(".rooms"), play, .5);
}
