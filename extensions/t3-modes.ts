// Unified t3-modes extension for Pi and Oh My Pi (OMP), including `omp acp` in T3 Code.
// Zero external runtime imports so one file runs identically on both runtimes.
// Shares the single persistent registry at ~/.t3/modes/registry.json.
// @ts-nocheck

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

const STATUS_KEY = "t3-modes";
const RULES_PREFIX = "t3-mode-rules:";
const DISABLED_PREFIX = "t3-mode-disabled:";
const STATUS_MSG_TYPE = "t3-modes-status";

const T3_USER_REQUEST_RE =
  /<t3_code_instructions>[\s\S]*?<\/t3_code_instructions>[\s\S]*?<user_request>([\s\S]*?)<\/user_request>/i;
const MODES_CMD_RE =
  /^\s*[/$](?:t3-)?modes(?:\s+(status|list|on|off|toggle)(?:\s+([a-z0-9_-]+))?)?\s*$/i;
const DIRECT_CMD_RE =
  /^\s*[/$](?:skill:)?([a-z0-9_-]+)(?::[a-z0-9_-]+)?(?:\s+(on|off|toggle|status|stop|pause))?\s*$/i;

function modesHome(): string {
  return process.env.T3_MODES_HOME || join(homedir(), ".t3", "modes");
}

function registryPath(): string {
  return join(modesHome(), "registry.json");
}

function loadRegistry(): { version: number; modes: Record<string, any> } {
  const path = registryPath();
  if (!existsSync(path)) {
    return { version: 1, modes: {} };
  }
  try {
    const data = JSON.parse(readFileSync(path, "utf8"));
    if (data && typeof data === "object" && data.modes && typeof data.modes === "object") {
      return data;
    }
  } catch {
    // Fail open on malformed registry
  }
  return { version: 1, modes: {} };
}

function saveRegistry(data: { version: number; modes: Record<string, any> }): boolean {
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

function statusSummary(registry: { modes: Record<string, any> }): string {
  const list = orderedModes(registry);
  if (list.length === 0) return "No modes registered in t3-modes.";
  return `t3-modes status: ${list.map((m) => `${m.name}=${m.enabled ? "ON" : "OFF"}`).join(", ")}`;
}

export default function t3ModesExtension(pi: any) {
  const sessionOverrides = new Map<string, boolean>();

  const effectiveEnabled = (mode: any): boolean => {
    const override = sessionOverrides.get(mode.name);
    return override !== undefined ? override : Boolean(mode.enabled);
  };

  const updateStatus = (ctx: any, registry = loadRegistry()): void => {
    if (!ctx?.ui?.setStatus) return;
    const active = orderedModes(registry)
      .filter((m) => effectiveEnabled(m))
      .map((m) => m.name);
    if (active.length === 0) {
      ctx.ui.setStatus(STATUS_KEY, undefined);
      return;
    }
    const text = `MODES: ${active.join(", ")}`;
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
    const activeNames = new Set<string>();

    for (const mode of orderedModes(registry)) {
      activeNames.add(mode.name);
      const want = effectiveEnabled(mode);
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
    registry: { modes: Record<string, any> },
  ): { kind: "modes" | "mode"; action: string; target?: string } | undefined => {
    const prompt = unwrapPrompt(rawPrompt);
    if (!prompt) return undefined;

    const m = prompt.match(MODES_CMD_RE);
    if (m) {
      return {
        kind: "modes",
        action: (m[1] || "status").toLowerCase(),
        target: m[2] ? m[2].toLowerCase() : undefined,
      };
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
      if (phrases.some((p) => p.toLowerCase() === lower) && effectiveEnabled(mode)) {
        return { kind: "mode", action: "session-off", target: mode.name };
      }
    }

    return undefined;
  };

  const executeCommand = (
    parsed: { kind: "modes" | "mode"; action: string; target?: string },
    registry: { version: number; modes: Record<string, any> },
    ctx: any,
    sendViaMessage: boolean,
  ): { customType: string; content: string; notice: string } => {
    if (parsed.kind === "modes" && (parsed.action === "status" || parsed.action === "list")) {
      const summary = statusSummary(registry);
      return {
        customType: STATUS_MSG_TYPE,
        notice: summary,
        content: `The user checked t3-modes status. ${summary}. Report this concisely in one line.`,
      };
    }

    if (parsed.kind === "modes") {
      if (!parsed.target) {
        const summary = statusSummary(registry);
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
        const summary = statusSummary(registry);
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
      const state = mode.enabled ? "ON" : "OFF";
      return {
        customType: STATUS_MSG_TYPE,
        notice: `${name}: ${state}`,
        content: `The user checked \`${name}\` mode status. Global persistent \`${name}\` mode is ${state}. Report this in one short line.`,
      };
    }

    const action = parsed.action === "toggle" ? (mode.enabled ? "off" : "on") : parsed.action;

    if (action === "on") {
      mode.enabled = true;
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
    description: "Inspect or toggle persistent t3-modes: status | on <name|all> | off <name|all> | toggle <name>",
    handler: async (args: string, ctx: any) => {
      const registry = loadRegistry();
      const parts = (args || "").trim().split(/\s+/).filter(Boolean);
      const action = (parts[0] || "status").toLowerCase();
      const target = parts[1]?.toLowerCase();
      if (!["status", "list", "on", "off", "toggle"].includes(action)) {
        notify(ctx, "Usage: /modes [status|list|on|off|toggle] [name|all]", "warning");
        return;
      }
      const res = executeCommand({ kind: "modes", action, target }, registry, ctx, true);
      notify(ctx, res.notice, "info");
    },
  });

  pi.on?.("input", async (event: any, ctx: any) => {
    const registry = loadRegistry();
    const parsed = parseCommand(String(event?.text ?? ""), registry);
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
    const parsed = parseCommand(String(event?.prompt ?? ""), registry);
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
      const want = effectiveEnabled(mode);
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

    // Multiple mode deltas in one turn: send leading items via sendMessage and return the last.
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
