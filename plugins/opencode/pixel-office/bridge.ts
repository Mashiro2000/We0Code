import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { createHash } from "node:crypto"

import type { Plugin } from "@opencode-ai/plugin"

type AgentKind = "subagent" | "teammate"
type AgentStatus = "active" | "idle" | "waiting"

type JsonObject = Record<string, unknown>

interface AgentRecord {
  id: number
  sessionId: string
  parentSessionId: string
  label: string
  folderName?: string
  persistent: boolean
  kind: AgentKind
  createdAt: string
  updatedAt: string
  status: AgentStatus | null
  mode?: string
  permissionWaiting: boolean
  messageSentCount: number
  messageReceivedCount: number
  lastMessageDirection?: "sent" | "received"
  lastMessageSummary?: string
  lastMessageType?: string
  meta: JsonObject
}

interface BridgeFiles {
  baseDir: string
  eventsPath: string
  statePath: string
  manifestPath: string
}

const SUBAGENT_TITLE_RE = /^(.*) \(@([^)]+) subagent\)$/
const TEAMMATE_TITLE_RE = /^(.*) \(([^@)]+)@([^)]+) teammate\)$/

function asRecord(value: unknown): JsonObject {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as JsonObject) : {}
}

function asString(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined
}

function pickString(value: JsonObject, keys: string[]): string | undefined {
  for (const key of keys) {
    const found = asString(value[key])
    if (found) return found
  }
  return undefined
}

function stableAgentId(sessionId: string): number {
  const digest = createHash("sha1").update(sessionId).digest()
  const raw = digest.readUInt32BE(0) & 0x7fffffff
  return raw === 0 ? 1 : raw
}

function projectKey(worktree: string): string {
  const base = path.basename(worktree).replace(/[^a-zA-Z0-9._-]+/g, "-") || "project"
  const hash = createHash("sha1").update(worktree).digest("hex").slice(0, 8)
  return `${base}-${hash}`
}

function resolveBridgeFiles(worktree: string): BridgeFiles {
  const configured = process.env.WE0_PIXEL_OFFICE_DIR?.trim()
  const baseDir = configured || path.join(os.homedir(), ".we0claw", "pixel-office", projectKey(worktree))
  return {
    baseDir,
    eventsPath: path.join(baseDir, "events.jsonl"),
    statePath: path.join(baseDir, "state.json"),
    manifestPath: path.join(baseDir, "manifest.json"),
  }
}

class PixelOfficeStore {
  private readonly agentsBySessionId = new Map<string, AgentRecord>()
  private sequence = 0

  constructor(
    private readonly files: BridgeFiles,
    private readonly context: {
      directory: string
      worktree: string
      project: JsonObject
    },
  ) {
    fs.mkdirSync(files.baseDir, { recursive: true })
    fs.writeFileSync(files.eventsPath, "", "utf-8")
    this.writeManifest()
    this.writeState()
  }

  getAgent(sessionId: string): AgentRecord | undefined {
    return this.agentsBySessionId.get(sessionId)
  }

  upsertAgent(agent: AgentRecord, reason: string): void {
    const current = this.agentsBySessionId.get(agent.sessionId)
    const next: AgentRecord = current
      ? {
          ...current,
          ...agent,
          meta: { ...current.meta, ...agent.meta },
          updatedAt: new Date().toISOString(),
        }
      : agent

    this.agentsBySessionId.set(next.sessionId, next)
    if (!current) {
      this.emit({
        type: "agentCreated",
        id: next.id,
        sessionId: next.sessionId,
        parentSessionId: next.parentSessionId,
        persistent: next.persistent,
        kind: next.kind,
        label: next.label,
        folderName: next.folderName,
        reason,
      })
    }
    this.writeState()
  }

  setMode(sessionId: string, mode: string, agent: string | undefined, reason: string): void {
    const current = this.agentsBySessionId.get(sessionId)
    if (!current) return

    const next: AgentRecord = {
      ...current,
      mode,
      updatedAt: new Date().toISOString(),
      meta: {
        ...current.meta,
        mode,
        ...(agent ? { agent } : {}),
      },
    }
    this.agentsBySessionId.set(sessionId, next)
    this.emit({
      type: "agentModeChanged",
      id: next.id,
      sessionId: next.sessionId,
      mode,
      agent,
      reason,
    })
    this.writeState()
  }

