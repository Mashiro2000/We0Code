! function() {
    try {
        ("undefined" != typeof window ? window : "undefined" != typeof global ? global : "undefined" != typeof globalThis ? globalThis : "undefined" != typeof self ? self : {}).SENTRY_RELEASE = {
            id: "alma@0.0.694"
        }
    } catch (o) {}
}();
try {
    (e = (new(o = "undefined" != typeof window ? window : "undefined" != typeof global ? global : "undefined" != typeof globalThis ? globalThis : "undefined" != typeof self ? self : {}).Error).stack) && (o.o = o.o || {}, o.o[e] = "3a36c03f-01a0-4444-9c11-16173c3791ce", o.t = "sentry-dbid-3a36c03f-01a0-4444-9c11-16173c3791ce")
} catch (o) {}
var o, e;
import * as t from "fs";
import * as n from "path";
import * as i from "os";
import {
    o as r,
    l as s,
    u as a,
    c,
    g as l,
    e as d,
    d as u,
    a as p
} from "../index.js";
import "electron";
import "node:path";
import "node:child_process";
import "node:url";
import "node:module";
import "fix-path";
import "express";
import "jszip";
import "url";
import "child_process";
import "cors";
import "mammoth";
import "@ai-sdk/openai";
import "@ai-sdk/anthropic";
import "@ai-sdk/google";
import "@ai-sdk/openai-compatible";
import "@aihubmix/ai-sdk-provider";
import "@openrouter/ai-sdk-provider";
import "@ai-sdk/deepseek";
import "@ai-sdk/azure";
import "@mcpc-tech/acp-ai-provider";
import "ai";
import "@ai-sdk-tool/parser";
import "ws";
import "http";
import "net";
import "node:crypto";
import "zod";
import "openai";
import "module";
import "drizzle-orm/better-sqlite3";
import "drizzle-orm";
import "image-size";
import "drizzle-orm/sqlite-core";
import "node:process";
import "node:fs";
import "jieba-wasm";
import "undici";
import "dns";
import "socks";
import "node:os";
import "node:async_hooks";
import "fs/promises";
import "crypto";
import "yaml";
import "node:fs/promises";
import "node:perf_hooks";
import "fast-glob";
import "events";
import "@modelcontextprotocol/sdk/client/index.js";
import "@modelcontextprotocol/sdk/client/stdio.js";
import "@modelcontextprotocol/sdk/client/streamableHttp.js";
import "@modelcontextprotocol/sdk/client/sse.js";
import "@modelcontextprotocol/sdk/types.js";
import "@modelcontextprotocol/sdk/client/auth.js";
import "@modelcontextprotocol/sdk/server/auth/errors.js";
import "node:zlib";
import "node:util";
import "font-list";
import "best-effort-json-parser";
import "discord.js";
import "@larksuiteoapi/node-sdk";
import "croner";
import "node-pty";
import "node:net";
import "node:http";
import "node:https";
import "unique-names-generator";
import "@sentry/electron/main";

function m(o) {}
let f = null;

function g(o) {
    f = o
}
const $ = new Map;

function k(o, e, t) {
    const n = $.get(o);
    if (!n) return;
    $.delete(o);
    const i = E(),
        r = i.find(o => o.id === n.missionId);
    if (!r) return;
    const s = r.goals.find(o => o.id === n.goalId);
    s && (e ? (s.status = "done", s.note = `Completed by Alma chat takeover: ${(t||"Done").substring(0,150)}`, A(r, `Goal #${s.id} completed via Alma chat takeover (thread ${o.substring(0,8)})`, "goal-done"), console.log(`[MissionExecutor] ✅ Goal #${s.id} of ${r.id} completed via chat takeover`)) : (s.status = "blocked", s.note = `Failed even with Alma chat takeover: ${(t||"Unknown error").substring(0,150)}`, A(r, `Goal #${s.id} failed via Alma chat takeover — blocked`, "goal-blocked"), console.log(`[MissionExecutor] 🔴 Goal #${s.id} of ${r.id} failed chat takeover — blocked`)), r.goals.every(o => "done" === o.status) && r.goals.length > 0 && (r.status = "completed", r.completedAt = (new Date).toISOString(), r.summary = `All ${r.goals.length} goals completed`, A(r, "Mission auto-completed — all goals done", "mission-complete")), G(i), F())
}
const h = 1,
    y = 2,
    b = 9e5,
    v = 1,
    M = new Map;
