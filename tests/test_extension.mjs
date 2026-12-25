import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const tmp = mkdtempSync(join(tmpdir(), "t3-modes-ext-"));

try {
  const skillA = join(tmp, "alpha", "SKILL.md");
  const skillB = join(tmp, "beta", "SKILL.md");
  mkdirSync(dirname(skillA), { recursive: true });
  mkdirSync(dirname(skillB), { recursive: true });
  writeFileSync(skillA, "---\nname: alpha\n---\n# Alpha\nRule A.\n");
  writeFileSync(skillB, "---\nname: beta\n---\n# Beta\nRule B.\n");

  const modesHome = join(tmp, "modes");
  mkdirSync(modesHome, { recursive: true });
  const registryPath = join(modesHome, "registry.json");
  writeFileSync(
    registryPath,
    JSON.stringify({
      version: 1,
      modes: {
        alpha: {
          name: "alpha",
          skillPath: skillA,
          enabled: true,
          priority: 10,
          stopPhrases: ["stop alpha"],
        },
        beta: {
          name: "beta",
          skillPath: skillB,
          enabled: false,
          priority: 20,
          stopPhrases: ["stop beta"],
        },
      },
    }),
  );

  process.env.T3_MODES_HOME = modesHome;
  const { default: ext } = await import(join(ROOT, "extensions", "t3-modes.ts"));

  const handlers = new Map();
  const commands = new Map();
  const sent = [];
  const statuses = [];

  const pi = {
    on(name, fn) {
      handlers.set(name, fn);
    },
    registerCommand(name, spec) {
      commands.set(name, spec);
    },
    sendMessage(msg) {
      sent.push(msg);
    },
  };

  const ctx = {
    hasUI: true,
    ui: {
      setStatus(k, v) {
        statuses.push([k, v]);
      },
      notify() {},
      theme: { fg: (_c, t) => t },
    },
    sessionManager: {
      buildSessionContext() {
        return {
          messages: sent.map((m) => ({ role: "custom", customType: m.customType })),
        };
      },
    },
  };

  ext(pi);
  assert.ok(commands.has("modes"));

  // session_start loads only enabled mode (alpha)
  await handlers.get("session_start")({}, ctx);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].customType, "t3-mode-rules:alpha");
  assert.ok(statuses.at(-1)[1].includes("MODES: alpha"));

  // T3-wrapped /beta on enables beta globally
  const betaOn = await handlers.get("before_agent_start")(
    {
      prompt:
        "<t3_code_instructions>meta</t3_code_instructions>\n<user_request>\n/beta on\n</user_request>",
    },
    ctx,
  );
  assert.equal(betaOn.message.customType, "t3-mode-rules:beta");
  sent.push(betaOn.message);
  assert.ok(statuses.at(-1)[1].includes("MODES: alpha, beta"));
  assert.equal(JSON.parse(readFileSync(registryPath, "utf8")).modes.beta.enabled, true);

  // External registry toggle off for alpha syncs on next turn
  const reg = JSON.parse(readFileSync(registryPath, "utf8"));
  reg.modes.alpha.enabled = false;
  writeFileSync(registryPath, JSON.stringify(reg));

  const syncOff = await handlers.get("before_agent_start")({ prompt: "Normal prompt" }, ctx);
  assert.equal(syncOff.message.customType, "t3-mode-disabled:alpha");
  sent.push(syncOff.message);
  assert.ok(statuses.at(-1)[1].includes("MODES: beta"));
  assert.ok(!statuses.at(-1)[1].includes("alpha"));

  // Stop phrase pauses beta for this session only (registry stays true)
  const pauseBeta = await handlers.get("before_agent_start")({ prompt: "stop beta" }, ctx);
  assert.equal(pauseBeta.message.customType, "t3-mode-disabled:beta");
  assert.equal(JSON.parse(readFileSync(registryPath, "utf8")).modes.beta.enabled, true);
  assert.equal(statuses.at(-1)[1], undefined);

  // Profiles + project .t3-modes.json override
  const reg2 = JSON.parse(readFileSync(registryPath, "utf8"));
  reg2.profiles = { build: ["alpha"], strategy: ["alpha", "beta"] };
  writeFileSync(registryPath, JSON.stringify(reg2));

  const switchProf = await handlers.get("before_agent_start")(
    {
      prompt:
        "<t3_code_instructions>meta</t3_code_instructions>\n<user_request>\n/profile build\n</user_request>",
    },
    ctx,
  );
  assert.ok(switchProf.message.content.includes("Activated") || switchProf.message.content.includes("activated profile `build`"));
  assert.equal(JSON.parse(readFileSync(registryPath, "utf8")).activeProfile, "build");
  assert.ok(statuses.at(-1)[1].includes("MODES[build]: alpha"));

  // Project override in nested subdir overrides global profile
  const projRoot = join(tmp, "proj");
  const projNested = join(projRoot, "packages", "app");
  mkdirSync(projNested, { recursive: true });
  mkdirSync(join(projRoot, ".git"), { recursive: true });
  writeFileSync(
    join(projRoot, ".t3-modes.json"),
    JSON.stringify({ disable: ["alpha"], enable: ["beta"] }),
  );
  const projSent = [];
  const projCtx = {
    ...ctx,
    cwd: projNested,
    sessionManager: {
      buildSessionContext() {
        return {
          messages: projSent.map((m) => ({ role: "custom", customType: m.customType })),
        };
      },
    },
  };
  const projPi = {
    on(name, fn) {
      handlers.set(`proj:${name}`, fn);
    },
    registerCommand() {},
    sendMessage(msg) {
      projSent.push(msg);
    },
  };
  ext(projPi);
  await handlers.get("proj:session_start")({}, projCtx);
  assert.equal(projSent.length, 1);
  assert.equal(projSent[0].customType, "t3-mode-rules:beta");

  console.log("t3-modes extension tests passed");
} finally {
  rmSync(tmp, { recursive: true, force: true });
}
