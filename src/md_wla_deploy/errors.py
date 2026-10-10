"""Stable, machine-readable exit codes."""
from enum import IntEnum


class Code(IntEnum):
    CONFIG = 2
    MISSING = 3
    INTEGRITY = 4
    UNSUPPORTED = 5
    NOT_READY = 6
    INFERENCE = 7
    OWNERSHIP = 8


class DeployError(Exception):
    def __init__(self, message: str, code: Code = Code.CONFIG):
        super().__init__(message)
        self.code = code


def require(condition, message: str, code: Code = Code.CONFIG):
    if not condition:
        raise DeployError(message, code)
