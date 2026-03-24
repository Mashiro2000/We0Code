const REFRESH_MS = 1200
const MAX_EVENTS = 80

const els = {
  subtitle: document.getElementById("subtitle"),
  error: document.getElementById("error"),
  stats: document.getElementById("stats"),
  room: document.getElementById("room"),
  roomMeta: document.getElementById("roomMeta"),
  feed: document.getElementById("feed"),
  eventMeta: document.getElementById("eventMeta"),
  liveLabel: document.getElementById("liveLabel"),
}

let lastSequence = 0

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;")
}

function relativeTime(value) {
  if (!value) return "unknown"
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return "unknown"
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000))
  if (seconds < 5) return "just now"
  if (seconds < 60) return `${seconds}s ago`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  return `${days}d ago`
}

function statCard(label, value) {
  return `
    <div class="stat">
      <div class="stat-label">${escapeHtml(label)}</div>
      <div class="stat-value">${escapeHtml(value)}</div>
    </div>
  `
}

function describeEvent(event) {
  if (!event || !event.type) return "Unknown event"
  switch (event.type) {
    case "agentCreated":
      return `${event.kind || "agent"} ${event.folderName || event.sessionId || event.id || ""} joined the room`
    case "agentClosed":
      return `runtime ${event.sessionId || event.id || ""} closed`
    case "agentStatus":
      return `${event.sessionId || event.id || ""} is now ${event.status || "unknown"}`
    case "agentToolPermission":
      return `${event.sessionId || event.id || ""} is waiting on permission`
    case "agentToolPermissionClear":
      return `${event.sessionId || event.id || ""} resumed after permission`
    case "agentModeChanged":
      return `${event.sessionId || event.id || ""} switched to ${event.mode || "default"}`
    case "teamMessageSent":
      return `${event.fromAgent || "agent"} sent ${event.messageType || "message"}`
    case "teamMessageReceived":
      return `${event.recipientAgent || "agent"} received ${event.messageType || "message"}`
    default:
      return JSON.stringify(event)
  }
}

function eventMeta(event) {
  const parts = []
  if (event.reason) parts.push(`reason=${event.reason}`)
  if (event.teamName) parts.push(`team=${event.teamName}`)
  if (event.delivery) parts.push(`delivery=${event.delivery}`)
  if (event.summary) parts.push(`summary=${event.summary}`)
  return parts.join(" | ")
}

function renderStats(state, events) {
  const agents = Array.isArray(state?.agents) ? state.agents : []
  const active = agents.filter((agent) => agent.status === "active").length
  const waiting = agents.filter((agent) => agent.permissionWaiting).length
  const teammates = agents.filter((agent) => agent.kind === "teammate").length
  const subagents = agents.filter((agent) => agent.kind === "subagent").length
  const messages = agents.reduce(
    (total, agent) => total + (agent.messageSentCount || 0) + (agent.messageReceivedCount || 0),
    0,
  )

  els.stats.innerHTML = [
    statCard("Workers", agents.length),
    statCard("Active", active),
    statCard("Waiting", waiting),
    statCard("Teammates", teammates),
    statCard("Messages", messages || events.length),
  ].join("")
}

