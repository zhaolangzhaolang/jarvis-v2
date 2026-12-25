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


def invoke(arguments: dict) -> str:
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

These modules are trusted local Python code. They run inside the JARVIS process with
the same operating-system permissions and are not sandboxed. Review the complete
source before approving its repair batch and runtime activation.