async function x(o) {
    let e, t;
    if (o.includes(":")) {
        const n = o.indexOf(":");
        e = o.substring(0, n), t = o.substring(n + 1)
    } else {
        t = o;
        const n = u.getSqlite();
        if (!n) return null;
        const i = n.prepare("SELECT id FROM providers\n                 WHERE enabled = 1 AND api_key != '' AND api_key != 'dummy'\n                 AND (models LIKE ? OR available_models LIKE ?)\n                 LIMIT 1").get(`%${t}%`, `%${t}%`);
        if (!i) return console.error(`[MissionExecutor] No provider found for model: ${t}`), null;
        e = i.id
    }
    return console.log(`[MissionExecutor] Resolving model: provider=${e}, model=${t}`), await p(e, t)
}

function w() {
    return n.join(i.homedir(), ".config", "alma", "missions", "missions.json")
}

function E() {
    try {
        const o = w();
        return t.existsSync(o) ? JSON.parse(t.readFileSync(o, "utf-8")) : []
    } catch {
        return []
    }
}

function G(o) {
    try {
        const e = w(),
            i = n.dirname(e);
        t.existsSync(i) || t.mkdirSync(i, {
            recursive: !0
        }), t.writeFileSync(e, JSON.stringify(o, null, 2), "utf-8")
    } catch (e) {
        console.error("[MissionExecutor] Failed to write missions:", e)
    }
}

function A(o, e, t, n) {
    o.logs.push({
        text: e,
        at: (new Date).toISOString(),
        ...t ? {
            type: t
        } : {},
        ...n ? {
            agent: n
        } : {}
    }), o.updatedAt = (new Date).toISOString()
}

function S(o) {
    return o.goals.find(e => {
        if ("pending" !== e.status) return !1;
        const t = o.agents.filter(o => String(o.goalId) === String(e.id)).length;
        return !(t > v + 1 && (e.status = "blocked", e.note = `Blocked after ${t} failed attempts`, console.log(`[MissionExecutor] 🚫 Goal #${e.id} blocked after ${t} attempts`), 1))
    })
}

function D(o) {
    const e = s();
    return o.agents.filter(o => {
        const t = e.find(e => e.id === o.taskId);
        return t && ("running" === t.status || "created" === t.status)
    }).length
}