function renderRoom(state) {
  const agents = Array.isArray(state?.agents) ? [...state.agents] : []
  agents.sort((left, right) => {
    const leftScore = (left.status === "active" ? 4 : 0) + (left.permissionWaiting ? 2 : 0) + (left.kind === "teammate" ? 1 : 0)
    const rightScore = (right.status === "active" ? 4 : 0) + (right.permissionWaiting ? 2 : 0) + (right.kind === "teammate" ? 1 : 0)
    return rightScore - leftScore || String(left.label || "").localeCompare(String(right.label || ""))
  })

  els.roomMeta.textContent = `${agents.length} runtime${agents.length === 1 ? "" : "s"}`

  if (!agents.length) {
    els.room.innerHTML = `
      <div class="empty">
        The room is empty for now.<br />
        Start a subagent or teammate and this viewer will populate from <code>state.json</code> automatically.
      </div>
    `
    return
  }

  els.room.innerHTML = `
    <div class="room-grid">
      ${agents.map((agent) => {
        const chips = [
          `<span class="chip ${escapeHtml(agent.kind || "")}">${escapeHtml(agent.kind || "runtime")}</span>`,
          `<span class="chip ${escapeHtml(agent.status || "idle")}">${escapeHtml(agent.status || "idle")}</span>`,
        ]
        if (agent.mode) {
          chips.push(`<span class="chip">${escapeHtml(agent.mode)}</span>`)
        }
        if (agent.permissionWaiting) {
          chips.push(`<span class="chip waiting">permission</span>`)
        }

        const summary = agent.lastMessageSummary
          ? `${agent.lastMessageDirection === "received" ? "inbox" : "outbox"}: ${agent.lastMessageSummary}`
          : "No recent team message"

        return `
          <article class="worker ${escapeHtml(agent.kind || "")} ${escapeHtml(agent.status || "idle")} ${agent.permissionWaiting ? "waiting" : ""}">
            <div class="scene">
              <div class="monitor"></div>
              <div class="bot">
                <div class="head"><span class="eye left"></span><span class="eye right"></span></div>
                <div class="body"></div>
                <div class="arm left"></div>
                <div class="arm right"></div>
                <div class="leg left"></div>
                <div class="leg right"></div>
              </div>
              <div class="desk"></div>
            </div>
            <div class="identity">
              <div>
                <div class="name">${escapeHtml(agent.label || agent.folderName || agent.sessionId || "worker")}</div>
                <div class="folder">${escapeHtml(agent.folderName || agent.sessionId || "")}</div>
              </div>
              <div class="chips">${chips.join("")}</div>
              <div class="message-line">
                <span>sent ${escapeHtml(agent.messageSentCount || 0)}</span>
                <span>recv ${escapeHtml(agent.messageReceivedCount || 0)}</span>
                <span>updated ${escapeHtml(relativeTime(agent.updatedAt))}</span>
              </div>
              <div class="summary">${escapeHtml(summary)}</div>
            </div>
          </article>
        `
      }).join("")}
    </div>
  `
}

function renderFeed(events) {
  const rows = [...events].reverse()
  els.eventMeta.textContent = `${rows.length} recent event${rows.length === 1 ? "" : "s"}`
  if (!rows.length) {
    els.feed.innerHTML = `<div class="event"><div class="event-body">No bridge events yet.</div></div>`
    return
  }
  els.feed.innerHTML = rows.map((event) => `
    <article class="event">
      <div class="event-top">
        <span class="event-type">${escapeHtml(event.type || "event")}</span>
        <span>${escapeHtml(relativeTime(event.ts))}</span>
      </div>
      <div class="event-body">${escapeHtml(describeEvent(event))}</div>
      <div class="event-meta">${escapeHtml(eventMeta(event))}</div>
    </article>
  `).join("")
}

function renderSubtitle(manifest, state) {
  const project = manifest?.project?.id || state?.project?.id || "unknown-project"
  const worktree = manifest?.worktree || state?.worktree || "unknown-worktree"
  const updatedAt = state?.updatedAt ? `Updated ${relativeTime(state.updatedAt)}` : "Waiting for first state write"
  els.subtitle.textContent = `${project} | ${worktree} | ${updatedAt}`
  els.liveLabel.textContent = state?.sequence > lastSequence ? "Bridge active" : "Polling bridge"
  lastSequence = Math.max(lastSequence, Number(state?.sequence || 0))
}

function setError(message) {
  if (!message) {
    els.error.hidden = true
    els.error.textContent = ""
    return
  }
  els.error.hidden = false
  els.error.textContent = message
}

async function fetchJson(path) {
  const response = await fetch(path, { cache: "no-store" })
  if (!response.ok) {
    throw new Error(`${path} -> ${response.status}`)
  }
  return response.json()
}

async function refresh() {
  try {
    const [manifest, state, events] = await Promise.all([
      fetchJson("/api/manifest"),
      fetchJson("/api/state"),
      fetchJson(`/api/events?limit=${MAX_EVENTS}`),
    ])
    setError("")
    renderSubtitle(manifest, state)
    renderStats(state, events)
    renderRoom(state)
    renderFeed(events)
  } catch (error) {
    setError(error?.message || String(error))
  }
}

refresh()
setInterval(refresh, REFRESH_MS)
