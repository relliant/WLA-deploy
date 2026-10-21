"""Persist a stopped controller's history without constructing robot resources."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_history_preserves_time_order_source_and_previous_action(tmp_path):
    include = next(p for p in [Path(os.environ.get('MD_WLA_JSON_INCLUDE', '/usr/include')),
                               Path.home() / 'miniconda3/include']
                   if (p / 'nlohmann/json.hpp').is_file())
    source = tmp_path / 'history.cpp'
    source.write_text(r'''
#include "control_history.hpp"
#include <array>
#include <vector>
struct Entry {
  int index = 0, encoder_mode = 0;
  std::chrono::steady_clock::time_point timestamp_monotonic;
  std::array<double,4> base_quat{1,0,0,0}, body_torso_quat{1,0,0,0};
  std::array<double,3> base_ang_vel{}, body_torso_ang_vel{};
  std::vector<double> body_q{0.1,0.2}, body_dq{0,0}, last_action{0.7,-0.3}, token_state{0.4};
  bool has_post_state_data = true;
  std::string motion_name;
};
int main(int, char** argv) {
  std::vector<Entry> entries(2);
  for (int i=0; i<2; ++i) {
    entries[i].index = 25 + i;
    entries[i].timestamp_monotonic = std::chrono::steady_clock::time_point(std::chrono::nanoseconds(8000000000LL + i*20000000));
  }
  entries[0].motion_name = "thor/8/15/123";
  entries[0].encoder_mode = -1;
  entries[1].motion_name = "sonic";
  md_wla::WriteControlHistory(argv[1], "operator_stop", entries);
}
''')
    binary = tmp_path / 'history'
    subprocess.run(['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(include),
                    '-I', str(ROOT / 'native/md_wla'), str(source), '-o', str(binary)],
                   check=True, capture_output=True, text=True, timeout=60)
    output = tmp_path / 'native-logs'
    subprocess.run([str(binary), str(output)], check=True, timeout=10)
    report = json.loads((output / 'motion-stop-history.json').read_text())
    assert report['reason'] == 'operator_stop'
    assert [r['monotonic_ns'] for r in report['records']] == [8000000000, 8020000000]
    assert [r['source'] for r in report['records']] == ['thor/8/15/123', 'sonic']
    assert report['records'][0]['previous_action_policy_order'] == [0.7, -0.3]
    assert report['records'][0]['base_quat_wxyz'] == [1, 0, 0, 0]
    assert not (output / 'motion-stop-history.json.tmp').exists()
