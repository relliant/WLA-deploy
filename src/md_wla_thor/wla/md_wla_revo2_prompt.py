"""Restore the training collator's Revo2 prompt at the predictor boundary.

The installed observation adapter accepts a plain task on the wire. Training
uses the static Robot / Control mode / Task prompt. Keep the request identity
and measured observations intact; use the training renderer before tokenizing.
"""
from dataclasses import replace
import inspect


PROMPT_CONTRACT = 'revo2_training_static_task_v1'


def training_prompt_renderer():
    from md_wla.data.revo2_native import build_revo2_collator
    from md_wla.data.prompt_adapters import align_robot_prompt_context, robot_prompt_context
    from md_wla.prompt.render import build_static_task_prompt

    collator = build_revo2_collator()
    spec = collator.prompt_registry.get(collator.default_embodiment_id)
    if spec.prompt_layout != 'static_task':
        raise ValueError('Unsupported Revo2 training prompt layout')

    def render(task):
        context = robot_prompt_context(spec, task=task)
        context = align_robot_prompt_context(context, collator.robot_prompt_policy)
        return build_static_task_prompt(context)

    # A future observation adapter may already supply the full training prompt.
    # Do not wrap its Robot/Control header a second time.
    prefix = render('__task__').rsplit('Task:', 1)[0] + 'Task:'

    def canonical_prompt(task):
        return task if task.startswith(prefix) else render(task)

    return canonical_prompt


def training_prompt_policy_class(policy_type, *, renderer_factory=training_prompt_renderer):
    parameter = inspect.signature(policy_type).parameters.get('predictor')
    if parameter is None or not callable(parameter.default):
        raise ValueError('Revo2 policy needs the supported predictor extension')
    original_predictor = parameter.default

    class TrainingPromptPolicy(policy_type):
        def __init__(self, loaded, *, predictor=original_predictor):
            self._render_training_prompt = renderer_factory()
            self._prompt_predictor = predictor
            super().__init__(loaded, predictor=self._predict_with_training_prompt)

        def _predict_with_training_prompt(self, model, observation, **kwargs):
            corrected = replace(observation, prompt=self._render_training_prompt(observation.prompt))
            return self._prompt_predictor(model, corrected, **kwargs)

        def receipt(self):
            return {**super().receipt(), 'prompt_contract': PROMPT_CONTRACT}

    return TrainingPromptPolicy
