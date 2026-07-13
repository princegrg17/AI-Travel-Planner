"""Pydantic → each provider's structured-output dialect.

Two providers, two dialects, and they are *not* the same shape — so this is two
functions, not one "unified" one that pretends otherwise (implementation plan,
Phase 3: a leaky-but-honest interface beats a tidy one that lies).

- **Anthropic** takes a JSON Schema almost verbatim as a tool's `input_schema`,
  including `$defs`/`$ref` and `anyOf`.
- **Gemini** takes an OpenAPI 3.0 subset as `response_schema`: no `$ref`, no
  `$defs`, no `anyOf`, no `const`. Nullability is a `nullable` flag, not a union
  with `null`. So the schema must be *flattened*, and anything it can't express is
  dropped rather than passed through to 400.

Kept out of the adapters on purpose: translation is pure and offline, so Phase 2
can assert both dialects accept `ReviewResult` without an API key or a network.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# The OpenAPI subset Gemini's response_schema understands. Everything else
# (title, default, $ref, anyOf, const, additionalProperties, format, …) is dropped.
_GEMINI_KEYS = {
    "type",
    "description",
    "enum",
    "items",
    "properties",
    "required",
    "nullable",
}


def to_anthropic_tool(
    schema: type[BaseModel], *, name: str | None = None, description: str = ""
) -> dict[str, Any]:
    """A tool definition whose input_schema *is* the model. Forcing this tool is how
    Claude is made to emit a structured object."""
    return {
        "name": name or _snake(schema.__name__),
        "description": description or (schema.__doc__ or "").strip().split("\n")[0],
        "input_schema": schema.model_json_schema(),
    }


def to_gemini_response_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """An OpenAPI-subset schema for `response_schema`. Refs inlined, unions collapsed."""
    root = schema.model_json_schema()
    defs = root.get("$defs", {})
    return _gemini_node(root, defs, seen=())


def _gemini_node(node: dict[str, Any], defs: dict, seen: tuple[str, ...]) -> dict[str, Any]:
    node = _deref(node, defs, seen)
    out = {k: v for k, v in node.items() if k in _GEMINI_KEYS}

    # `str | None` arrives as anyOf[{string}, {null}]. Gemini has no unions, but it
    # does have `nullable` — which covers the only union Pydantic generates for us.
    if "anyOf" in node:
        variants = [v for v in node["anyOf"] if v.get("type") != "null"]
        nullable = len(variants) < len(node["anyOf"])
        if len(variants) == 1:
            out = {**_gemini_node(variants[0], defs, seen), **out}
        elif variants:
            # A genuine union. Gemini cannot express it; a real one in ReviewResult is
            # a design bug (§4: keep it flat), so say so loudly rather than 400 later.
            raise ValueError(
                f"Gemini cannot express a union of {len(variants)} non-null types; "
                "keep the review-side contract flat."
            )
        if nullable:
            out["nullable"] = True

    # Pydantic emits a single-valued Literal as `const`, which Gemini rejects.
    if "const" in node:
        out["enum"] = [node["const"]]
        out.setdefault("type", "string")

    if "properties" in node:
        required = node.get("required", [])
        out["properties"] = {
            k: _gemini_node(v, defs, seen) for k, v in node["properties"].items()
        }
        # Gemini rejects a `required` naming a property that isn't there.
        out["required"] = [k for k in required if k in out["properties"]]
    if "items" in node:
        out["items"] = _gemini_node(node["items"], defs, seen)

    out.setdefault("type", "object" if "properties" in out else "string")
    return out


def _deref(node: dict[str, Any], defs: dict, seen: tuple[str, ...]) -> dict[str, Any]:
    ref = node.get("$ref")
    if not ref:
        return node
    key = ref.rsplit("/", 1)[-1]
    if key in seen:
        # Gemini's schema is a tree, not a graph — a self-referential model can't be
        # inlined. None of ours are; fail rather than recurse forever.
        raise ValueError(f"recursive schema (${key}) cannot be sent to Gemini")
    target = _deref(defs[key], defs, seen + (key,))
    return {**target, **{k: v for k, v in node.items() if k != "$ref"}}


def _snake(name: str) -> str:
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in name).lstrip("_")
