import {Console} from "node:console"
import {spawn} from "node:child_process"
import {pathToFileURL} from "node:url"
import readline from "node:readline"

const protocolWrite = process.stdout.write.bind(process.stdout)
const stderrWrite = process.stderr.write.bind(process.stderr)

// Keep stdout reserved for bridge JSON responses. Plugin-side stdout writes
// (for example OSC tab-title sequences) are redirected to stderr so they do
// not corrupt the line-delimited protocol stream.
process.stdout.write = (...args) => stderrWrite(...args)

globalThis.console = new Console({
    stdout: process.stderr,
    stderr: process.stderr,
    colorMode: false,
})

const SUPPORTED_HOOKS = new Set([
    "event",
    "chat.message",
    "chat.params",
    "chat.headers",
    "command.execute.before",
    "tool.execute.before",
    "tool.execute.after",
    "shell.env",
    "tool.definition",
    "experimental.chat.messages.transform",
    "experimental.chat.system.transform",
    "experimental.session.compacting",
    "experimental.text.complete",
])

let state = {
    hooks: {},
}

function respond(payload) {
    protocolWrite(`${JSON.stringify({ok: true, ...payload})}\n`)
}

function respondError(error) {
    protocolWrite(
        `${JSON.stringify({
            ok: false,
            error: serializeError(error),
        })}\n`,
    )
}

function serializeError(error) {
    if (error instanceof Error) {
        return {
            name: error.name,
            message: error.message,
            stack: error.stack,
        }
    }
    return {
        name: "Error",
        message: String(error),
    }
}

function hasSupportedHooks(value) {
    if (!value || typeof value !== "object") return false
    return Object.entries(value).some(
        ([key, candidate]) => isDispatchableHookName(key) && typeof candidate === "function",
    )
}

function isDispatchableHookName(name) {
    return SUPPORTED_HOOKS.has(name)
}

function createUnsupportedProxy(path) {
    const unsupported = async () => {
        throw new Error(`Unsupported opencode client API in agent-loop bridge: ${path}`)
    }
    return new Proxy(unsupported, {
        get(_target, prop) {
            if (prop === "then") return undefined
            return createUnsupportedProxy(`${path}.${String(prop)}`)
        },
        apply(target, thisArg, args) {
            return Reflect.apply(target, thisArg, args)
        },
    })
}

function createClientStub() {
    const base = {
        app: {
            log: async (...args) => {
                console.error("[plugin:client.app.log]", ...args)
            },
        },
    }
    return new Proxy(base, {
        get(target, prop, receiver) {
            if (Reflect.has(target, prop)) {
                return Reflect.get(target, prop, receiver)
            }
            return createUnsupportedProxy(`client.${String(prop)}`)
        },
    })
}

