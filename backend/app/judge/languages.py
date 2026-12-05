"""Supported judge languages.

Only C++17 and Python 3 are enabled for the first release. Adding a language
requires both a compiler in the sandbox image and an entry here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Language:
    id: str
    name: str
    version: str
    source_file: str
    compile_args: tuple[str, ...] | None
    run_args: tuple[str, ...]
    target: str | None
    time_rate: float = 1.0
    memory_rate: float = 1.0


CPP17 = Language(
    id="cpp17",
    name="C++17",
    version="GCC 12",
    source_file="main.cpp",
    compile_args=(
        "g++",
        "-O2",
        "-std=c++17",
        "-pipe",
        "-DONLINE_JUDGE",
        "-o",
        "main",
        "main.cpp",
    ),
    run_args=("./main",),
    target="main",
    time_rate=1.0,
    memory_rate=1.0,
)

PYTHON3 = Language(
    id="python3",
    name="Python 3",
    version="Python 3.11",
    source_file="main.py",
    compile_args=None,
    run_args=("python3", "main.py"),
    target=None,
    time_rate=2.0,
    memory_rate=2.0,
)

LANGUAGES: dict[str, Language] = {
    CPP17.id: CPP17,
    PYTHON3.id: PYTHON3,
}


def get_language(language_id: str) -> Language | None:
    return LANGUAGES.get(language_id)


def list_languages() -> list[Language]:
    return [CPP17, PYTHON3]
