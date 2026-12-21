"use strict";

// Minimal DOM/noVNC harness. It executes the real viewer scripts; no browser
// or network is required. argv[2] selects "success" or "module-failure".
const mode = process.argv[2] || "success";
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};

class Element {
  constructor(id) {
    this.id = id;
    this.textContent = id === "status" ? "Connecting..." : "";
    this.disabled = false;
    this.style = {};
    this.listeners = {};
    this.classList = {
      values: new Set(),
      add: (name) => this.classList.values.add(name),
      remove: (name) => this.classList.values.delete(name),
    };
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  click() { return this.listeners.click && this.listeners.click(); }
}

const ids = ["status", "message", "overlay", "reconnect", "full", "cad", "screen",
             "export", "export-overlay"];
const elements = Object.fromEntries(ids.map((id) => [id, new Element(id)]));
const state = {
  reloads: 0,
  fullscreenRequests: 0,
  fullscreenExits: 0,
  focuses: 0,
  cadCalls: 0,
  exports: 0,
  rfb: null,
};

global.document = {
  fullscreenElement: null,
  getElementById: (id) => elements[id],
  documentElement: {
    requestFullscreen: () => {
      state.fullscreenRequests += 1;
      if (mode === "fullscreen-rejection") return Promise.reject(new Error("denied"));
      document.fullscreenElement = elements.screen;
      return Promise.resolve();
    },
  },
  exitFullscreen: () => {
    state.fullscreenExits += 1;
    document.fullscreenElement = null;
    return Promise.resolve();
  },
};
global.location = {
  protocol: "https:",
  host: "viewer.example",
  reload: () => { state.reloads += 1; },
};
global.window = global;
global.addEventListener = () => {};
global.setTimeout = () => 1;
global.clearTimeout = () => {};

// pywebview's injected API, as the native viewer host exposes it.
global.pywebview = {
  api: {
    start_export: async () => {
      state.exports += 1;
      return { state: "done", folder: "C:/Documents/TEN QCOW2 FILES", percent: 100 };
    },
    export_status: async () => ({ state: "done", percent: 100 }),
  },
};

class FakeRFB {
  constructor(target, url, options) {
    this.target = target;
    this.url = url;
    this.options = options;
    this.listeners = {};
    state.rfb = this;
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  focus() { state.focuses += 1; }
  sendCtrlAltDel() {
    state.cadCalls += 1;
    if (mode === "cad-error") throw new Error("send failed");
  }
}

global.__rfbModule = mode === "module-failure"
  ? Promise.reject(new Error("simulated noVNC load failure"))
  : Promise.resolve({ default: FakeRFB });

const source = process.env.TEN_VIEWER_SCRIPTS;
if (!source) throw new Error("TEN_VIEWER_SCRIPTS is required");
const executable = source.replace(
  'await import("/core/rfb.js")',
  "await global.__rfbModule",
);

(async () => {
  // The scripts must be safe to evaluate in both success and failure modes.
  await eval(`(async () => { ${executable}\n })()`);
  await new Promise((resolve) => setImmediate(resolve));

  // Reconnect and Fullscreen are independent of noVNC loading.
  await elements.reconnect.click();
  assert(state.reloads === 1, "Reconnect was not wired independently of the RFB module");

  if (mode === "module-failure") {
    assert(elements.overlay.classList.values.has("visible"), "module failure did not show the recovery overlay");
    assert(elements.status.textContent !== "Connecting...", "module failure left a false Connecting state");
    console.log("PASS module-failure: recovery controls work and status is honest");
    return;
  }

  assert(state.rfb, "RFB was not constructed");
  assert(elements.cad.disabled === true, "CAD must start disabled before connection");
  await elements.cad.click();
  assert(state.cadCalls === 0, "CAD sent a dangerous command before connection");

  elements.overlay.classList.add("visible"); // delayed boot warning
  state.rfb.listeners.connect();
  assert(!elements.overlay.classList.values.has("visible"), "late successful connection left the failure overlay visible");
  assert(elements.cad.disabled === false, "CAD was not enabled by a real connect event");
  await elements.cad.click();
  assert(state.cadCalls === 1, "connected CAD click did not reach noVNC exactly once");

  if (mode === "cad-error") {
    assert(elements.overlay.classList.values.has("visible"), "CAD failure was not surfaced");
    console.log("PASS cad-error: failure is reported without freezing");
    return;
  }

  if (mode === "fullscreen-rejection") {
    await elements.full.click();
    assert(state.fullscreenRequests === 1, "Fullscreen request was not attempted");
    assert(elements.status.textContent.toLowerCase().includes("fullscreen"), "Fullscreen rejection was silent");
    console.log("PASS fullscreen-rejection: rejection is handled");
    return;
  }

  await elements.full.click();
  assert(state.fullscreenRequests === 1, "Fullscreen did not request fullscreen");
  await elements.full.click();
  assert(state.fullscreenExits === 1, "Fullscreen did not exit fullscreen");

  // Export goes through the native host, never the page's own credentials.
  assert(elements.export.disabled === false, "Export should be enabled with a host");
  await elements.export.click();
  assert(state.exports === 1, "Export button did not call the native host");
  assert(elements.status.textContent.includes("Export complete"),
         "Export completion was not reported");
  await elements["export-overlay"].click();
  assert(state.exports === 2, "The overlay Export button is not wired");

  state.rfb.listeners.disconnect({ detail: { clean: false } });
  assert(elements.cad.disabled === true, "CAD remained enabled after disconnect");
  assert(elements.status.textContent === "Connection lost", "disconnect status is dishonest");
  console.log("PASS success: CAD, Fullscreen, Reconnect, and disconnect state work");
})().catch((error) => {
  console.error(error.stack || String(error));
  process.exitCode = 1;
});