function j(o, e) {
    const t = o.goals.filter(o => "done" === o.status).map(o => `  ✅ ${o.text}${o.note?` (${o.note})`:""}`).join("\n"),
        n = o.goals.filter(o => "pending" === o.status && o.id !== e.id).map(o => `  ⬜ ${o.text}`).join("\n");
    return `You are working on a mission: "${o.description}"\n\nMission ID: ${o.id}\n\n${t?`Already completed:\n${t}\n`:""}\nYOUR CURRENT TASK (Goal #${e.id}):\n  → ${e.text}\n\n${n?`Upcoming goals (not your responsibility yet):\n${n}\n`:""}\nInstructions:\n- Focus ONLY on completing Goal #${e.id}\n- When done, output a clear summary of what you accomplished\n- If you encounter a blocker, explain what's blocking you\n- Work in the project directory that makes sense for this task\n- Be thorough but efficient`
}
async function I(o, e) {
    const t = j(o, e),
        n = c(`[${o.id}] Goal #${e.id}: ${e.text.substring(0,80)}`, t, "coder"),
        i = l();
    o.agents.push({
        taskId: n.id,
        role: i,
        assignedAt: (new Date).toISOString(),
        goalId: e.id
    }), e.status = "in-progress", A(o, `Spawned agent ${n.id.substring(0,8)} for Goal #${e.id}: ${e.text.substring(0,80)}`, "agent-spawn", n.id);
    const r = await async function() {
        try {
            const o = u.getSettings();
            if (!o) return null;
            const e = JSON.parse(o.settingsData),
                t = e?.chat?.defaultModel;
            if (t) return await x(t);
            const n = e?.chat?.modelUsageHistory;
            if (n && Object.keys(n).length > 0) {
                const o = Object.entries(n).sort((o, e) => e[1] - o[1]);
                for (const [e] of o) {
                    console.log(`[MissionExecutor] Trying most recently used model: ${e}`);
                    const o = await x(e);
                    if (o) return o
                }
            }
            return console.error("[MissionExecutor] No default model and no usable model in usage history"), null
        } catch (o) {
            return console.error("[MissionExecutor] Failed to get default model:", o), null
        }
    }();
    if (!r) return e.status = "pending", o.agents.pop(), A(o, `Failed to start agent for Goal #${e.id} — no model available`, "agent-fail"), console.error(`[MissionExecutor] Failed to start agent for ${o.id} goal #${e.id} — no model`), !1;
    console.log(`[MissionExecutor] Got model, executing agent for ${o.id} goal #${e.id}`);
    try {
        d(n, r)
    } catch (s) {
        return e.status = "pending", o.agents.pop(), A(o, `Agent spawn crashed for Goal #${e.id}: ${s}`, "agent-fail"), console.error("[MissionExecutor] Agent spawn crashed:", s), !1
    }
    return console.log(`[MissionExecutor] 🚀 Spawned agent ${n.id.substring(0,8)} for ${o.id} goal #${e.id}`), !0
}
async function T() {
    const o = E();
    if (0 === o.length) return;
    let e = !1;
    for (const n of o) "pending" === n.status && (n.status = "active", A(n, "Auto-activated by mission executor", "auto-activate"), console.log(`[MissionExecutor] ▶️ Auto-activated mission ${n.id}`), e = !0);
    (function(o) {
        let e = !1;
        const t = s();
        for (const n of o)
            if ("active" === n.status) {
                for (const o of n.agents) {
                    const i = t.find(e => e.id === o.taskId);
                    if (i && "completed" === i.status && i.result) {
                        const t = o.goalId;
                        if (void 0 !== t) {
                            const o = n.goals.find(o => o.id === t);
                            if (o && "in-progress" === o.status) {
                                if (i.result.success) o.status = "done", o.note = (i.result.result || "Completed by agent").substring(0, 200), A(n, `Goal #${t} completed by agent ${i.id.substring(0,8)}`, "goal-done", i.id), console.log(`[MissionExecutor] ✅ Goal #${t} of ${n.id} completed`);
                                else {
                                    const e = `${n.id}:${t}`,
                                        r = M.get(e) || 0;
                                    if (r < v) o.status = "pending", o.note = `Retry ${r+1}: ${(i.result.error||"Failed").substring(0,100)}`, M.set(e, r + 1), A(n, `Goal #${t} failed, will retry (${r+1}/${v}): ${i.result.error?.substring(0,100)}`, "goal-retry", i.id), console.log(`[MissionExecutor] 🔄 Goal #${t} of ${n.id} failed, retrying`);
                                    else if (f && !o.note?.includes("[chat-takeover]")) {
                                        o.status = "in-progress", o.note = `[chat-takeover] Alma taking over after ${r+1} agent failures`, A(n, `Goal #${t} — agent retries exhausted, attempting Alma chat takeover`, "chat-takeover", i.id), console.log(`[MissionExecutor] 🧠 Goal #${t} of ${n.id} — Alma chat takeover`);
                                        const e = j(n, o);
                                        f({
                                            missionId: n.id,
                                            goalId: o.id,
                                            prompt: e,
                                            missionDescription: n.description
                                        }).then(e => {
                                            if (e) $.set(e.threadId, {
                                                missionId: n.id,
                                                goalId: o.id
                                            }), console.log(`[MissionExecutor] 🧠 Chat takeover thread ${e.threadId.substring(0,8)} for goal #${o.id}`);
                                            else {
                                                const e = E(),
                                                    i = e.find(o => o.id === n.id),
                                                    s = i?.goals.find(e => e.id === o.id);
                                                s && (s.status = "blocked", s.note = `Chat takeover failed to start after ${r+1} agent failures`, A(i, `Goal #${t} blocked — chat takeover failed to start`, "goal-blocked"), G(e))
                                            }
                                        }).catch(e => {
                                            console.error(`[MissionExecutor] Chat takeover error for goal #${t}:`, e);
                                            const i = E(),
                                                r = i.find(o => o.id === n.id),
                                                s = r?.goals.find(e => e.id === o.id);
                                            s && (s.status = "blocked", s.note = `Chat takeover error: ${String(e).substring(0,100)}`, A(r, `Goal #${t} blocked — chat takeover error`, "goal-blocked"), G(i))
                                        })
                                    } else o.status = "blocked", o.note = `Failed after ${r+1} attempts: ${(i.result.error||"Unknown error").substring(0,100)}`, A(n, `Goal #${t} blocked after ${r+1} failures`, "goal-blocked", i.id), console.log(`[MissionExecutor] 🔴 Goal #${t} of ${n.id} blocked`)
                                }
                                e = !0
                            }
                        }
                    }
                }
                n.goals.every(o => "done" === o.status) && n.goals.length > 0 && (n.status = "completed", n.completedAt = (new Date).toISOString(), n.summary = `All ${n.goals.length} goals completed automatically`, A(n, "Mission auto-completed — all goals done", "mission-complete"), console.log(`[MissionExecutor] 🎉 Mission ${n.id} auto-completed`), e = !0), n.goals.every(o => "done" === o.status || "blocked" === o.status) && n.goals.some(o => "blocked" === o.status) && (A(n, "All remaining goals are blocked — needs manual intervention", "mission-stalled"), console.log(`[MissionExecutor] ⚠️ Mission ${n.id} stalled — all goals done or blocked`))
            } return e
    })(o) && (e = !0),
    function(o) {
        let e = !1;
        const t = s();
        for (const n of o)
            if ("active" === n.status)
                for (const o of n.agents) {
                    const i = n.goals.find(e => String(e.id) === String(o.goalId));
                    if (!i || "in-progress" !== i.status && "active" !== i.status) continue;
                    if (i.note?.includes("[chat-takeover]")) continue;
                    const r = t.find(e => e.id === o.taskId);
                    if (!r) {
                        if (Date.now() - new Date(o.assignedAt).getTime() > 6e4) {
                            if (n.agents.some(e => {
                                    if (String(e.goalId) !== String(o.goalId) || e.taskId === o.taskId) return !1;
                                    const n = t.find(o => o.id === e.taskId);
                                    return "completed" === n?.status && n?.result?.success
                                })) continue;
                            i.status = "pending", A(n, `Orphan agent ${o.taskId.substring(0,8)} (goal #${i.id}) — task lost after restart, resetting goal`, "agent-orphan", o.taskId), console.log(`[MissionExecutor] 👻 Orphan agent ${o.taskId.substring(0,8)} on ${n.id} goal #${i.id} — resetting`), e = !0
                        }
                        continue
                    }
                    if ("running" !== r.status) continue;
                    const s = Date.now() - new Date(r.createdAt).getTime();
                    s > b && (a(r.id, {
                        success: !1,
                        result: "",
                        error: `Agent stuck for ${Math.round(s/6e4)} minutes — killed by executor`,
                        completedAt: (new Date).toISOString()
                    }), A(n, `Agent ${r.id.substring(0,8)} killed — stuck for ${Math.round(s/6e4)}min`, "agent-stuck", r.id), console.log(`[MissionExecutor] ⏰ Killed stuck agent ${r.id.substring(0,8)} on ${n.id}`), e = !0)
                }
        return e
    }(o) && (e = !0);
    const t = s().filter(o => "running" === o.status || "created" === o.status).length;
    for (const n of o) {
        if ("active" !== n.status) continue;
        if (t >= y) {
            console.log(`[MissionExecutor] Global agent limit reached (${t}/${y}), skipping ${n.id}`);
            break
        }
        if (D(n) >= h) continue;
        const o = S(n);
        o && await I(n, o) && (e = !0)
    }
    for (const n of o) {
        if ("active" !== n.status) continue;
        if (D(n) > 0) continue;
        const o = n.goals.filter(o => "pending" === o.status),
            t = n.goals.filter(o => "blocked" === o.status),
            i = n.goals.filter(o => "done" === o.status);
        if (0 === n.goals.filter(o => "in-progress" === o.status || "active" === o.status).length)
            if (0 === o.length && t.length > 0) console.log(`[MissionExecutor] ⚠️ Mission ${n.id} stalled — ${t.length} blocked, ${i.length}/${n.goals.length} done. Waiting for manual retry.`), A(n, `Mission stalled — ${t.length} goal(s) blocked, ${i.length}/${n.goals.length} completed. Use Retry button in Mission Control to resume.`, "warning"), e = !0;
            else if (o.length > 0 && !S(n)) {
            console.log(`[MissionExecutor] 🔄 Mission ${n.id} has ${o.length} pending goals but all exhausted — resetting retry counters`);
            for (const e of o) M.delete(`${n.id}:${e.id}`);
            A(n, `Reset retry counters for ${o.length} pending goals`, "retry-reset"), e = !0
        }
    }
    e && G(o)
}
let z = null,
    O = !1,
    R = !1;
