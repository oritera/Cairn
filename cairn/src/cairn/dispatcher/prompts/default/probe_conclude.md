# Task
This is the conclude phase of a single probe. It overrides any earlier instruction in the same session that told you to keep working. Stop now and report what you have already confirmed about this probe.

# Output Requirements
Return only one raw JSON object, in the same shape the probe asked for. Do not output anything else.

When rejecting a task, return the following:
```json
{"accepted": false, "reason": "policy_refusal"}
```

Normal return example:
```json
{"accepted": true, "data": {"description": "...", "techniques_applied": [{"target": "e004", "technique": "web/sqli", "result": "error", "details": "timed out after testing 2 of 5 parameters; no injection in id or q"}], "entities": []}}
```

# Rules
- Do not run any more commands or wait for anything unfinished.
- Use `result: error` if the test did not finish, and say in `details` how far it got.
- Report only confirmed entities and results.

# Probe
## Target
{target}

## Technique
{technique}
