"""Native SONIC protocol-v4 intake profile for the continuous Thor controller.

This profile is deliberately separate from the lease-guard candidates:

* the body wire is the vendor's own `pose`/protocol-v4 packet, so the receiving
  side uses `ZMQEndpointInterface` instead of the strict `wla_pose` parser;
* no session identity, anti-replay, cross-host clock mapping or remote STOP
  travels with a token, because protocol v4 has no field for any of them;
* a token is only consumed after the operator's one-shot `[` and only while it
  is younger than the configured window. Otherwise the endpoint reports no
  external token and the vendor's own `!has_ext_token_data && !is_using_encoder_`
  branch turns the local encoder back on, which is the standing loop that was
  physically accepted as r17d;
* the body-control heartbeat reports `enabled` from a fresh successful DDS
  write, either from a Thor token or from the local standing loop, so the hands
  can be exercised without a Thor action. It never claims the write was
  acknowledged by an actuator.

Nothing here is compiled by this repository: the generated tree is built on the
robot, where DDS, CUDA and TensorRT live.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "assets/agx-sonic-source-20261012-r1/sonic-controller/src/g1/g1_deploy_onnx_ref"

ENDPOINT = "include/input_interface/zmq_endpoint_interface.hpp"
BODY_STATUS = "include/body_control_status.hpp"
MAIN = "src/g1_deploy_onnx_ref.cpp"
OUTPUT = "include/output_interface/zmq_output_handler.hpp"

# Milliseconds a received token stays usable. Not a session or run lifetime: the
# controller keeps standing on the local reference indefinitely and simply
# ignores expired tokens.
DEFAULT_TOKEN_MAX_AGE_MS = 500
_PATCH = {'stream_gate_before': '        if (use_zmq_stream) {\n            ConsumeStreamedInput(motion_reader,current_motion,current_frame,operator_state,\n                reinitialize_heading,heading_state_buffer,planner_state,current_motion_mutex);\n            return;\n        }\n', 'stream_gate_after': "        {\n            // The protocol-v4 token stream is this profile's only policy source.\n            // Consume it on every tick; use_zmq_stream stays a diagnostic flag\n            // that a stray ENTER may flip without disabling intake.\n            use_zmq_stream = true;\n            ConsumeStreamedInput(motion_reader,current_motion,current_frame,operator_state,\n                reinitialize_heading,heading_state_buffer,planner_state,current_motion_mutex);\n            return;\n        }\n", 'packet_log_before': '        // Print message received info\n        std::cout << "[ZMQEndpointInterface] Received ZMQ message - topic: \'" << topic \n                  << "\', protocol_version: " << hdr.version \n                  << ", num_fields: " << hdr.fields.size() \n                  << ", total_size: " << bufs.size() << " buffers" << std::endl;\n', 'packet_log_after': '        // Logging every packet at the token rate drowns the operator\'s own keys\n        // and the controller\'s state lines, so keep it behind verbose.\n        if (verbose_) {\n          std::cout << "[v4 rx] topic=\'" << topic << "\' v=" << hdr.version\n                    << " fields=" << hdr.fields.size() << std::endl;\n        }\n'}


def specialize(texts):
    """Return the protocol-v4 profile of the pristine vendor tree."""
    texts = dict(texts)
    # body_control_status.hpp is not part of the lease-guard patch set.
    texts.setdefault(BODY_STATUS, (BASE / BODY_STATUS).read_text())

    def replace(name, before, after, count=1):
        text = texts[name]
        actual = text.count(before)
        if actual != count:
            raise ValueError(
                f"native v4 replacement mismatch: {name}: expected {count}, "
                f"found {actual}: {before[:110]!r}")
        texts[name] = text.replace(before, after)

    # ------------------------------------------------------------------ wire
    # Only the receive side changes. The sender keeps emitting a 1280-byte
    # protocol-v4 header followed by token_state f32[1,64] and frame_index i64.
    endpoint = texts[ENDPOINT]
    # The vendor endpoint only consumes a streamed token while use_zmq_stream
    # is true, and only ENTER toggles it. That switch chooses between
    # reference-motion playback and a network stream; this profile has no
    # reference motion, so intake must not depend on it. Without this the
    # receiver logs every packet and never stores one.
    replace(ENDPOINT, _PATCH['stream_gate_before'], _PATCH['stream_gate_after'])
    # A per-packet log line at the token rate hides the operator's own keys.
    replace(ENDPOINT, _PATCH['packet_log_before'], _PATCH['packet_log_after'])

    replace(ENDPOINT, "#include <limits>",
            "#include <limits>\n#include <atomic>\n#include <chrono>\n#include <cstdint>")
    replace(ENDPOINT,
            "                case ']': start_control = true; break;",
            "                case ']': start_control = true; break;\n"
            "                // Continuous profile: one-shot consent to consume Thor\n"
            "                // tokens. Before this key the encoder owns the policy.\n"
            "                case '[':\n"
            "                  token_handover_latched_.store(true, std::memory_order_release);\n"
            "                  std::cout << \"[v4 profile] '[' received: Thor tokens may drive the decoder\"\n"
            "                            << std::endl;\n"
            "                  break;")
    replace(ENDPOINT,
            "                            external_token_state_.SetData(result.token_data);\n"
            "                            has_external_token_state_ = true;",
            "                            external_token_state_.SetData(result.token_data);\n"
            "                            has_external_token_state_ = true;\n"
            "                            token_accepted_ns_.store(TokenSteadyNs(), std::memory_order_release);")

    intake_api = '''    // ---- continuous protocol-v4 intake ---------------------------------
    // A token is consumable only after the operator's one-shot `[` and only
    // while it is younger than token_max_age_ms_. Expiry is not a fault: the
    // caller falls back to the local encoder reference and keeps standing.
    void SetTokenMaxAgeMs(int milliseconds) {
      if (milliseconds <= 0)
        throw std::invalid_argument("token_max_age_ms must be positive");
      token_max_age_ms_ = milliseconds;
    }
    bool TokenHandoverLatched() const {
      return token_handover_latched_.load(std::memory_order_acquire);
    }
    bool TokenIntakeAllowed() const {
      if (!token_handover_latched_.load(std::memory_order_acquire)) return false;
      if (token_max_age_ms_ <= 0) return false;
      const auto accepted = token_accepted_ns_.load(std::memory_order_acquire);
      if (accepted <= 0) return false;
      const auto now = TokenSteadyNs();
      return now >= accepted &&
          now - accepted <= static_cast<std::int64_t>(token_max_age_ms_) * 1000000;
    }
    // Steady-clock time of the last decoded protocol-v4 token, or 0 if none.
    std::int64_t TokenAcceptedNs() const {
      return token_accepted_ns_.load(std::memory_order_acquire);
    }
    std::pair<bool, std::vector<double>> GetExternalTokenState() const override {
      if (!TokenIntakeAllowed()) return {false, {}};
      return InputInterface::GetExternalTokenState();
    }
    bool HasExternalTokenState() const override {
      return TokenIntakeAllowed() && InputInterface::HasExternalTokenState();
    }

'''
    replace(ENDPOINT, "    void DisableZmqAndReset(", intake_api + "    void DisableZmqAndReset(")
    replace(ENDPOINT, "    std::string buffered_pico_metadata_;",
            "    std::string buffered_pico_metadata_;\n"
            "    static std::int64_t TokenSteadyNs() {\n"
            "      return std::chrono::duration_cast<std::chrono::nanoseconds>(\n"
            "          std::chrono::steady_clock::now().time_since_epoch()).count();\n"
            "    }\n"
            "    std::atomic<bool> token_handover_latched_{false};\n"
            "    std::atomic<std::int64_t> token_accepted_ns_{0};\n"
            "    int token_max_age_ms_ = 0;")

    # -------------------------------------------------------- body heartbeat
    # The vendor interlock only accepts a scoped ZMQManager planner session. This
    # profile has no planner, so the standalone endpoint must be allowed to carry
    # the same run id; the enabled decision itself is made by the controller.
    replace(BODY_STATUS,
            '  if (input_type != "zmq_manager") {\n'
            '    return "--body-control-run-id requires --input-type zmq_manager";\n'
            '  }',
            '  // The continuous protocol-v4 profile runs the standalone ZMQ endpoint and\n'
            '  // publishes the same heartbeat; it attests local receipt freshness\n'
            '  // instead of a scoped planner session.\n'
            '  if (input_type != "zmq_manager" && input_type != "zmq") {\n'
            '    return "--body-control-run-id requires --input-type zmq_manager or zmq";\n'
            '  }')

    # ------------------------------------------------------- observation out
    replace(OUTPUT, "    bool publish_body_control_status(", '''    // Measured body stream for the Thor host. Uses the existing socket and
    // control thread, but never fabricates logger state, targets or ROS time.
    bool publish_wla_observation(const nlohmann::json& observation) {
        const auto bytes = nlohmann::json::to_msgpack(observation);
        zmq::message_t message(topic_.size() + bytes.size());
        std::memcpy(message.data(), topic_.data(), topic_.size());
        std::memcpy(static_cast<char*>(message.data()) + topic_.size(), bytes.data(), bytes.size());
        return static_cast<bool>(realtime_debug_socket_->send(message, zmq::send_flags::dontwait));
    }

    bool publish_body_control_status(''')

    # --------------------------------------------------------------- control
    replace(MAIN, "#include <memory>", "#include <memory>\n#include <optional>")
    replace(MAIN, '#include "../include/robot_parameters.hpp"',
            '#include "../include/robot_parameters.hpp"\n'
            '#include "../include/md_wla/body_observation.hpp"\n'
            '#include "../include/md_wla/stationary_reference.hpp"')
    replace("include/robot_parameters.hpp", "#include <array>",
            '#include <array>\n#include "md_wla/body_target_telemetry.hpp"')
    replace("include/robot_parameters.hpp", "struct MotorCommand {",
            "struct MotorCommand {\n"
            "    md_wla::BodyTargetSample native_v4_decoded_target;\n")

    helpers = r'''    // ---- continuous protocol-v4 profile ---------------------------------
    static std::int64_t NativeV4SteadyNs() {
      return std::chrono::duration_cast<std::chrono::nanoseconds>(
          std::chrono::steady_clock::now().time_since_epoch()).count();
    }

    bool NativeV4LowStateFresh() {
      const auto state = low_state_buffer_.GetDataWithTime();
      const auto now = std::chrono::steady_clock::now();
      return state.data && state.timestamp <= now &&
          now - state.timestamp <= LOW_STATE_ABSENT_THRESHOLD;
    }

    // Whether the policy is currently fed by a Thor token instead of the local
    // encoder reference. Reads the endpoint, never a command buffer.
    bool NativeV4TokenSourceActive() const {
      const auto* endpoint = dynamic_cast<const ZMQEndpointInterface*>(input_interface_.get());
      return endpoint && endpoint->TokenIntakeAllowed();
    }

    // Same reference the physically accepted local standing build used: default
    // angles, zero velocity, upright orientation, g1 encoder mode 0. The encoder
    // still receives live feedback, so this is closed-loop standing, not a hold.
    bool PrepareLocalStationaryReference() {
      if (!encoder_engine_ || !policy_engine_ || !is_using_encoder_ ||
          encoder_engine_->GetTokenDimension() != 64 || policy_engine_->GetInputDimension() != 994)
        throw std::runtime_error("local standing reference requires matching v1.0 encoder and decoder");
      const std::vector<std::string> required{
          "encoder_mode_4", "motion_joint_positions_10frame_step5",
          "motion_joint_velocities_10frame_step5", "motion_anchor_orientation_10frame_step5"};
      const auto selected = std::find_if(encoder_config_.encoder_modes.begin(),
          encoder_config_.encoder_modes.end(), [](const auto& mode) { return mode.mode_id == 0; });
      if (selected == encoder_config_.encoder_modes.end() || selected->name != "g1" ||
          selected->required_observations != required)
        throw std::runtime_error("local stationary reference requires the exact g1 mode-0 contract");
      const auto mode = *selected;
      encoder_config_.encoder_modes = {mode};  // no fallback to teleop/SMPL
      const auto joint_reference = md_wla::MakeStationaryJointReference(default_angles, mujoco_to_isaaclab);
      auto reference = std::make_shared<MotionSequence>();
      reference->name = "local_stationary_default_angles";
      reference->ReserveCapacity(1, G1_NUM_MOTOR, 1, 1, 0, 0);
      reference->timesteps = 1;
      reference->SetEncodeMode(0);
      std::copy(joint_reference.begin(), joint_reference.end(), reference->JointPositions(0));
      std::fill_n(reference->JointVelocities(0), G1_NUM_MOTOR, 0.0);
      reference->BodyQuaternions(0)[0] = {1.0, 0.0, 0.0, 0.0};
      current_motion_ = reference;
      current_frame_ = 0;
      operator_state.play = false;
      reinitialize_heading_ = true;
      std::cout << "[v4 profile] static reference: default_angles, zero velocity, upright; "
                   "live feedback stays measured" << std::endl;
      return true;
    }

    // One blend per source change. The origin is the last target actually written
    // when it is still fresh, otherwise the measured pose: switching between a
    // Thor token and the local reference must not step the joint targets.
    void PrepareNativeV4SourceTransition() {
      const bool token_source = NativeV4TokenSourceActive();
      if (!native_v4_source_known_) {
        native_v4_source_known_ = true;
        native_v4_last_token_source_ = token_source;
        return;
      }
      if (token_source == native_v4_last_token_source_) return;
      native_v4_last_token_source_ = token_source;
      std::array<float, G1_NUM_MOTOR> origin{};
      const auto held = motor_command_buffer_.GetDataWithTime();
      const auto now = std::chrono::steady_clock::now();
      bool fresh = held.data && held.timestamp <= now &&
          now - held.timestamp < std::chrono::milliseconds(150);
      if (fresh) {
        origin = held.data->q_target;
      } else {
        const auto measured = low_state_buffer_.GetDataWithTime();
        if (!measured.data || measured.timestamp > now ||
            now - measured.timestamp > LOW_STATE_ABSENT_THRESHOLD) return;
        for (int joint = 0; joint < G1_NUM_MOTOR; ++joint) {
          origin[joint] = measured.data->motor_state()[joint].q();
          if (!std::isfinite(origin[joint])) return;
        }
      }
      for (const auto value : origin)
        if (!std::isfinite(value)) return;
      native_v4_blend_.emplace();
      native_v4_blend_->Begin(origin, duration_);
      // Never let a previous source's model permission outlive its target.
      native_v4_write_from_token_.store(false, std::memory_order_release);
      std::cout << "[v4 profile] source=" << (token_source ? "thor_token" : "local_reference")
                << " blend=" << duration_ << "s" << std::endl;
    }

    // One status line per second: without it an operator cannot tell a latched
    // key from a token that is being ignored, because the packet log is gone.
    void ReportNativeV4Source() {
      const auto now = NativeV4SteadyNs();
      if (native_v4_report_ns_ != 0 && now - native_v4_report_ns_ < md_wla::kSecond) return;
      native_v4_report_ns_ = now;
      const auto* endpoint = dynamic_cast<const ZMQEndpointInterface*>(input_interface_.get());
      const bool latched = endpoint && endpoint->TokenHandoverLatched();
      const bool intake = endpoint && endpoint->TokenIntakeAllowed();
      const auto accepted = endpoint ? endpoint->TokenAcceptedNs() : 0;
      std::cout << "[v4 profile] latched=" << latched
                << " token_intake=" << intake
                << " token_age_ms=" << (accepted > 0 && now >= accepted ? (now - accepted) / 1000000 : -1)
                << " motor_started=" << motor_startup_.Started()
                << " encoder=" << is_using_encoder_
                << " source=" << (intake ? "thor_token" : "local_reference") << std::endl;
    }

    void PublishNativeV4Observation() {
      try {
        if (body_control_run_id_.empty()) return;
        const auto sample = low_state_buffer_.GetDataWithTime();
        const auto now = std::chrono::steady_clock::now();
        if (!sample.data) return;
        const auto received_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
            sample.timestamp.time_since_epoch()).count();
        const auto now_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
            now.time_since_epoch()).count();
        auto packet = native_v4_body_observation_.Sample(*sample.data, received_ns, now_ns,
            body_control_run_id_, body_controller_boot_id_);
        if (packet.is_null()) return;
        // Fixed endpoints carry no shared session key; this profile has none.
        packet["action_session_matching"] = false;
        // This optional nested stream never replaces measured body_q/body_dq.
        try {
          packet["body_targets"] = native_v4_body_targets_.Sample(native_v4_decoded_target_, now_ns);
        } catch (...) {
          // Losing optional targets must not suppress a valid measured sample.
          packet.erase("body_targets");
        }
        for (auto& output : output_interfaces_)
          if (auto zmq = dynamic_cast<ZMQOutputHandler*>(output.get()))
            zmq->publish_wla_observation(packet);
      } catch (...) {
        // JSON/allocation/socket failures are telemetry loss, not control faults.
      }
    }

    // Hands follow a fresh successful DDS write, from a Thor token or from the
    // local standing loop. This never claims actuator acknowledgement.
    sonic::body_control::Decision NativeV4Decision() {
      sonic::body_control::Decision decision;
      decision.state = sonic::body_control::State::kArmed;
      if (!native_v4_enable_hands || !BodyControlStatusEnabled()) return decision;
      const auto written = native_v4_write_ns_.load(std::memory_order_acquire);
      const auto now = NativeV4SteadyNs();
      const auto limit = std::chrono::duration_cast<std::chrono::nanoseconds>(
          sonic::body_control::kPicoFreshnessLimit).count();
      const bool fresh_write = written > 0 && now >= written && now - written < limit;
      if (!fresh_write) return decision;
      const bool from_token = native_v4_write_from_token_.load(std::memory_order_acquire);
      if (from_token || is_using_encoder_)
        decision.state = sonic::body_control::State::kEnabled;
      return decision;
    }

    void Control() {'''
    replace(MAIN, "    void Control() {", helpers)

    replace(MAIN, "      if(!motor_startup_.Started()) {",
            "      // Emit the measured stream before any action dependency. This does\n"
            "      // not fill decoder history, release MotionSwitcher or authorize motors.\n"
            "      PublishNativeV4Observation();\n"
            "      PrepareNativeV4SourceTransition();\n"
            "      ReportNativeV4Source();\n"
            "      if(!motor_startup_.Started()) {")

    replace(MAIN,
            '''            auto body_control_decision =
                sonic::body_control::EvaluateCompletedControlTick(
                    input_interface_->GetLiveBodyControlInputStatus(),
                    std::chrono::steady_clock::now());
            if (sonic::body_control::RequiresStickyStop(
                    BodyControlStatusEnabled(), body_control_decision)) {
              // A single stale/unavailable Pico decision must not be followed
              // by a recoverable enabled heartbeat that can hide the fault in
              // a bounded subscriber queue.  The opt-in physical interlock
              // latches stop for process lifetime; legacy runs remain unchanged.
              StopForBodyControlFault(body_control_decision.fault);
              return;
            }''',
            '''            // The continuous profile has no lease and no scoped planner
            // session, so the native manager attestation cannot apply here.
            // Eligibility comes from a fresh successful DDS write instead.
            auto body_control_decision = NativeV4Decision();''')

    # Record only writes the SDK accepted, and remember which source produced them.
    replace(MAIN, "        lowcmd_publisher_->Write(dds_low_command);",
            """        if (lowcmd_publisher_->Write(dds_low_command)) {
          const auto written_ns = NativeV4SteadyNs();
          native_v4_write_ns_.store(written_ns, std::memory_order_release);
          native_v4_write_from_token_.store(
              native_v4_from_token_.load(std::memory_order_acquire), std::memory_order_release);
          native_v4_body_targets_.RecordAccepted(
              dds_low_command, mc->native_v4_decoded_target, written_ns);
        }""")
    # Preserve the original hand-heartbeat bookkeeping independently of the
    # command-coherent attribution used only by the new target telemetry.
    replace(MAIN,
            "      auto& action_buffer = policy_engine_->GetActionBuffer();\n"
            "      float* floatarr = action_buffer.data();",
            "      auto& action_buffer = policy_engine_->GetActionBuffer();\n"
            "      float* floatarr = action_buffer.data();\n"
            "      native_v4_from_token_.store(!is_using_encoder_, std::memory_order_release);")
    # Source is captured on the control thread that assembled the inference
    # input, then carried in the same immutable MotorCommand as its target.
    replace(MAIN,
            "      // Run policy inference (handles CPU→GPU transfer, inference, GPU→CPU transfer)",
            "      const auto native_v4_inference_source = is_using_encoder_\n"
            "          ? md_wla::BodyTargetSource::kLocalReference\n"
            "          : md_wla::BodyTargetSource::kThorToken;\n"
            "      // Run policy inference (handles CPU→GPU transfer, inference, GPU→CPU transfer)")
    replace(MAIN,
            "      if(pico_session_init_on_arm_ && !pose_policy_handover_started_\n",
            "      // Hardware absolute radians: AFTER permutation/scale/default,\n"
            "      // BEFORE any policy, pose-resume, or native-source handover.\n"
            "      native_v4_decoded_target_ = md_wla::MakeDecodedBodyTarget(\n"
            "          motor_command_tmp.q_target, NativeV4SteadyNs(),\n"
            "          native_v4_inference_index_++, native_v4_inference_source);\n"
            "      motor_command_tmp.native_v4_decoded_target = native_v4_decoded_target_;\n"
            "      if(pico_session_init_on_arm_ && !pose_policy_handover_started_\n")
    replace(MAIN,
            "      motor_command_tmp.q_target=pose_resume_handover_.Apply(motor_command_tmp.q_target,control_dt_);",
            "      motor_command_tmp.q_target=pose_resume_handover_.Apply(motor_command_tmp.q_target,control_dt_);\n"
            "      if (native_v4_blend_) {\n"
            "        motor_command_tmp.q_target=native_v4_blend_->Apply(motor_command_tmp.q_target,control_dt_);\n"
            "        if (!native_v4_blend_->Active()) native_v4_blend_.reset();\n"
            "      }")

    # The legacy combined state packet is published on the SAME ZMQ topic this
    # profile uses for its measured body observation, and it carries no
    # controller identity. A Thor subscriber could therefore read it first and
    # reject the source as "body controller instance is unavailable". Only this
    # profile's own packet may appear on that topic.
    replace(MAIN, "          // Publish output data (state logger data, robot config, command/motion data) to all output interfaces",
            """          // This profile publishes its own measured-only observation on the
          // same topic. Suppress the legacy combined state packet, which has no
          // controller identity and would be rejected by the far side.
          if (!native_v4_observation_only) {
          // Publish output data (state logger data, robot config, command/motion data) to all output interfaces""")
    replace(MAIN, """                heading_state_buffer_, current_motion_copy, current_frame_copy
              );
            }
          }
""",
            """                heading_state_buffer_, current_motion_copy, current_frame_copy
              );
            }
          }
          }
""")

    # ------------------------------------------------------------- arguments
    replace(MAIN, "    sonic::pico_session::PolicyHandover<G1_NUM_MOTOR> policy_handover_;",
            "    sonic::pico_session::PolicyHandover<G1_NUM_MOTOR> policy_handover_;\n"
            "    std::optional<sonic::pico_session::PolicyHandover<G1_NUM_MOTOR>> native_v4_blend_;\n"
            "    md_wla::BodyObservation native_v4_body_observation_;\n"
            "    md_wla::BodyTargetTelemetry native_v4_body_targets_;\n"
            "    md_wla::BodyTargetSample native_v4_decoded_target_;\n"
            "    std::uint64_t native_v4_inference_index_ = 0;\n"
            "    std::atomic<std::int64_t> native_v4_write_ns_{0};\n"
            "    std::atomic<bool> native_v4_write_from_token_{false};\n"
            "    std::atomic<bool> native_v4_from_token_{false};\n"
            "    md_wla::Ns native_v4_report_ns_ = 0;\n"
            "    bool native_v4_last_token_source_ = false;\n"
            "    bool native_v4_source_known_ = false;")

    replace(MAIN, "int main(int argc, char const* argv[]) {",
            '''int main(int argc, char const* argv[]) {
  if (argc == 2 && std::string(argv[1]) == "--md-wla-build-info") {
    std::cout << R"({"schema":"md_wla.native_build_info.v1","controller_profile":"native_v4","wire_schema":"sonic.zmq.packed.v4","topic":"wla_pose","body_token_dimensions":64,"body_targets_telemetry":true,"body_targets_schema":"md_wla.body_targets.v1","planner_required":false,"encoder_required":true,"hand_backend_required":"none","hand_actuation_opt_in":true,"token_max_age_ms":''' + str(DEFAULT_TOKEN_MAX_AGE_MS) + ''',"local_standing_fallback":"direct_encoder_decoder","source_blend_seconds":3,"remote_stop_supported":false,"session_identity_supported":false,"clock_mapping_supported":false,"total_duration_limit_seconds":0,"controller_constructed":false,"hardware_io":false,"physical_control_ready":false})" << std::endl;
    return 0;
  }''')

    # No-device engine check: runs the production Policy/Encoder loaders and CUDA
    # graph capture, then returns before signals, G1Deploy, DDS or any device.
    replace(MAIN, 'int main(int argc, char const* argv[]) {',
            '''int main(int argc, char const* argv[]) {
  if (argc == 4 && std::string(argv[1]) == "--local-policy-engine-check") {
    PolicyEngine policy;
    EncoderEngine encoder;
    if (!policy.Initialize(argv[2], false) || !encoder.Initialize(argv[3], false)) return 2;
    if (!policy.CaptureGraph() || !encoder.CaptureGraph()) return 3;
    std::cout << "LOCAL_POLICY_ENGINE_CHECK_PASSED decoder_input=" << policy.GetInputDimension()
              << " encoder_input=" << encoder.GetInputDimension()
              << " token_dimensions=" << encoder.GetTokenDimension()
              << " controller_constructed=0 robot_commands_sent=0" << std::endl;
    return 0;
  }''')

    replace(MAIN, '  // Do not initialize DDS or robot resources if a stop signal arrived while',
            '''  if (native_v4_validate_argv) {
    std::cout << R"({"schema":"md_wla.local_policy_argv.v1","passed":true,"input_type":"zmq","controller_constructed":false,"hardware_io":false})" << std::endl;
    return 0;
  }
  // Do not initialize DDS or robot resources if a stop signal arrived while''')

    replace(MAIN, '    } else if (std::string(argv[i]) == "--input-type") {',
            '''    } else if (std::string(argv[i]) == "--enable-hands") {
      native_v4_enable_hands = true;
    } else if (std::string(argv[i]) == "--token-max-age-ms") {
      native_v4_token_max_age_ms = std::stoi(argv[++i]);
      if (native_v4_token_max_age_ms <= 0)
        throw std::invalid_argument("--token-max-age-ms must be positive");
    } else if (std::string(argv[i]) == "--local-policy-validate-argv") {
      native_v4_validate_argv = true;
    } else if (std::string(argv[i]) == "--input-type") {''')

    replace(MAIN, "  bool zmq_conflate = false;",
            "  bool native_v4_validate_argv = false;\n"
            "  bool zmq_conflate = false;")

    replace(MAIN, '''      else if (input_type == "zmq") {
        input_interface_ = std::make_unique<ZMQEndpointInterface>(
          zmq_host, zmq_port, zmq_topic, zmq_conflate, zmq_verbose
        );''',
            '''      else if (input_type == "zmq") {
        input_interface_ = std::make_unique<ZMQEndpointInterface>(
          zmq_host, zmq_port, zmq_topic, zmq_conflate, zmq_verbose
        );
        static_cast<ZMQEndpointInterface*>(input_interface_.get())
            ->SetTokenMaxAgeMs(native_v4_token_max_age_ms);
        native_v4_observation_only = true;
        PrepareLocalStationaryReference();''')

    # The profile needs the enable flag visible to the control thread.
    replace(MAIN, '#include "../include/md_wla/stationary_reference.hpp"',
            '#include "../include/md_wla/stationary_reference.hpp"\n\n'
            '// Set once by the argument parser, before any controller or thread exists.\n'
            'static bool native_v4_enable_hands = false;\n'
            '// Token freshness window; parse-time configuration read by the endpoint.\n'
            'static int native_v4_token_max_age_ms = ' + str(DEFAULT_TOKEN_MAX_AGE_MS) + ';\n'
            '// True while this profile owns the debug topic; set once at construction.\n'
            'static bool native_v4_observation_only = false;')

    return texts