async function C() {
    if (O) R = !0;
    else {
        O = !0;
        try {
            await T()
        } catch (o) {
            console.error("[MissionExecutor] Cycle failed:", o)
        } finally {
            O = !1, R && (R = !1, setTimeout(() => C(), 3e3))
        }
    }
}
let N = null;

function F() {
    N && clearTimeout(N), N = setTimeout(() => {
        N = null, console.log("[MissionExecutor] Event-triggered cycle"), C()
    }, 2e3)
}

function _() {
    z || (console.log("[MissionExecutor] Started — event-driven + 120s safety interval"), function() {
        const o = E(),
            e = s();
        let t = !1;
        for (const i of o)
            if ("active" === i.status) {
                for (const o of i.goals) "in-progress" !== o.status && "active" !== o.status || i.agents.filter(e => String(e.goalId) === String(o.id)).some(o => {
                    const t = e.find(e => e.id === o.taskId);
                    return t && ("running" === t.status || "created" === t.status)
                }) || (console.log(`[MissionExecutor] 🔧 Reconcile: goal #${o.id} of ${i.id} was in-progress with no live agent → pending`), o.status = "pending", o.note = (o.note || "") + " [reset after restart]", t = !0);
                for (const o of i.goals) M.delete(`${i.id}:${o.id}`)
            } t && G(o);
        const n = o.reduce((o, e) => o + e.goals.filter(o => o.note?.includes("[reset after restart]")).length, 0);
        console.log(`[MissionExecutor] Startup reconciliation: ${n} goals reset, retry counters cleared`)
    }(), r(o => {
        console.log(`[MissionExecutor] Task ${o.substring(0,8)} completed → triggering mission check`), F()
    }), setTimeout(() => C(), 5e3), z = setInterval(() => C(), 12e4))
}

