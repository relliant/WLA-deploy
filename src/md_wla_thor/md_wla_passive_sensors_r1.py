#!/usr/bin/env python3
"""Bounded passive subscriptions to existing robot camera and hand feedback.

Uses two SUB sockets only. Does not acquire serial ports, publish commands,
start controllers, map hand coordinates, or submit a model inference request.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from md_wla_common.md_wla_addresses import CAMERA_PORT, HAND_FEEDBACK_PORT, ROBOT_ADDRESS, ipv4, with_port
from md_wla_common.md_wla_site import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--robot-address', type=ipv4,
                        help='explicit IPv4 of the robot wires to observe (default: ' + ROBOT_ADDRESS + ')')
    args = parser.parse_args()
    import cv2
    import msgpack
    import msgpack_numpy
    import zmq
    from gear_sonic.camera.sensor_server import ImageMessageSchema
    from revo2_control.sonic_contract import feedback_actuated_sides, feedback_hand
    from md_wla_thor.feedback_contract_compat import validate_feedback

    out = args.root / 'experiments/passive-sensors' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    out.mkdir(parents=True, exist_ok=False)
    robot_address = args.robot_address or ROBOT_ADDRESS
    ctx = zmq.Context()
    poller = zmq.Poller()
    endpoints = {'camera': with_port(robot_address, CAMERA_PORT),
                 'hands': with_port(robot_address, HAND_FEEDBACK_PORT)}
    sockets = {}
    rows = {key: [] for key in endpoints}
    errors = []
    previous_boot = None
    previous_seq = None
    try:
        for key, endpoint in endpoints.items():
            sock = ctx.socket(zmq.SUB)
            sock.setsockopt(zmq.SUBSCRIBE, b'')
            sock.setsockopt(zmq.LINGER, 0)
            sock.setsockopt(zmq.RCVHWM, 2)
            sock.connect(endpoint)
            sockets[sock] = key
            poller.register(sock, zmq.POLLIN)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and any(len(r) < 20 for r in rows.values()):
            for sock in dict(poller.poll(250)):
                key = sockets[sock]
                parts = sock.recv_multipart()
                received = time.monotonic_ns()
                if len(rows[key]) >= 20:
                    continue
                raw = parts[-1]
                try:
                    packet = msgpack.unpackb(raw, object_hook=msgpack_numpy.decode, raw=False)
                    if key == 'camera':
                        image_packet = ImageMessageSchema.deserialize(packet)
                        image = image_packet.images['ego_view']
                        if image.shape != (480,640,3):
                            raise ValueError('unexpected RGB shape')
                        if not rows[key]:
                            if not cv2.imwrite(str(out/'first-frame.jpg'),image[...,::-1]):
                                raise RuntimeError('cannot save RGB diagnostic')
                        rows[key].append({'receiver_monotonic_ns':received, 'rgb_shape':list(image.shape),
                                          'source_wall_time_s':image_packet.timestamps['ego_view'],
                                          'metadata':packet.get('frame_metadata',{}).get('ego_view'),
                                          'packet_bytes':len(raw)})
                    else:
                        fb = validate_feedback(packet,previous_agent_boot_id=previous_boot,previous_feedback_seq=previous_seq)
                        previous_boot, previous_seq = fb.agent_boot_id, fb.feedback_seq
                        sides = feedback_actuated_sides(fb)
                        if sides != ('left','right'):
                            raise ValueError('feedback does not contain both hands')
                        row = {'receiver_monotonic_ns':received,'schema':fb.schema,'agent_boot_id':fb.agent_boot_id,
                               'seq':fb.feedback_seq,'accepted_mode':fb.accepted_mode,'global_fault':fb.global_fault,'hands':{}}
                        for side in sides:
                            hand = feedback_hand(fb,side)
                            row['hands'][side] = {'state':hand.state,'valid':hand.valid,'fault':hand.fault,
                                'position_raw':list(hand.position_raw),'position_norm':list(hand.position_norm),
                                'measured_agent_monotonic_ns':hand.measured_agent_monotonic_ns,
                                'sample_age_at_publish_ms':(fb.agent_monotonic_ns-hand.measured_agent_monotonic_ns)/1e6}
                        rows[key].append(row)
                        (out/('feedback-%02d.msgpack' % len(rows[key]))).write_bytes(raw)
                except Exception as exc:
                    errors.append({'stream':key,'error':type(exc).__name__+': '+str(exc)})
                    # Preserve one failing packet instead of flooding logs with invalid traffic.
                    (out/(key+'-invalid.msgpack')).write_bytes(raw)
                    poller.unregister(sock)
                    break
            if errors:
                break
    finally:
        for sock in sockets: sock.close(0)
        ctx.term()
    report = {'created_at':datetime.now(timezone.utc).isoformat(), 'artifact_directory':str(out),
              'passed':not errors and all(len(r)==20 for r in rows.values()),
              'scope':'existing_camera_and_native_hand_feedback_transport_only',
              'endpoints':endpoints,'data_route':'direct_robot_wifi_to_thor_no_agx_data_relay',
              'existing_hand_controller_depends_on_agx':True,
              'robot_commands_sent':0,'serial_ports_opened':False,'model_inference_requested':False,
              'source_clock_mapping_verified':False,'physical_hand_mapping_verified':False,
              'counts':{k:len(v) for k,v in rows.items()},'errors':errors,'samples':rows}
    (out/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k!='samples'},indent=2))
    return 0 if report['passed'] else 1

if __name__=='__main__':
    raise SystemExit(main())
