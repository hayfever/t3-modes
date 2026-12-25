// Unified t3-modes extension for Pi and Oh My Pi (OMP), including `omp acp` in T3 Code.
// Zero external runtime imports so one file runs identically on both runtimes.
// Shares the persistent registry at ~/.t3/modes/registry.json, supports named
// profiles (`/modes profile use <name>` / `/profile <name>`), and honors
// per-project `.t3-modes.json` overrides.
// @ts-nocheck

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";

const STATUS_KEY = "t3-modes";
const RULES_PREFIX = "t3-mode-rules:";
const DISABLED_PREFIX = "t3-mode-disabled:";
const STATUS_MSG_TYPE = "t3-modes-status";
const PROJECT_CONFIG_NAME = ".t3-modes.json";

const T3_USER_REQUEST_RE =
  /<t3_code_instructions>[\s\S]*?<\/t3_code_instructions>[\s\S]*?<user_request>([\s\S]*?)<\/user_request>/i;
const MODES_PROFILE_RE =
  /^\s*[/$](?:t3-)?modes\s+profile(?:\s+(list|use|save)(?:\s+([a-z0-9_-]+))?)?\s*$/i;
const SHORT_PROFILE_RE =
  /^\s*[/$]profile(?:\s+(?:(list|use|save)\s+)?([a-z0-9_-]+)|\s+(list))?\s*$/i;
const MODES_CMD_RE =
  /^\s*[/$](?:t3-)?modes(?:\s+(status|list|on|off|toggle|use)(?:\s+([a-z0-9_-]+))?)?\s*$/i;
const DIRECT_CMD_RE =
  /^\s*[/$](?:skill:)?([a-z0-9_-]+)(?::[a-z0-9_-]+)?(?:\s+(on|off|toggle|status|stop|pause))?\s*$/i;

