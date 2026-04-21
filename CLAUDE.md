## Repo Coding Conventions

- Prefer `pydantic` models or `TypedDict`-style typed structures over passing raw untyped `dict` objects through the system.
- Avoid `getattr` for normal application flow. Prefer explicit typed fields, dedicated adapter/helper methods, or small boundary objects. Reserve `getattr` for true dynamic interop boundaries such as plugin hooks, third-party SDK objects, or narrowly scoped test shims.
- Prefer `class` + `@staticmethod` helper organization over scattered free functions when the logic belongs to a parser, loader, or service domain.
- Reuse existing repository patterns and elegant implementations before introducing a new parsing or loading approach.
- If a behavior, intent, or tradeoff is unclear, ask the user instead of guessing. The user is willing to clarify.
- Favor object-oriented structure for runtime and service code.
- Prefer imports at the top of the file unless a local import is required to break a real circular dependency or avoid an unusually heavy startup cost. Prefer explicit module imports over relying on `__init__.py` re-exports.
- After finishing a change, run targeted `pytest` coverage and `uvx ty check` before handing off.