function shellEscape(value) {
    return `'${String(value).replace(/'/g, `'\\''`)}'`
}

function buildCommand(strings, values) {
    if (typeof strings === "string") return strings
    if (!Array.isArray(strings) || !Object.prototype.hasOwnProperty.call(strings, "raw")) {
        return String(strings ?? "")
    }
    let command = ""
    for (let index = 0; index < strings.length; index += 1) {
        command += strings[index]
        if (index < values.length) {
            command += shellEscape(values[index])
        }
    }
    return command
}

function createShell(defaultCwd, defaultEnv = {}, {throwOnError = true} = {}) {
    function shell(strings, ...values) {
        const command = buildCommand(strings, values)
        return runShell(command, {
            cwd: defaultCwd,
            env: defaultEnv,
            throwOnError,
        })
    }

    shell.cwd = (cwd) => createShell(cwd, defaultEnv, {throwOnError})
    shell.env = (env) => createShell(defaultCwd, {...defaultEnv, ...(env || {})}, {throwOnError})
    shell.raw = (command) => runShell(command, {cwd: defaultCwd, env: defaultEnv, throwOnError})
    shell.quiet = () => shell
    shell.nothrow = () => createShell(defaultCwd, defaultEnv, {throwOnError: false})

    return shell
}

function runShell(command, {cwd, env, throwOnError}) {
    return new Promise((resolve, reject) => {
        const child = spawn(process.env.SHELL || "bash", ["-lc", command], {
            cwd,
            env: {
                ...process.env,
                ...(env || {}),
            },
            stdio: ["ignore", "pipe", "pipe"],
        })

        let stdout = ""
        let stderr = ""

        child.stdout.on("data", (chunk) => {
            stdout += chunk.toString()
        })
        child.stderr.on("data", (chunk) => {
            stderr += chunk.toString()
        })
        child.on("error", reject)
        child.on("close", (exitCode) => {
            const result = {
                command,
                stdout,
                stderr,
                exitCode: exitCode ?? 0,
                async text() {
                    return stdout
                },
                async json() {
                    return JSON.parse(stdout)
                },
                async lines() {
                    return stdout.split(/\r?\n/).filter(Boolean)
                },
            }

            if ((exitCode ?? 0) !== 0 && throwOnError) {
                const error = new Error(`Shell command failed with exit code ${exitCode ?? 0}: ${command}`)
                error.stdout = stdout
                error.stderr = stderr
                error.exitCode = exitCode ?? 0
                reject(error)
                return
            }

            resolve(result)
        })
    })
}

function createPluginContext(context = {}) {
    const directory = context.directory || context.worktree || process.cwd()
    const worktree = context.worktree || directory
    const project = context.project || {
        id: "",
        worktree,
    }

    return {
        client: createClientStub(),
        project,
        directory,
        worktree,
        serverUrl: new URL("http://we0.local/"),
        $: createShell(directory),
    }
}

function resolvePluginExport(moduleExports, exportName) {
    if (exportName) {
        const exact = moduleExports[exportName]
        if (exact === undefined) {
            throw new Error(`Plugin export "${exportName}" was not found`)
        }
        return exact
    }

    if (moduleExports.default !== undefined) {
        return moduleExports.default
    }

    const namedEntries = Object.entries(moduleExports).filter(([name]) => name !== "default")
    const pluginNamed = namedEntries.filter(([name]) => name === "Plugin" || name === "plugin" || name.endsWith("Plugin"))
    if (pluginNamed.length === 1) {
        return pluginNamed[0][1]
    }

    const hookObjects = namedEntries.filter(([, value]) => hasSupportedHooks(value))
    if (hookObjects.length === 1) {
        return hookObjects[0][1]
    }

    const functions = namedEntries.filter(([, value]) => typeof value === "function")
    if (functions.length === 1) {
        return functions[0][1]
    }

    const available = Object.keys(moduleExports).join(", ") || "<none>"
    throw new Error(`Unable to resolve plugin export automatically. Available exports: ${available}`)
}

async function initializePlugin(request) {
    const moduleUrl = pathToFileURL(request.entry).href
    const moduleExports = await import(moduleUrl)
    const selected = resolvePluginExport(moduleExports, request.export)
    const pluginContext = createPluginContext(request.context)
    const hooks = typeof selected === "function" ? await selected(pluginContext) : selected

    if (!hooks || typeof hooks !== "object") {
        throw new Error("Plugin did not return a hook object")
    }

    state = {
        hooks: Object.fromEntries(
            Object.entries(hooks).filter(
                ([name, handler]) => isDispatchableHookName(name) && typeof handler === "function",
            ),
        ),
    }

    return {
        hooks: Object.keys(state.hooks),
    }
}

async function invokeHook(request) {
    const handler = state.hooks[request.hook]
    const output = structuredClone(request.output ?? {})
    if (typeof handler === "function") {
        await handler(request.input ?? {}, output)
    }
    return {output}
}

async function invokeEventHook(request) {
    const handler = state.hooks[request.hook]
    if (typeof handler === "function") {
        await handler(structuredClone(request.input ?? {}))
    }
    return {}
}

const rl = readline.createInterface({
    input: process.stdin,
    crlfDelay: Infinity,
})

for await (const line of rl) {
    if (!line.trim()) continue
    try {
        const request = JSON.parse(line)
        if (request.type === "init") {
            respond(await initializePlugin(request))
            continue
        }
        if (request.type === "invoke") {
            respond(await invokeHook(request))
            continue
        }
        if (request.type === "event") {
            respond(await invokeEventHook(request))
            continue
        }
        if (request.type === "close") {
            respond({})
            process.exit(0)
        }
        throw new Error(`Unsupported bridge request type: ${request.type}`)
    } catch (error) {
        respondError(error)
    }
}
