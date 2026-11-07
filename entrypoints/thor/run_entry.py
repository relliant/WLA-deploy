#!/usr/bin/env python3
import pathlib, runpy, sys
root=pathlib.Path(__file__).resolve().parent
allowed={'gr00t_recorded_replay.py', 'wla_model_selection.py', 'gr00t_model_service.py', 'gr00t_adapter.py', 'md_wla_stream_runtime.py', 'launch_md_wla_thor_service.py', 'md_wla_canonical_diagnostics.py', 'gr00t_model_selection.py', 'md_wla_viewer_telemetry.py', 'build_revo2_recorded_request.py', 'md_wla_addresses.py', 'prepare_revo2_replay.py', 'md_wla_revo2_prompt.py', 'md_wla_revo2_compat.py', 'md_wla_dataset_replay.py', 'md_wla_viewer_recorded.py', 'md_wla_dataset_source.py', 'md_wla_brainco_confirmed_mapping.py', 'md_wla_viewer.py', 'md_wla_thor_start.py', 'md_wla_plan_bridge.py', 'md_wla_thor_ops.py', 'md_wla_body_control.py', 'gr00t_official_client.py', 'md_wla_continuous_control.py', 'md_wla_site.py', 'md_wla_observations.py', 'md_wla_passive_sensors_r1.py', 'md_wla_clock_probe.py', 'launch_thor_model_service.py', 'md_wla_revo2_live.py', 'thor_model_service.py', 'md_wla_live_control.py'}
if len(sys.argv)<2 or sys.argv[1] not in allowed: raise SystemExit('explicit supported entry required')
entry=sys.argv.pop(1)
runpy.run_path(str(root/entry),run_name='__main__')