  setStatus(sessionId: string, status: AgentStatus, reason: string): void {
    const current = this.agentsBySessionId.get(sessionId)
    if (!current) return

    const next: AgentRecord = {
      ...current,
      status,
      updatedAt: new Date().toISOString(),
      permissionWaiting: status === "active" ? false : current.permissionWaiting,
    }
    this.agentsBySessionId.set(sessionId, next)

    if (current.permissionWaiting && status === "active") {
      this.emit({
        type: "agentToolPermissionClear",
        id: next.id,
        sessionId: next.sessionId,
        reason: `${reason}.permission-clear`,
      })
    }

    this.emit({
      type: "agentStatus",
      id: next.id,
      sessionId: next.sessionId,
      status,
      reason,
    })
    this.writeState()
  }

  setPermissionWaiting(sessionId: string, waiting: boolean, reason: string): void {
    const current = this.agentsBySessionId.get(sessionId)
    if (!current || current.permissionWaiting === waiting) return

    const next: AgentRecord = {
      ...current,
      permissionWaiting: waiting,
      updatedAt: new Date().toISOString(),
    }
    this.agentsBySessionId.set(sessionId, next)

    this.emit({
      type: waiting ? "agentToolPermission" : "agentToolPermissionClear",
      id: next.id,
      sessionId: next.sessionId,
      reason,
    })
    this.writeState()
  }

  closeAgent(sessionId: string, reason: string): void {
    const current = this.agentsBySessionId.get(sessionId)
    if (!current) return

    this.agentsBySessionId.delete(sessionId)
    this.emit({
      type: "agentClosed",
      id: current.id,
      sessionId: current.sessionId,
      reason,
    })
    this.writeState()
  }

  noteTeamMessage(payload: {
    direction: "sent" | "received"
    teamName?: string
    agentName?: string
    summary?: string
    messageType?: string
    reason: string
    raw: JsonObject
  }): void {
    const matches = Array.from(this.agentsBySessionId.values()).filter((agent) => {
      const meta = asRecord(agent.meta)
      const teamName = pickString(meta, ["teamName", "team_name"])
      const teammateName = pickString(meta, ["teammateName", "teammate_name"]) || agent.folderName
      if (!payload.teamName || !payload.agentName) return false
      return teamName === payload.teamName && teammateName === payload.agentName
    })

    for (const agent of matches) {
      const next: AgentRecord = {
        ...agent,
        updatedAt: new Date().toISOString(),
        messageSentCount: agent.messageSentCount + (payload.direction === "sent" ? 1 : 0),
        messageReceivedCount: agent.messageReceivedCount + (payload.direction === "received" ? 1 : 0),
        lastMessageDirection: payload.direction,
        lastMessageSummary: payload.summary,
        lastMessageType: payload.messageType,
      }
      this.agentsBySessionId.set(agent.sessionId, next)
    }

    this.emit({
      type: payload.direction === "sent" ? "teamMessageSent" : "teamMessageReceived",
      ...payload.raw,
      reason: payload.reason,
    })
    this.writeState()
  }

  private emit(message: JsonObject): void {
    const payload = {
      seq: ++this.sequence,
      ts: new Date().toISOString(),
      ...message,
    }
    fs.appendFileSync(this.files.eventsPath, `${JSON.stringify(payload)}\n`, "utf-8")
  }

  private writeManifest(): void {
    const manifest = {
      version: 1,
      generatedAt: new Date().toISOString(),
      project: this.context.project,
      directory: this.context.directory,
      worktree: this.context.worktree,
      eventsPath: this.files.eventsPath,
      statePath: this.files.statePath,
    }
    fs.writeFileSync(this.files.manifestPath, JSON.stringify(manifest, null, 2), "utf-8")
  }

  private writeState(): void {
    const state = {
      version: 1,
      updatedAt: new Date().toISOString(),
      sequence: this.sequence,
      project: this.context.project,
      directory: this.context.directory,
      worktree: this.context.worktree,
      agents: Array.from(this.agentsBySessionId.values()).sort((a, b) => a.id - b.id),
    }
    fs.writeFileSync(this.files.statePath, JSON.stringify(state, null, 2), "utf-8")
  }
}

