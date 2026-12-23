// A SIGTERM or SIGHUP quit (a Linux logout, systemd, `kill`, the restart handoff
// stopping its successor) is not a stop the user chose, so the gateway must keep
// YOLO and chat trust across it.
const { test } = require("node:test");
const assert = require("node:assert");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");

const { quitOnSignal, watchQuits, isSignalQuit } = require("../signal-quit");
const { initAutoUpdate } = require("../auto-update");
const { makeDeps } = require("./auto-update-test-helpers");

function rig({ platform = "linux", onSignal } = {}) {
  const trace = [];
  const processObj = Object.assign(new EventEmitter(), { platform });
  quitOnSignal({
    app: { quit: () => trace.push("quit") },
    onSignal: onSignal || ((signal) => trace.push(signal)),
    processObj,
  });
  return { processObj, trace };
}

// An app whose quit emits `before-quit` as Electron's does, watched as main.js
// watches it. `userStops` has what each quit tells the gateway.
function watchedApp() {
  const userStops = [];
  const app = new EventEmitter();
  app.quit = () => app.emit("before-quit", { preventDefault: () => {} });
  watchQuits(app);
  app.on("before-quit", () => userStops.push(!isSignalQuit()));
  const processObj = Object.assign(new EventEmitter(), { platform: "linux" });
  quitOnSignal({ app, onSignal: () => {}, processObj });
  return { app, processObj, userStops };
}

const turn = () => new Promise((resolve) => setImmediate(resolve));

// Counts event-loop turns, never wall-clock time, so a slow machine cannot fail it.
async function until(done, what, userStops) {
  for (let i = 0; i < 200 && !done(); i += 1) await turn();
  assert.ok(done(), `${what} never came; quits so far: ${JSON.stringify(userStops)}`);
}

for (const signal of ["SIGTERM", "SIGHUP"]) {
  for (const platform of ["linux", "darwin"]) {
    test(`${signal} on ${platform} is noted before the quit starts, and taken once`, () => {
      const { processObj, trace } = rig({ platform });
      processObj.emit(signal, signal); // Node passes the signal's name
      assert.deepStrictEqual(trace, [signal, "quit"]);
      assert.strictEqual(processObj.listenerCount(signal), 0, "a second signal gets the default action");
    });
  }
}

test("SIGINT stays with Electron, and Windows gets no handler", () => {
  assert.strictEqual(rig().processObj.listenerCount("SIGINT"), 0);
  assert.deepStrictEqual(rig({ platform: "win32" }).processObj.eventNames(), []);
});

test("the app still quits when the note throws", () => {
  const { processObj, trace } = rig({ onSignal: () => { throw new Error("log failed"); } });
  assert.throws(() => processObj.emit("SIGTERM"), /log failed/);
  assert.deepStrictEqual(trace, ["quit"]);
});

for (const userQuits of [false, true]) {
  test(`an update replays a held signal quit as ${userQuits ? "the user's after a Quit during the hold" : "the signal's"}`, async () => {
    const { app, processObj, userStops } = watchedApp();
    const { deps, emit, calls } = makeDeps();
    let governed = false;
    let stopped;
    deps.app = Object.assign(app, deps.app, { once: app.once, removeListener: app.removeListener });
    deps.stopGateway = () => new Promise((resolve) => { stopped = resolve; });
    deps.getAutoDownloadPreference = () => false;
    deps.isPolicyGoverned = () => governed;
    const updater = initAutoUpdate(deps);
    emit("update-downloaded", { version: "9.9.9" });
    await updater.install();

    processObj.emit("SIGTERM");
    // The update holds the quit on the gateway's stop.
    await until(() => stopped, "the gateway stop", userStops);
    try {
      if (userQuits) app.quit();
      governed = true; // so the lane quits without installing
    } finally {
      stopped();
    }
    await until(() => userStops.length >= (userQuits ? 3 : 2), "the replayed quit", userStops);
    assert.deepStrictEqual(userStops, userQuits ? [false, true, true] : [false, false]);
    assert.strictEqual(calls.quitAndInstall.length, 0);
  });
}

test("a page that refuses to close arms the signal again, and one let go does not", async () => {
  const { app, processObj, userStops } = watchedApp();
  const page = new EventEmitter();
  app.emit("web-contents-created", {}, page);
  processObj.emit("SIGTERM");

  // relay-crew-window.js prevents the event, which closes the page after all.
  const letGo = { defaultPrevented: false };
  page.once("will-prevent-unload", (event) => { event.defaultPrevented = true; });
  page.emit("will-prevent-unload", letGo);
  await turn();
  assert.strictEqual(processObj.listenerCount("SIGTERM"), 0, "the quit goes on");

  page.emit("will-prevent-unload", { defaultPrevented: false });
  page.emit("will-prevent-unload", { defaultPrevented: false });
  await turn();
  assert.strictEqual(processObj.listenerCount("SIGTERM"), 1);
  assert.strictEqual(processObj.listenerCount("SIGHUP"), 1);
  app.quit(); // the user's own Quit
  processObj.emit("SIGTERM");
  assert.deepStrictEqual(userStops, [false, true, false]);
});

test("main.js watches quits before its own quit listener and before any window is built", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  const watched = main.indexOf("\nwatchQuits(app);");
  assert.ok(watched !== -1 && watched < main.indexOf("app.whenReady().then("));
  assert.ok(watched < main.indexOf('app.on("before-quit"'));
});

test("main.js takes the signals once the app is ready and sends no user stop for them", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  const ready = main.indexOf("app.whenReady().then(async () => {");
  const armed = main.indexOf("quitOnSignal({", ready);
  assert.ok(ready !== -1 && armed > ready, "registered after Electron's own handlers");
  assert.match(main, /userStop: [^,]*&& !isSignalQuit\(\)/);
});
