// Exercises the per-joint gain parser and applier without CUDA, DDS or a robot.
// Compiled by tests/native/test_motor_gain_scaling.py.
#include <cmath>
#include <cstdio>
#include <string>

#include "motor_gain_scaling.hpp"

namespace {

int failures = 0;

void expect(bool condition, const char* message) {
  if (!condition) {
    std::printf("FAIL: %s\n", message);
    ++failures;
  }
}

void expect_rejected(const char* specification) {
  md_wla::MotorGainScales scales{};
  std::string error;
  if (md_wla::AddMotorGainScale(specification, scales, error)) {
    std::printf("FAIL: accepted invalid specification '%s'\n", specification);
    ++failures;
    return;
  }
  expect(!error.empty(), "a rejection must explain itself");
}

}  // namespace

int main() {
  // The official v1.1 tuning: both ankle pitch motors at 1.5.
  {
    md_wla::MotorGainScales scales{};
    std::string error;
    expect(md_wla::AddMotorGainScale("4,10=1.5", scales, error), "official tuning is accepted");
    expect(scales[4] && std::fabs(*scales[4] - 1.5F) < 1e-6F, "motor 4 scaled");
    expect(scales[10] && std::fabs(*scales[10] - 1.5F) < 1e-6F, "motor 10 scaled");
    int configured = 0;
    for (const auto& scale : scales) configured += scale.has_value() ? 1 : 0;
    expect(configured == 2, "only the named motors are configured");
    expect(md_wla::FormatMotorGainScales(scales) == "4=1.5,10=1.5", "format is stable");
  }

  // Ranges are inclusive and may be combined with single indices.
  {
    md_wla::MotorGainScales scales{};
    std::string error;
    expect(md_wla::AddMotorGainScale("0-3=2", scales, error), "range accepted");
    expect(scales[0] && scales[3] && !scales[4], "range covers both ends only");
    expect(md_wla::AddMotorGainScale("28=1.25", scales, error), "last motor accepted");
    expect(scales[28] && std::fabs(*scales[28] - 1.25F) < 1e-6F, "last motor scaled");
  }

  // A typo that would over-stiffen a joint must not reach the robot.
  expect_rejected("4,10=15");
  expect_rejected("4=0");
  expect_rejected("4=-1.5");
  expect_rejected("4=1.5x");
  expect_rejected("4=1.5 ");
  expect_rejected("29=1.5");
  expect_rejected("4-2=1.5");
  expect_rejected("4,,10=1.5");
  expect_rejected("4");
  expect_rejected("=1.5");
  expect_rejected("4=1.5=2");

  // Applied per joint; unconfigured joints keep their built-in gain.
  {
    md_wla::MotorGainScales kp_scales{};
    md_wla::MotorGainScales kd_scales{};
    std::string error;
    expect(md_wla::AddMotorGainScale("4,10=1.5", kp_scales, error), "kp accepted");
    expect(md_wla::AddMotorGainScale("4,10=1.5", kd_scales, error), "kd accepted");
    expect(std::fabs(md_wla::ScaledMotorGain(40.0F, kp_scales, 4) - 60.0F) < 1e-4F,
           "configured joint is scaled");
    expect(std::fabs(md_wla::ScaledMotorGain(40.0F, kp_scales, 5) - 40.0F) < 1e-4F,
           "unconfigured joint is untouched");
    expect(std::fabs(md_wla::ScaledMotorGain(40.0F, kp_scales, 99) - 40.0F) < 1e-4F,
           "out-of-range index is untouched");

    float kp[md_wla::kMotorGainCount];
    float kd[md_wla::kMotorGainCount];
    for (int index = 0; index < md_wla::kMotorGainCount; ++index) {
      kp[index] = 100.0F;
      kd[index] = 2.0F;
    }
    md_wla::ApplyMotorGainScales(kp_scales, kd_scales, kp, kd);
    expect(std::fabs(kp[4] - 150.0F) < 1e-4F, "whole-array kp scaling");
    expect(std::fabs(kd[10] - 3.0F) < 1e-4F, "whole-array kd scaling");
    expect(std::fabs(kp[3] - 100.0F) < 1e-4F, "whole-array leaves others alone");
  }

  if (failures == 0) std::printf("GAIN_SCALING_CHECK_PASSED\n");
  return failures == 0 ? 0 : 1;
}