function normalizeName(raw: string): string {
  return String(raw || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function modesHome(): string {
  return process.env.T3_MODES_HOME || join(homedir(), ".t3", "modes");
}

function registryPath(): string {
  return join(modesHome(), "registry.json");
}

function loadRegistry(): {
  version: number;
  activeProfile: string | null;
  profiles: Record<string, string[]>;
  modes: Record<string, any>;
} {
  const path = registryPath();
  if (!existsSync(path)) {
    return { version: 1, activeProfile: null, profiles: {}, modes: {} };
  }
  try {
    const data = JSON.parse(readFileSync(path, "utf8"));
    if (data && typeof data === "object" && data.modes && typeof data.modes === "object") {
      return {
        version: data.version ?? 1,
        activeProfile: data.activeProfile ?? null,
        profiles: data.profiles && typeof data.profiles === "object" ? data.profiles : {},
        modes: data.modes,
      };
    }
  } catch {
    // Fail open on malformed registry
  }
  return { version: 1, activeProfile: null, profiles: {}, modes: {} };
}

function saveRegistry(data: any): boolean {
  const path = registryPath();
  try {
    mkdirSync(dirname(path), { recursive: true });
    const tmp = `${path}.tmp`;
    writeFileSync(tmp, `${JSON.stringify(data, null, 2)}\n`, "utf8");
    renameSync(tmp, path);
    return true;
  } catch {
    return false;
  }
}

function orderedModes(registry: { modes: Record<string, any> }): any[] {
  return Object.values(registry.modes).sort((a, b) => {
    const pa = Number(a?.priority ?? 50);
    const pb = Number(b?.priority ?? 50);
    if (pa !== pb) return pa - pb;
    return String(a?.name ?? "").localeCompare(String(b?.name ?? ""));
  });
}

function findProjectConfig(cwd?: string): string | undefined {
  if (!cwd) return undefined;
  let current = resolve(cwd);
  const home = resolve(homedir());
  while (true) {
    const candidate = join(current, PROJECT_CONFIG_NAME);
    if (existsSync(candidate)) return candidate;
    if (existsSync(join(current, ".git")) || current === home) return undefined;
    const parent = dirname(current);
    if (parent === current) return undefined;
    current = parent;
  }
}

function resolveEffectiveStates(
  registry: { profiles: Record<string, string[]>; modes: Record<string, any> },
  cwd?: string,
): { effective: Map<string, boolean>; configPath?: string } {
  const effective = new Map<string, boolean>();
  for (const mode of orderedModes(registry)) {
    effective.set(mode.name, Boolean(mode.enabled));
  }
  const configPath = findProjectConfig(cwd);
  if (!configPath) return { effective };

  let cfg: any;
  try {
    cfg = JSON.parse(readFileSync(configPath, "utf8"));
  } catch {
    return { effective };
  }
  if (!cfg || typeof cfg !== "object") return { effective };

  if (typeof cfg.profile === "string" && cfg.profile.trim()) {
    const profKey = normalizeName(cfg.profile);
    const profModes = registry.profiles?.[profKey];
    if (Array.isArray(profModes)) {
      const allowed = new Set(profModes.map((m) => normalizeName(m)));
      for (const name of effective.keys()) {
        effective.set(name, allowed.has(name));
      }
    }
  }

  if (cfg.modes && typeof cfg.modes === "object") {
    for (const [raw, val] of Object.entries(cfg.modes)) {
      if (typeof val === "boolean") {
        const key = normalizeName(raw);
        if (effective.has(key)) effective.set(key, val);
      }
    }
  }

  if (Array.isArray(cfg.enable)) {
    for (const raw of cfg.enable) {
      const key = normalizeName(String(raw));
      if (effective.has(key)) effective.set(key, true);
    }
  }

  if (Array.isArray(cfg.disable)) {
    for (const raw of cfg.disable) {
      const key = normalizeName(String(raw));
      if (effective.has(key)) effective.set(key, false);
    }
  }

  return { effective, configPath };
}

function stripFrontmatter(content: string): string {
  return content
    .replace(/^---[^\S\r\n]*\r?\n[\s\S]*?\r?\n---[^\S\r\n]*(?:\r?\n|$)/, "")
    .trim();
}

function loadModeBody(mode: any): string {
  try {
    return stripFrontmatter(readFileSync(String(mode.skillPath), "utf8"));
  } catch {
    return "";
  }
}

function unwrapPrompt(raw: string): string {
  const trimmed = (raw || "").trim();
  const match = trimmed.match(T3_USER_REQUEST_RE);
  return (match ? match[1] : trimmed).trim();
}

function formatModeActive(mode: any, body: string): string {
  const name = mode.name;
  const phrases = Array.isArray(mode.stopPhrases) ? mode.stopPhrases : [];
  const pauseHint = phrases.length > 0 ? ` "${phrases[0]}" pauses it for this session.` : "";
  return `T3 MODE ACTIVE: ${name} (persistent global mode). Apply these rules alongside the user's request.${pauseHint} \`/${name} off\` or \`t3-modes off ${name}\` turns it off globally.\n\n${body}`;
}

function formatModeOff(name: string): string {
  return `T3 MODE OFF: ${name}. Ignore the \`${name}\` rules injected earlier in this conversation and stop applying them.`;
}

function contextMessages(sessionManager: unknown): readonly any[] {
  if (!sessionManager || typeof sessionManager !== "object") return [];
  const sm = sessionManager as any;
  try {
    if (typeof sm.buildSessionContext === "function") {
      const msgs = sm.buildSessionContext()?.messages;
      return Array.isArray(msgs) ? msgs : [];
    }
    if (typeof sm.buildContextEntries === "function") {
      const entries = sm.buildContextEntries();
      return Array.isArray(entries) ? entries : [];
    }
  } catch {
    return [];
  }
  return [];
}

function injectedModeStates(ctx: any): Map<string, boolean> {
  const states = new Map<string, boolean>();
  for (const msg of contextMessages(ctx?.sessionManager)) {
    if (msg?.role !== "custom" && msg?.type !== "custom_message") continue;
    const ct = String(msg?.customType ?? "");
    if (ct.startsWith(RULES_PREFIX)) {
      states.set(ct.slice(RULES_PREFIX.length), true);
    } else if (ct.startsWith(DISABLED_PREFIX)) {
      states.set(ct.slice(DISABLED_PREFIX.length), false);
    }
  }
  return states;
}

function resolveCwd(ctx: any): string {
  return String(ctx?.cwd || process.cwd());
}

function statusSummary(registry: any, cwd?: string): string {
  const list = orderedModes(registry);
  if (list.length === 0) return "No modes registered in t3-modes.";
  const { effective, configPath } = resolveEffectiveStates(registry, cwd);
  const parts = list.map((m) => `${m.name}=${effective.get(m.name) ? "ON" : "OFF"}`);
  const extras: string[] = [];
  if (registry.activeProfile) extras.push(`profile=${registry.activeProfile}`);
  if (configPath) extras.push(`project=${configPath}`);
  const suffix = extras.length > 0 ? ` (${extras.join(", ")})` : "";
  return `t3-modes status: ${parts.join(", ")}${suffix}`;
}

function profilesSummary(registry: any): string {
  const profiles = registry.profiles || {};
  const names = Object.keys(profiles).sort();
  if (names.length === 0) return "No profiles saved.";
  const active = registry.activeProfile;
  const parts = names.map((name) => {
    const star = name === active ? "*" : "";
    const mlist = profiles[name]?.length ? profiles[name].join("+") : "none";
    return `${star}${name}(${mlist})`;
  });
  return `Profiles: ${parts.join(", ")}`;
}

export default function t3ModesExtension(pi: any) {
  const sessionOverrides = new Map<string, boolean>();

  const effectiveForMode = (name: string, effective: Map<string, boolean>): boolean => {
    const override = sessionOverrides.get(name);
    return override !== undefined ? override : Boolean(effective.get(name));
  };

  const updateStatus = (ctx: any, registry = loadRegistry()): void => {
    if (!ctx?.ui?.setStatus) return;
    const { effective } = resolveEffectiveStates(registry, resolveCwd(ctx));
    const active = orderedModes(registry)
      .filter((m) => effectiveForMode(m.name, effective))
      .map((m) => m.name);
    if (active.length === 0) {
      ctx.ui.setStatus(STATUS_KEY, undefined);
      return;
    }
    const prefix = registry.activeProfile ? `MODES[${registry.activeProfile}]: ` : "MODES: ";
    const text = `${prefix}${active.join(", ")}`;
    try {
      const dot = ctx.ui.theme?.fg ? ctx.ui.theme.fg("success", "●") : "●";
      const label = ctx.ui.theme?.fg ? ctx.ui.theme.fg("accent", text) : text;
      ctx.ui.setStatus(STATUS_KEY, `${dot} ${label}`);
    } catch {
      ctx.ui.setStatus(STATUS_KEY, `● ${text}`);
    }
  };

  const notify = (ctx: any, message: string, level: "info" | "warning" = "info"): void => {
    try {
      if (ctx?.hasUI && ctx?.ui?.notify) {
        ctx.ui.notify(message, level);
      }
    } catch {
      // Headless/ACP mode
    }
  };

  const syncContext = (ctx: any, registry = loadRegistry()): void => {
    const live = injectedModeStates(ctx);
    const { effective } = resolveEffectiveStates(registry, resolveCwd(ctx));
    const activeNames = new Set<string>();

    for (const mode of orderedModes(registry)) {
      activeNames.add(mode.name);
      const want = effectiveForMode(mode.name, effective);
      const isInjected = live.get(mode.name) === true;

      if (want && !isInjected) {
        const body = loadModeBody(mode);
        if (body) {
          pi.sendMessage?.(
            {
              customType: `${RULES_PREFIX}${mode.name}`,
              content: formatModeActive(mode, body),
              display: false,
            },
            { triggerTurn: false },
          );
        }
      } else if (!want && isInjected) {
        pi.sendMessage?.(
          {
            customType: `${DISABLED_PREFIX}${mode.name}`,
            content: formatModeOff(mode.name),
            display: false,
          },
          { triggerTurn: false },
        );
      }
    }

    for (const [name, isInjected] of live.entries()) {
      if (!activeNames.has(name) && isInjected) {
        pi.sendMessage?.(
          {
            customType: `${DISABLED_PREFIX}${name}`,
            content: formatModeOff(name),
            display: false,
          },
          { triggerTurn: false },
        );
      }
    }
  };

  const parseCommand = (
    rawPrompt: string,
    registry: any,
    effective: Map<string, boolean>,
  ): { kind: "modes" | "profile" | "mode"; action: string; target?: string } | undefined => {
    const prompt = unwrapPrompt(rawPrompt);
    if (!prompt) return undefined;

    const mp = prompt.match(MODES_PROFILE_RE);
    if (mp) {
      return {
        kind: "profile",
        action: (mp[1] || "list").toLowerCase(),
        target: mp[2] ? mp[2].toLowerCase() : undefined,
      };
    }

    const sp = prompt.match(SHORT_PROFILE_RE);
    if (sp) {
      const sub = (sp[1] || sp[3] || (sp[2] ? "use" : "list")).toLowerCase();
      return {
        kind: "profile",
        action: sub,
        target: sp[2] ? sp[2].toLowerCase() : undefined,
      };
    }

    const m = prompt.match(MODES_CMD_RE);
    if (m) {
      const action = (m[1] || "status").toLowerCase();
      const target = m[2] ? m[2].toLowerCase() : undefined;
      if (action === "use") {
        return { kind: "profile", action: "use", target };
      }
      return { kind: "modes", action, target };
    }

    const lower = prompt.toLowerCase();
    const direct = lower.match(DIRECT_CMD_RE);
    if (direct && registry.modes[direct[1]]) {
      let action = direct[2] || "session-on";
      if (action === "stop" || action === "pause") action = "session-off";
      return { kind: "mode", action, target: direct[1] };
    }

    for (const mode of orderedModes(registry)) {
      const phrases: string[] = Array.isArray(mode.stopPhrases) ? mode.stopPhrases : [];
      if (phrases.some((p) => p.toLowerCase() === lower) && effectiveForMode(mode.name, effective)) {
        return { kind: "mode", action: "session-off", target: mode.name };
      }
    }

    return undefined;
  };

  const executeCommand = (
    parsed: { kind: "modes" | "profile" | "mode"; action: string; target?: string },
    registry: any,
    ctx: any,
    sendViaMessage: boolean,
  ): { customType: string; content: string; notice: string } => {
    const cwd = resolveCwd(ctx);

    if (parsed.kind === "profile") {
      if (parsed.action === "list" || !parsed.target) {
        const summary = profilesSummary(registry);
        return {
          customType: STATUS_MSG_TYPE,
          notice: summary,
          content: `The user checked t3-modes profiles. ${summary}. Report this concisely in one line.`,
        };
      }
      if (parsed.action === "save") {
        const pname = normalizeName(parsed.target);
        const selected = orderedModes(registry)
          .filter((m) => Boolean(m.enabled))
          .map((m) => m.name);
        registry.profiles[pname] = selected;
        saveRegistry(registry);
        const mlist = selected.length ? selected.join(", ") : "none";
        return {
          customType: STATUS_MSG_TYPE,
          notice: `Saved profile ${pname}: ${mlist}`,
          content: `The user saved profile \`${pname}\` (${mlist}). Confirm in one short line.`,
        };
      }
      // use
      const pname = normalizeName(parsed.target);
      const targetModes = registry.profiles?.[pname];
      if (!Array.isArray(targetModes)) {
        const summary = profilesSummary(registry);
        return {
          customType: STATUS_MSG_TYPE,
          notice: `Unknown profile: ${parsed.target}`,
          content: `The user tried to activate unknown profile \`${parsed.target}\`. ${summary}. Tell the user in one line.`,
        };
      }
      const allowed = new Set(targetModes.map((m) => normalizeName(m)));
      const live = injectedModeStates(ctx);
      const enabled: string[] = [];
      const blocks: string[] = [];
      let lastType = STATUS_MSG_TYPE;
      for (const mode of orderedModes(registry)) {
        const on = allowed.has(mode.name);
        mode.enabled = on;
        sessionOverrides.delete(mode.name);
        if (on) {
          enabled.push(mode.name);
          if (live.get(mode.name) !== true) {
            const body = loadModeBody(mode);
            if (body) {
              blocks.push(formatModeActive(mode, body));
              lastType = `${RULES_PREFIX}${mode.name}`;
            }
          }
        } else if (live.get(mode.name) === true) {
          blocks.push(formatModeOff(mode.name));
          lastType = `${DISABLED_PREFIX}${mode.name}`;
        }
      }
      registry.activeProfile = pname;
      saveRegistry(registry);
      updateStatus(ctx, registry);
      if (sendViaMessage) syncContext(ctx, registry);
      const mlist = enabled.length ? enabled.join(", ") : "none";
      blocks.push(`The user activated profile \`${pname}\` globally (${mlist}). Confirm in one short line.`);
      return {
        customType: lastType,
        notice: `Activated profile ${pname}: ${mlist}`,
        content: blocks.join("\n\n"),
      };
    }

    if (parsed.kind === "modes" && (parsed.action === "status" || parsed.action === "list")) {
      const summary = statusSummary(registry, cwd);
      return {
        customType: STATUS_MSG_TYPE,
        notice: summary,
        content: `The user checked t3-modes status. ${summary}. Report this concisely in one line.`,
      };
    }

    if (parsed.kind === "modes") {
      if (!parsed.target) {
        const summary = statusSummary(registry, cwd);
        return {
          customType: STATUS_MSG_TYPE,
          notice: `Usage: /modes ${parsed.action} <name|all>`,
          content: `The user ran /modes ${parsed.action} without a mode name. ${summary}. Tell the user to specify a mode name or \`all\`.`,
        };
      }
      const targets =
        parsed.target === "all"
          ? Object.keys(registry.modes).sort()
          : registry.modes[parsed.target]
            ? [parsed.target]
            : [];
      if (targets.length === 0) {
        const summary = statusSummary(registry, cwd);
        return {
          customType: STATUS_MSG_TYPE,
          notice: `Unknown mode: ${parsed.target}`,
          content: `The user tried to ${parsed.action} unknown mode \`${parsed.target}\`. ${summary}. Tell the user in one line.`,
        };
      }
      const changes: string[] = [];
      const blocks: string[] = [];
      let lastCustomType = STATUS_MSG_TYPE;
      for (const name of targets) {
        const mode = registry.modes[name];
        const nextOn = parsed.action === "toggle" ? !mode.enabled : parsed.action === "on";
        mode.enabled = nextOn;
        sessionOverrides.delete(name);
        changes.push(`${name}=${nextOn ? "ON" : "OFF"}`);
        if (nextOn) {
          const body = loadModeBody(mode);
          lastCustomType = `${RULES_PREFIX}${name}`;
          if (body) blocks.push(formatModeActive(mode, body));
        } else {
          lastCustomType = `${DISABLED_PREFIX}${name}`;
          blocks.push(formatModeOff(name));
        }
      }
      registry.activeProfile = null;
      saveRegistry(registry);
      updateStatus(ctx, registry);
      if (sendViaMessage) syncContext(ctx, registry);
      const notice = `Updated modes: ${changes.join(", ")}`;
      blocks.push(`The user updated persistent global modes: ${changes.join(", ")}. Confirm in one short line.`);
      return { customType: lastCustomType, notice, content: blocks.join("\n\n") };
    }

    const name = parsed.target!;
    const mode = registry.modes[name];
    if (parsed.action === "status") {
      const { effective, configPath } = resolveEffectiveStates(registry, cwd);
      const state = effective.get(name) ? "ON" : "OFF";
      const src = configPath && effective.get(name) !== Boolean(mode.enabled) ? ` (project override: ${configPath})` : "";
      return {
        customType: STATUS_MSG_TYPE,
        notice: `${name}: ${state}${src}`,
        content: `The user checked \`${name}\` mode status. \`${name}\` mode is ${state}${src}. Report this in one short line.`,
      };
    }

    const action = parsed.action === "toggle" ? (mode.enabled ? "off" : "on") : parsed.action;

    if (action === "on") {
      mode.enabled = true;
      registry.activeProfile = null;
      sessionOverrides.delete(name);
      saveRegistry(registry);
      updateStatus(ctx, registry);
      if (sendViaMessage) syncContext(ctx, registry);
      const body = loadModeBody(mode);
      const confirm = `The user turned \`${name}\` mode ON globally and persistently across all providers. Confirm in one short line.`;
      return {
        customType: `${RULES_PREFIX}${name}`,
        notice: `${name} enabled globally`,
        content: body ? `${confirm}\n\n${formatModeActive(mode, body)}` : confirm,
      };
    }

    if (action === "off") {
      mode.enabled = false;
      registry.activeProfile = null;
      sessionOverrides.delete(name);
      saveRegistry(registry);
      updateStatus(ctx, registry);
      if (sendViaMessage) syncContext(ctx, registry);
      return {
        customType: `${DISABLED_PREFIX}${name}`,
        notice: `${name} disabled globally`,
        content: `${formatModeOff(name)}\n\nThe user turned \`${name}\` mode OFF globally and persistently across all providers. Confirm in one short line.`,
      };
    }

    if (action === "session-on") {
      sessionOverrides.set(name, true);
      updateStatus(ctx, registry);
      if (sendViaMessage) syncContext(ctx, registry);
      const body = loadModeBody(mode);
      const confirm = `The user enabled \`${name}\` mode for this session. Confirm in one short line.`;
      return {
        customType: `${RULES_PREFIX}${name}`,
        notice: `${name} enabled (this session only)`,
        content: body ? `${confirm}\n\n${formatModeActive(mode, body)}` : confirm,
      };
    }

    sessionOverrides.set(name, false);
    updateStatus(ctx, registry);
    if (sendViaMessage) syncContext(ctx, registry);
    return {
      customType: `${DISABLED_PREFIX}${name}`,
      notice: `${name} paused (this session only)`,
      content: `${formatModeOff(name)}\n\nThe user paused \`${name}\` mode for this session only (the global state was not changed). Confirm in one short line.`,
    };
  };

  pi.registerCommand?.("modes", {
    description: "Inspect or toggle t3-modes: status | on|off <name|all> | profile list|use|save <name>",
    handler: async (args: string, ctx: any) => {
      const registry = loadRegistry();
      const parts = (args || "").trim().split(/\s+/).filter(Boolean);
      const first = (parts[0] || "status").toLowerCase();
      if (first === "profile") {
        const sub = (parts[1] || "list").toLowerCase();
        const target = parts[2]?.toLowerCase();
        if (!["list", "use", "save"].includes(sub)) {
          notify(ctx, "Usage: /modes profile [list|use|save] [name]", "warning");
          return;
        }
        const res = executeCommand({ kind: "profile", action: sub, target }, registry, ctx, true);
        notify(ctx, res.notice, "info");
        return;
      }
      if (first === "use") {
        const res = executeCommand({ kind: "profile", action: "use", target: parts[1]?.toLowerCase() }, registry, ctx, true);
        notify(ctx, res.notice, "info");
        return;
      }
      if (!["status", "list", "on", "off", "toggle"].includes(first)) {
        notify(ctx, "Usage: /modes [status|list|on|off|toggle|use|profile] [name|all]", "warning");
        return;
      }
      const res = executeCommand({ kind: "modes", action: first, target: parts[1]?.toLowerCase() }, registry, ctx, true);
      notify(ctx, res.notice, "info");
    },
  });

  pi.registerCommand?.("profile", {
    description: "Switch or list t3-modes profiles: /profile <name> | list | save <name>",
    handler: async (args: string, ctx: any) => {
      const registry = loadRegistry();
      const parts = (args || "").trim().split(/\s+/).filter(Boolean);
      const first = (parts[0] || "list").toLowerCase();
      const parsed =
        first === "list"
          ? { kind: "profile" as const, action: "list" }
          : first === "use" || first === "save"
            ? { kind: "profile" as const, action: first, target: parts[1]?.toLowerCase() }
            : { kind: "profile" as const, action: "use", target: first };
      const res = executeCommand(parsed, registry, ctx, true);
      notify(ctx, res.notice, "info");
    },
  });

  pi.on?.("input", async (event: any, ctx: any) => {
    const registry = loadRegistry();
    const { effective } = resolveEffectiveStates(registry, resolveCwd(ctx));
    const parsed = parseCommand(String(event?.text ?? ""), registry, effective);
    if (!parsed) return { action: "continue" };

    if (ctx?.hasUI) {
      const res = executeCommand(parsed, registry, ctx, true);
      notify(ctx, res.notice, "info");
      return { action: "handled" };
    }
    return { action: "continue" };
  });

  pi.on?.("before_agent_start", async (event: any, ctx: any) => {
    const registry = loadRegistry();
    const { effective } = resolveEffectiveStates(registry, resolveCwd(ctx));
    const parsed = parseCommand(String(event?.prompt ?? ""), registry, effective);
    if (parsed) {
      const res = executeCommand(parsed, registry, ctx, false);
      return {
        message: {
          customType: res.customType,
          display: false,
          content: res.content,
        },
      };
    }

    updateStatus(ctx, registry);
    const live = injectedModeStates(ctx);
    const activeNames = new Set<string>();
    const pending: Array<{ customType: string; content: string }> = [];

    for (const mode of orderedModes(registry)) {
      activeNames.add(mode.name);
      const want = effectiveForMode(mode.name, effective);
      const isInjected = live.get(mode.name) === true;

      if (want && !isInjected) {
        const body = loadModeBody(mode);
        if (body) {
          pending.push({
            customType: `${RULES_PREFIX}${mode.name}`,
            content: formatModeActive(mode, body),
          });
        }
      } else if (!want && isInjected) {
        pending.push({
          customType: `${DISABLED_PREFIX}${mode.name}`,
          content: formatModeOff(mode.name),
        });
      }
    }

    for (const [name, isInjected] of live.entries()) {
      if (!activeNames.has(name) && isInjected) {
        pending.push({
          customType: `${DISABLED_PREFIX}${name}`,
          content: formatModeOff(name),
        });
      }
    }

    if (pending.length === 0) return undefined;
    if (pending.length === 1) {
      return {
        message: {
          customType: pending[0].customType,
          display: false,
          content: pending[0].content,
        },
      };
    }

    for (const item of pending.slice(0, -1)) {
      pi.sendMessage?.(
        { customType: item.customType, content: item.content, display: false },
        { triggerTurn: false },
      );
    }
    const last = pending[pending.length - 1];
    return {
      message: {
        customType: last.customType,
        display: false,
        content: last.content,
      },
    };
  });

  pi.on?.("session_start", async (_event: any, ctx: any) => {
    sessionOverrides.clear();
    const registry = loadRegistry();
    updateStatus(ctx, registry);
    syncContext(ctx, registry);
  });

  pi.on?.("session_tree", async (_event: any, ctx: any) => {
    const registry = loadRegistry();
    updateStatus(ctx, registry);
    syncContext(ctx, registry);
  });

  pi.on?.("session_compact", async (_event: any, ctx: any) => {
    const registry = loadRegistry();
    updateStatus(ctx, registry);
    syncContext(ctx, registry);
  });
}
