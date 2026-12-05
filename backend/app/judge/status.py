"""Hydro-compatible submission status codes."""

WAITING = 0
ACCEPTED = 1
WRONG_ANSWER = 2
TIME_LIMIT_EXCEEDED = 3
MEMORY_LIMIT_EXCEEDED = 4
OUTPUT_LIMIT_EXCEEDED = 5
RUNTIME_ERROR = 6
COMPILE_ERROR = 7
SYSTEM_ERROR = 8
CANCELED = 9
ETC = 10
JUDGING = 20
COMPILING = 21
FETCHED = 22
IGNORED = 30
FORMAT_ERROR = 31

TERMINAL = {
    ACCEPTED,
    WRONG_ANSWER,
    TIME_LIMIT_EXCEEDED,
    MEMORY_LIMIT_EXCEEDED,
    OUTPUT_LIMIT_EXCEEDED,
    RUNTIME_ERROR,
    COMPILE_ERROR,
    SYSTEM_ERROR,
    CANCELED,
    ETC,
    IGNORED,
    FORMAT_ERROR,
}

SEVERITY = {
    ACCEPTED: 0,
    WRONG_ANSWER: 1,
    OUTPUT_LIMIT_EXCEEDED: 2,
    RUNTIME_ERROR: 3,
    TIME_LIMIT_EXCEEDED: 4,
    MEMORY_LIMIT_EXCEEDED: 5,
    FORMAT_ERROR: 6,
    SYSTEM_ERROR: 7,
    COMPILE_ERROR: 8,
}

TEXT = {
    WAITING: "Waiting",
    ACCEPTED: "Accepted",
    WRONG_ANSWER: "Wrong Answer",
    TIME_LIMIT_EXCEEDED: "Time Limit Exceeded",
    MEMORY_LIMIT_EXCEEDED: "Memory Limit Exceeded",
    OUTPUT_LIMIT_EXCEEDED: "Output Limit Exceeded",
    RUNTIME_ERROR: "Runtime Error",
    COMPILE_ERROR: "Compile Error",
    SYSTEM_ERROR: "System Error",
    CANCELED: "Canceled",
    ETC: "Unknown Error",
    JUDGING: "Running",
    COMPILING: "Compiling",
    FETCHED: "Fetched",
    IGNORED: "Ignored",
    FORMAT_ERROR: "Format Error",
}


def is_terminal(status: int) -> bool:
    return status in TERMINAL


def worst(statuses: list[int]) -> int:
    non_ac = [status for status in statuses if status != ACCEPTED]
    if not non_ac:
        return ACCEPTED
    return max(non_ac, key=lambda status: SEVERITY.get(status, 0))
