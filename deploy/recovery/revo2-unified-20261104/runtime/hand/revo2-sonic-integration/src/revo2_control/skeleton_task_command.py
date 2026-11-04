"""Seven-pose model-command conversion for Revo2 consumers.

The accepted natural-task target table was fitted in a model command space
whose Thumb-flex channel spans ``0..500``.  BrainCo's normalized hardware API
uses ``0..1000`` on every channel.  Consumers must preserve the model-space
fraction instead of interpreting the model integer as hardware raw directly.

This module is pure stdlib plus the dependency-free hardware safety constants.
It is safe to import before the Virdyn SDK is initialized.
"""
from __future__ import annotations

from typing import Any, Tuple

from .safety import COMMAND_MAX as HARDWARE_COMMAND_MAX

SKELETON_TASK_MODEL_COMMAND_MAX: Tuple[int, ...] = (
    500,
    1000,
    1000,
    1000,
    1000,
    1000,
)

ModelRaw6 = Tuple[int, int, int, int, int, int]
Normalized6 = Tuple[float, float, float, float, float, float]
HardwareRaw6 = Tuple[int, int, int, int, int, int]


def skeleton_task_model_raw_vector(
    value: Any,
    path: str = "skeleton_task_model_raw",
) -> ModelRaw6:
    """Validate one six-channel natural-task model-space command."""
    if type(value) not in (list, tuple):
        raise ValueError(f"{path} must be a list or tuple")
    if len(value) != len(SKELETON_TASK_MODEL_COMMAND_MAX):
        raise ValueError(f"{path} must contain six values")
    out = []
    for index, (component, maximum) in enumerate(
        zip(value, SKELETON_TASK_MODEL_COMMAND_MAX)
    ):
        if type(component) is not int:
            raise ValueError(f"{path}[{index}] must be a built-in int")
        if not 0 <= component <= maximum:
            raise ValueError(
                f"{path}[{index}] must be in [0, {maximum}], got {component}"
            )
        out.append(component)
    return tuple(out)  # type: ignore[return-value]


def skeleton_task_model_raw_to_normalized(value: Any) -> Normalized6:
    """Preserve the fitted model-space fraction as canonical ``[0, 1]``."""
    model_raw = skeleton_task_model_raw_vector(value)
    return tuple(
        component / maximum
        for component, maximum in zip(
            model_raw, SKELETON_TASK_MODEL_COMMAND_MAX
        )
    )  # type: ignore[return-value]


def skeleton_task_model_raw_to_hardware_raw(value: Any) -> HardwareRaw6:
    """Convert model raw to BrainCo raw with exact half-up quantization."""
    model_raw = skeleton_task_model_raw_vector(value)
    return tuple(
        (component * hardware_max + model_max // 2) // model_max
        for component, model_max, hardware_max in zip(
            model_raw,
            SKELETON_TASK_MODEL_COMMAND_MAX,
            HARDWARE_COMMAND_MAX,
        )
    )  # type: ignore[return-value]
