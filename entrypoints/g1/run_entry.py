#!/usr/bin/env python3
import pathlib, runpy, sys
root=pathlib.Path(__file__).resolve().parent
allowed={'stop_native.py', 'md_wla_robot_start.py', 'md_wla_controller.py', 'md_wla_robot_mode.py', 'md_wla_thor_follow.py', 'publish_hand_feedback_5561.py', 'md_wla_robot_session.py', 'md_wla_local_stand.py', 'revo2_physical_agent_launcher.py', 'md_wla_hand_usb_driver.py', 'md_wla_hand_source.py', 'md_wla_hand_health.py'}
if len(sys.argv)<2 or sys.argv[1] not in allowed: raise SystemExit('explicit supported entry required')
entry=sys.argv.pop(1)
runpy.run_path(str(root/entry),run_name='__main__')
