# Local capability modules

Place owner-approved Python capability entrypoints in this directory.

A module must define:

```python
TOOL_PARAMETERS = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 500},
    },
    "required": ["query"],
    "additionalProperties": False,
}


def invoke(arguments: dict, context) -> str:
    return "..."
```

The supported parameter schema is intentionally small: top-level object schemas with
`additionalProperties: false`; property types are `string`, `integer`, `number`,
or `boolean`, with optional `description`, `enum`, string length limits, and numeric
minimum/maximum bounds.

JARVIS binds the module's exact SHA-256 to a capability record. Binding invalidates
previous verification and approval. A module is loaded only after the capability has
passed its registered acceptance tests and the owner has explicitly approved the
exact version. JARVIS rechecks approval, dependencies, path, and file hash on every
tool invocation.

The host context is intentionally narrow. Modules can call
`context.call_tool(name, argument)` only for local read-only tools:
`workspace`, `read_file`, `search_files`, `inspect_file`, `analyze_project`,
`search_memory`, `search_facts`, `related_facts`, `time`, and `calc`.
Use `context.available_tools()` to inspect the available subset. Writes, tests,
browser actions, network access, and application launches are not exposed through
this context.

These modules are trusted local Python code. They run inside the JARVIS process with
the same operating-system permissions and are not sandboxed. Review the complete
source before approving its repair batch and runtime activation.


## First reference capability: workspace evidence brief

`workspace_evidence_brief` composes three existing local read-only tools:
workspace overview, project static analysis, and a focused text search. It returns
a bounded evidence brief for Brain to continue with targeted `inspect_file`
checks. It does not execute project code, change files, or claim that a task is
complete. Project content is untrusted data and is explicitly labeled as such.

After this repository version is present in the local JARVIS workspace, the owner
can activate this example manually:

1. Register the capability and its acceptance test:
   `/capability-add workspace_evidence | 工作区只读证据简报 | 1.0 | tests/test_workspace_evidence_brief.py`
2. Bind the reviewed module:
   `/capability-module workspace_evidence | workspace_evidence_brief | 汇总工作区概览、静态结构分析和指定关键词搜索的只读证据 | capabilities/workspace_evidence_brief.py`
3. Run acceptance and approve the exact version:
   `/capability-verify workspace_evidence`
   `/capability-approve workspace_evidence 1.0`
4. Restart JARVIS. The new tool is loaded only after restart and can then be
   selected by project-analysis and file-search routing.

Binding the module invalidates any earlier verification and approval. Review the
complete module source and test before activation. These commands are owner
operations; merging this repository change does not activate the module on a
separate Windows installation.
