"""Knowledge pool definitions and the routing table for chat modes."""

from __future__ import annotations

MATERIAL = "material"
CODE = "code"

KIND_LABELS = {MATERIAL: "资料", CODE: "代码"}

#: Modes that may read the code bucket. Everything else only reads materials.
CODE_READING_MODES = {"acm_solution"}


def reads_code(mode: str) -> bool:
    return mode in CODE_READING_MODES
