import pathlib, runpy, sys
root = pathlib.Path(__file__).resolve().parent
allowed = {'md_wla_thor_start.py', 'md_wla_stream_runtime.py',
           'md_wla_body_control.py', 'md_wla_clock_probe.py',
           'gr00t_official_client.py'}
if len(sys.argv) < 2 or sys.argv[1] not in allowed:
    raise SystemExit('explicit supported entry required')
entry = sys.argv.pop(1)
sys.path.insert(0, str(root))
runpy.run_path(str(root / entry), run_name='__main__')