function U(o, e) {
    const t = E(),
        n = t.find(e => e.id === o);
    if (!n) return {
        success: !1,
        error: "Mission not found"
    };
    const i = n.goals.find(o => String(o.id) === String(e));
    return i ? "blocked" !== i.status ? {
        success: !1,
        error: `Goal status is '${i.status}', only blocked goals can be retried`
    } : (i.status = "pending", i.note = (i.note || "") + " [manual retry]", M.delete(`${o}:${e}`), n.agents = n.agents.filter(o => String(o.goalId) !== String(e)), A(n, `Goal #${e} manually retried by user`, "goal-retry"), n.updatedAt = (new Date).toISOString(), "active" !== n.status && (n.status = "active", A(n, "Mission reactivated for manual retry")), G(t), F(), {
        success: !0
    }) : {
        success: !1,
        error: "Goal not found"
    }
}

function L(o) {
    const e = E(),
        t = e.find(e => e.id === o);
    if (!t) return {
        success: !1,
        error: "Mission not found"
    };
    if ("cancelled" !== t.status) return {
        success: !1,
        error: `Mission status is '${t.status}', only cancelled missions can be reactivated`
    };
    let n = 0;
    for (const i of t.goals) "blocked" === i.status && (i.status = "pending", i.note = (i.note || "") + " [reactivated]", M.delete(`${o}:${i.id}`), n++);
    return t.status = "active", t.summary = null, t.updatedAt = (new Date).toISOString(), t.completedAt = null, A(t, `Mission reactivated — ${n} blocked goal(s) reset to pending`, "mission-reactivate"), console.log(`[MissionExecutor] 🔄 Mission ${o} reactivated — ${n} goals reset`), G(e), F(), {
        success: !0,
        reactivated: n
    }
}
export {
    T as executeMissionCycle, k as onChatTakeoverComplete, L as reactivateMission, U as retryMissionGoal, g as setChatTakeoverCallback, m as setThreadNotifier, _ as startMissionExecutor, F as triggerMissionCheck
};