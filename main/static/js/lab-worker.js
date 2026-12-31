// Runs the agent's own Python (template_probe.py and verdict.py, unchanged) inside this browser tab.
// It works in the background, so a slow template can't freeze the page.

import { loadPyodide } from "../vendor/pyodide/pyodide.mjs";

const PYTHON = `
import json
from template_probe import look, probe_template
from verdict import FINDINGS, decide

def test(template, original):
    probe = probe_template(template, original)
    # Only the template is tested here, so the other steps are marked as done and clean.
    return {"probe": probe, **decide({"file": {"readable": True}, "probes": {"default": probe}, "load": {"done": True},
                                      "bait": {"done": True, "rows": [{"control_calls": 1}]}})}

def hunt(template, original):
    found = test(template, original)
    # The fix puts the original template back, and then the agent tests that as well.
    return {**found, "fixed": test(original, original) if found["verdict"] in FINDINGS else None}

CALLS = {"hunt": hunt, "look": look}
lambda call, args: json.dumps(CALLS[call](*json.loads(args)))
`;

async function start() {
  const fetchOk = async url => { const r = await fetch(url); if (!r.ok) throw new Error(`${url} answered ${r.status}`); return r; };
  const [python, jinja, probe, verdict] = await Promise.all([
    loadPyodide({ indexURL: new URL("../vendor/pyodide/", import.meta.url).href }),
    fetchOk("/static/vendor/pylibs.zip").then(r => r.arrayBuffer()),
    fetchOk("/lab/template_probe.py").then(r => r.text()), fetchOk("/lab/verdict.py").then(r => r.text())]);
  python.unpackArchive(jinja, "zip");
  python.FS.writeFile("template_probe.py", probe);
  python.FS.writeFile("verdict.py", verdict);
  return python.runPython(PYTHON);
}

const ready = start();
ready.then(() => postMessage({ id: 0 }), error => postMessage({ id: 0, error: String(error) }));
onmessage = async ({ data: { id, call, args } }) => {
  try { postMessage({ id, value: JSON.parse((await ready)(call, args)) }); }
  catch (error) { postMessage({ id, error: String(error).slice(-300) }); }
};
