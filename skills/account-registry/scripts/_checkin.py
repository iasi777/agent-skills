"""Shared static AST parser for check-in script PROFILES mappings."""
from __future__ import annotations

import ast
from pathlib import Path


def parse_checkin_profiles(path: Path, *, required: bool = True) -> dict[str, list[str]]:
    """Extract a literal module-level PROFILES dict without executing the file.

    Supports both plain assignments (`PROFILES = {...}`) and annotated
    assignments (`PROFILES: dict[str, list[str]] = {...}`).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        value_node = None
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "PROFILES":
                    value_node = node.value
                    break
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "PROFILES"
            and node.value is not None
        ):
            value_node = node.value

        if value_node is not None:
            value = ast.literal_eval(value_node)
            if isinstance(value, dict):
                return {
                    str(k): [str(s) for s in v]
                    for k, v in value.items()
                    if isinstance(v, list)
                }
            raise ValueError(f"PROFILES in {path} is not a dict literal")

    if required:
        raise ValueError(f"No literal PROFILES dict found in {path}")
    return {}
