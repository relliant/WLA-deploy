"""Restore the training prompt of the selected Revo2 recipe at the predictor boundary.

The installed observation adapter accepts a plain task on the wire. Training uses
a static Robot / Control mode / Task prompt, and that header is a property of the
checkpoint's codec: the native recipe renders it through the installed collator,
while the tail-hands recipe was trained with its own ``INSTRUCTION`` header. The
contract therefore carries the header; when it declares none the installed
collator is used unchanged.
"""
from dataclasses import replace
import inspect


PROMPT_CONTRACT = 'revo2_training_static_task_v1'


def _collator_renderer():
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

    return render


def _header_renderer(header):
    prefix = header if header.endswith('Task:') else header.rstrip() + '\nTask:'

    def render(task):
        return prefix + ' ' + task

    return render


def training_prompt_renderer(header=None):
    """Render the training prompt; ``header`` ends at ``Task:`` when declared."""
    render = _collator_renderer() if header is None else _header_renderer(header)
    # A future observation adapter may already supply the full training prompt.
    # Do not wrap its Robot/Control header a second time.
    prefix = render('__task__').rsplit('Task:', 1)[0] + 'Task:'

    def canonical_prompt(task):
        return task if task.startswith(prefix) else render(task)

    return canonical_prompt


def prompt_header_for_bundle(bundle_dir):
    """The prompt header the bundle's codec was trained with, or None."""
    from md_wla_thor.wla.wla_model_selection import load_selection

    return load_selection(bundle_dir).contract.prompt_header


def training_prompt_policy_class(policy_type, *, renderer_factory=training_prompt_renderer,
                                  header=None):
    if renderer_factory is training_prompt_renderer:
        renderer_factory = lambda: training_prompt_renderer(header)
    parameter = inspect.signature(policy_type).parameters.get('predictor')
    if parameter is None or not callable(parameter.default):
        raise ValueError('Revo2 policy needs the supported predictor extension')
    original_predictor = parameter.default

    class TrainingPromptPolicy(policy_type):
        def __init__(self, loaded, *, predictor=original_predictor):
            # ``renderer_factory`` takes no argument; the header is bound above
            # from the selected contract, not re-read from this checkpoint.
            self._render_training_prompt = renderer_factory()
            self._prompt_predictor = predictor
            super().__init__(loaded, predictor=self._predict_with_training_prompt)

        def _predict_with_training_prompt(self, model, observation, **kwargs):
            corrected = replace(observation, prompt=self._render_training_prompt(observation.prompt))
            return self._prompt_predictor(model, corrected, **kwargs)

        def receipt(self):
            return {**super().receipt(), 'prompt_contract': PROMPT_CONTRACT}

    return TrainingPromptPolicy