function buildAgentFromSessionInfo(info: JsonObject): AgentRecord | null {
  const sessionId = pickString(info, ["id"])
  const parentSessionId = pickString(info, ["parentID", "parentId"])
  const title = pickString(info, ["title"])
  if (!sessionId || !parentSessionId || !title) return null

  const teammateMatch = title.match(TEAMMATE_TITLE_RE)
  if (teammateMatch) {
    const [, description, teammateName, teamName] = teammateMatch
    const now = new Date().toISOString()
    return {
      id: stableAgentId(sessionId),
      sessionId,
      parentSessionId,
      label: description.trim() || `${teammateName}@${teamName}`,
      folderName: teammateName,
      persistent: true,
      kind: "teammate",
      createdAt: now,
      updatedAt: now,
      status: null,
      permissionWaiting: false,
      mode: teamName ? "default" : undefined,
      messageSentCount: 0,
      messageReceivedCount: 0,
      meta: {
        description: description.trim(),
        teammateName,
        teamName,
        mode: "default",
      },
    }
  }

  const subagentMatch = title.match(SUBAGENT_TITLE_RE)
  if (subagentMatch) {
    const [, description, agentType] = subagentMatch
    const now = new Date().toISOString()
    return {
      id: stableAgentId(sessionId),
      sessionId,
      parentSessionId,
      label: description.trim() || `@${agentType}`,
      folderName: agentType,
      persistent: false,
      kind: "subagent",
      createdAt: now,
      updatedAt: now,
      status: null,
      permissionWaiting: false,
      messageSentCount: 0,
      messageReceivedCount: 0,
      meta: {
        description: description.trim(),
        agentType,
      },
    }
  }

  return null
}

function buildAgentFromToolResult(input: JsonObject, output: JsonObject): AgentRecord | null {
  if (pickString(input, ["tool"]) !== "Agent") return null

  const args = asRecord(input.args)
  const metadata = asRecord(output.metadata)
  const sessionId = pickString(metadata, ["sessionId", "sessionID"])
  const parentSessionId = pickString(input, ["sessionID", "sessionId"])
  if (!sessionId || !parentSessionId) return null

  const persistent = Boolean(metadata.persistent)
  const description =
    pickString(args, ["description"]) ||
    pickString(output, ["title"]) ||
    (persistent ? "Team agent" : "Subagent")

  const teammateName = pickString(metadata, ["teammate_name", "teammateName"])
  const teamName = pickString(metadata, ["team_name", "teamName"])
  const agentType =
    pickString(metadata, ["agent_type", "agentType"]) ||
    pickString(args, ["subagent_type", "subagentType"])

  const now = new Date().toISOString()
  return {
    id: stableAgentId(sessionId),
    sessionId,
    parentSessionId,
    label: description,
    folderName: persistent ? teammateName || teamName || "teammate" : agentType || "subagent",
    persistent,
    kind: persistent ? "teammate" : "subagent",
    createdAt: now,
    updatedAt: now,
    status: null,
    messageSentCount: 0,
    messageReceivedCount: 0,
    permissionWaiting: false,
    meta: {
      description,
      ...(teammateName ? { teammateName } : {}),
      ...(teamName ? { teamName } : {}),
      ...(agentType ? { agentType } : {}),
      ...(metadata.model ? { model: metadata.model } : {}),
    },
  }
}

function buildAgentFromRuntimeSpawned(properties: JsonObject): AgentRecord | null {
  const sessionId = pickString(properties, ["sessionID", "sessionId"])
  const parentSessionId = pickString(properties, ["parentSessionID", "parentSessionId"])
  const kind = pickString(properties, ["kind"])
  const description = pickString(properties, ["description"])
  const title = pickString(properties, ["title"])
  if (!sessionId || !parentSessionId || !kind || !description || !title) return null

  const teammateName = pickString(properties, ["teammateName", "teammate_name"])
  const teamName = pickString(properties, ["teamName", "team_name"])
  const agentType = pickString(properties, ["agentType", "agent_type"])
  const persistent = Boolean(properties.persistent)
  const now = new Date().toISOString()

  return {
    id: stableAgentId(sessionId),
    sessionId,
    parentSessionId,
    label: description,
    folderName: persistent ? teammateName || teamName || "teammate" : agentType || "subagent",
    persistent,
    kind: kind === "teammate" ? "teammate" : "subagent",
    createdAt: now,
    updatedAt: now,
    status: null,
    mode: persistent ? pickString(properties, ["mode"]) : undefined,
    messageSentCount: 0,
    messageReceivedCount: 0,
    permissionWaiting: false,
    meta: {
      title,
      description,
      ...(teammateName ? { teammateName } : {}),
      ...(teamName ? { teamName } : {}),
      ...(agentType ? { agentType } : {}),
      ...(properties.mode ? { mode: properties.mode } : {}),
      ...(typeof properties.planModeRequired === "boolean"
        ? { planModeRequired: properties.planModeRequired }
        : {}),
      ...(properties.color ? { color: properties.color } : {}),
      ...(properties.model ? { model: properties.model } : {}),
    },
  }
}

export const PixelOfficeBridge: Plugin = async ({ directory, worktree, project }) => {
  const resolvedDirectory = directory || worktree || process.cwd()
  const resolvedWorktree = worktree || resolvedDirectory
  const store = new PixelOfficeStore(resolveBridgeFiles(resolvedWorktree), {
    directory: resolvedDirectory,
    worktree: resolvedWorktree,
    project: asRecord(project),
  })

  return {
    "tool.execute.after": async (input, output) => {
      const agent = buildAgentFromToolResult(asRecord(input), asRecord(output))
      if (!agent) return
      store.upsertAgent(agent, "tool.execute.after")
    },
    event: async (input) => {
      const event = asRecord(input?.event)
      const type = pickString(event, ["type"])
      const properties = asRecord(event.properties)
      if (!type) return
      const sessionId = pickString(properties, ["sessionID", "sessionId"])

      if (type === "agent.runtime.spawned") {
        const agent = buildAgentFromRuntimeSpawned(properties)
        if (agent) {
          store.upsertAgent(agent, "agent.runtime.spawned")
        }
        return
      }

      if (type === "agent.runtime.closed") {
        if (sessionId) {
          store.closeAgent(sessionId, "agent.runtime.closed")
        }
        return
      }

      if (type === "agent.runtime.mode_changed") {
        if (sessionId) {
          store.setMode(
            sessionId,
            pickString(properties, ["mode"]) || "default",
            pickString(properties, ["agent"]),
            "agent.runtime.mode_changed",
          )
        }
        return
      }

      if (type === "team.message.sent") {
        store.noteTeamMessage({
          direction: "sent",
          teamName: pickString(properties, ["teamName", "team_name"]),
          agentName: pickString(properties, ["fromAgent", "from_agent"]),
          summary: pickString(properties, ["summary"]),
          messageType: pickString(properties, ["messageType", "message_type"]),
          reason: "team.message.sent",
          raw: {
            messageId: pickString(properties, ["messageID", "messageId"]),
            teamName: pickString(properties, ["teamName", "team_name"]),
            recipientAgent: pickString(properties, ["recipientAgent", "recipient_agent"]),
            fromAgent: pickString(properties, ["fromAgent", "from_agent"]),
            summary: pickString(properties, ["summary"]),
            messageType: pickString(properties, ["messageType", "message_type"]),
          },
        })
        return
      }

      if (type === "team.message.received") {
        store.noteTeamMessage({
          direction: "received",
          teamName: pickString(properties, ["teamName", "team_name"]),
          agentName: pickString(properties, ["recipientAgent", "recipient_agent"]),
          summary: pickString(properties, ["summary"]),
          messageType: pickString(properties, ["messageType", "message_type"]),
          reason: "team.message.received",
          raw: {
            messageId: pickString(properties, ["messageID", "messageId"]),
            sessionId: pickString(properties, ["sessionID", "sessionId"]),
            teamName: pickString(properties, ["teamName", "team_name"]),
            recipientAgent: pickString(properties, ["recipientAgent", "recipient_agent"]),
            fromAgent: pickString(properties, ["fromAgent", "from_agent"]),
            delivery: pickString(properties, ["delivery"]),
            summary: pickString(properties, ["summary"]),
            messageType: pickString(properties, ["messageType", "message_type"]),
          },
        })
        return
      }

      if (type === "session.created") {
        const agent = buildAgentFromSessionInfo(asRecord(properties.info))
        if (agent) {
          store.upsertAgent(agent, "session.created")
        }
        return
      }

      if (!sessionId) return

      if (type === "session.status") {
        const status = pickString(asRecord(properties.status), ["type"])
        if (!status) return
        if (status === "busy" || status === "retry") {
          store.setStatus(sessionId, "active", `session.status.${status}`)
          return
        }
        if (status === "idle") {
          const agent = store.getAgent(sessionId)
          if (!agent) return
          if (agent.persistent) {
            store.setStatus(sessionId, "idle", "session.status.idle")
          } else {
            store.closeAgent(sessionId, "session.status.idle")
          }
        }
        return
      }

      if (type === "permission.asked") {
        store.setPermissionWaiting(sessionId, true, "permission.asked")
        return
      }

      if (type === "permission.replied") {
        store.setPermissionWaiting(sessionId, false, "permission.replied")
        return
      }

      if (type === "session.deleted") {
        store.closeAgent(sessionId, "session.deleted")
      }
    },
  }
}

export default PixelOfficeBridge
