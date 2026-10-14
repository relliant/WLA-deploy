#!/usr/bin/env python3
"""Measured-observation adapter with strict/sessionless bindings; SUB only.

Keeps installed training history and hand calibration helpers. Native body time
is robot DDS receipt; camera time is robot frame retrieval. They are explicitly
host-observed diagnostic times, not certified sensor acquisition timestamps.
"""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import time

import numpy as np

from job61877_plan_bridge import BridgeError, read_json
from job61877_live_control import session_identity

BODY_SCHEMA='job61877.body_observation.v1'
BINDING_SCHEMA='job61877.observation_binding.v1'
FIXED_BINDING_SCHEMA='job61877.observation_binding.v2'
MAX_AGE_NS=200_000_000


def positive_int(value, label):
    if type(value) is not int or value<=0:
        raise BridgeError(label+' must be a positive integer')
    return value


def validate_binding(value, profile, clock, *, thor_boot_id, calibration_bytes):
    keys={'schema','session_id','robot_boot_id','thor_boot_id','controller_boot_id',
          'camera_stream_id','hand_session_id','hand_agent_boot_id','hand_clock_host',
          'calibration_sha256','clock_evidence_sha256','timestamp_policy'}
    fixed=value.get('schema')==FIXED_BINDING_SCHEMA
    if fixed:
        keys=(keys-{'session_id'})|{'body_transport_mode'}
    if set(value)!=keys or value['schema'] not in (BINDING_SCHEMA,FIXED_BINDING_SCHEMA):
        raise BridgeError('explicit observation binding v1 or fixed-endpoint v2 schema required')
    if fixed:
        if value['body_transport_mode']!='fixed_endpoint':
            raise BridgeError('v2 observation binding requires fixed_endpoint body transport')
    else:
        session_identity(value['session_id'])
    for key in keys-{'schema','session_id'}:
        if not isinstance(value[key],str) or not value[key]:
            raise BridgeError('binding identity missing: '+key)
    if (value['robot_boot_id']!=clock.robot_boot_id or value['thor_boot_id']!=thor_boot_id
            or value['hand_clock_host']!='robot'):
        raise BridgeError('observation clocks must belong to the pinned current robot and Thor boots')
    if not fixed and not value['controller_boot_id'].startswith(value['session_id']+'-'):
        raise BridgeError('controller instance is not bound to this session')
    if value['timestamp_policy']!='host_observed_diagnostic':
        raise BridgeError('r3 camera/body timing must retain host-observed diagnostic qualification')
    if hashlib.sha256(calibration_bytes).hexdigest()!=value['calibration_sha256']:
        raise BridgeError('selected physical calibration file changed')
    config=profile['observations']['clock']
    if (config['mode']!='mapped_source' or config['evidence_sha256']!=value['clock_evidence_sha256']
            or any(config[k]!=-clock.offset_ns-clock.uncertainty_ns
                   for k in ('camera_offset_ns','body_offset_ns','hand_offset_ns'))):
        raise BridgeError('site offsets must equal conservative robot-to-Thor clock mapping')
    return value


def map_robot_stamp(source_ns, received_ns, clock):
    """Use the earliest possible source time; never retime a sample to arrival."""
    positive_int(source_ns,'robot source timestamp')
    positive_int(received_ns,'Thor receipt timestamp')
    clock.require(received_ns,clock.robot_boot_id)
    lower=source_ns-clock.offset_ns-clock.uncertainty_ns
    if lower<=0 or lower>received_ns:
        raise BridgeError('source timestamp is outside the measured clock interval')
    return lower


def body_snapshot(raw, binding, joint_names):
    fixed=binding.get('schema')==FIXED_BINDING_SCHEMA
    if fixed:
        # A legacy r3 publisher has no such flag. Its absence must not opt it
        # into sessionless operation. Controller instance identity still pins
        # the exact observed source, independently of the model HTTP session.
        if binding.get('body_transport_mode')!='fixed_endpoint' or raw.get('action_session_matching') is not False:
            raise BridgeError('body publisher does not advertise fixed-endpoint action mode')
    elif binding.get('schema')!=BINDING_SCHEMA or raw.get('session_id')!=binding.get('session_id'):
        raise BridgeError('r3 body schema/session/controller instance mismatch')
    if (raw.get('schema')!=BODY_SCHEMA
            or raw.get('controller_boot_id')!=binding['controller_boot_id']):
        raise BridgeError('body schema/controller instance mismatch')
    if (raw.get('timestamp_semantics')!='robot_monotonic_dds_receive'
            or raw.get('sensor_capture_time_verified') is not False
            or raw.get('body_joint_names')!=joint_names
            or raw.get('body_q_unit')!='radian'
            or raw.get('body_dq_unit')!='radian_per_second'):
        raise BridgeError('r3 body coordinate or timestamp contract mismatch')
    seq=raw.get('index')
    if type(seq) is not int or seq<0:
        raise BridgeError('body index must be a nonnegative integer')
    stamp=positive_int(raw.get('source_monotonic_ns'),'body source time')
    published=positive_int(raw.get('published_monotonic_ns'),'body publication time')
    if not 0<=published-stamp<100_000_000:
        raise BridgeError('body snapshot is stale or publication time rolled back')
    q,dq=(np.asarray(raw.get(k),dtype=np.float32) for k in ('body_q','body_dq'))
    if any(v.shape!=(29,) or not np.isfinite(v).all() for v in (q,dq)):
        raise BridgeError('body feedback requires 29 finite measured positions and velocities')
    return seq,stamp,q


def camera_snapshot(raw,binding,key):
    metadata=raw.get('frame_metadata',{}).get(key,{})
    if (metadata.get('host_boot_id')!=binding['robot_boot_id']
            or metadata.get('stream_id')!=binding['camera_stream_id']):
        raise BridgeError('camera robot boot or stream restarted')
    number=positive_int(metadata.get('frame_number'),'camera frame number')
    stamp=positive_int(metadata.get('host_monotonic_ns'),'camera frame retrieval time')
    return number,stamp


class R3SensorMixin:
    """Methods composed with installed LiveSensors; history/state codec unchanged."""
    def _time(self,source_ns,received_ns,kind):
        return map_robot_stamp(source_ns,received_ns,self.clock_map)

    def _body(self,raw,received_ns):
        seq,source,q=body_snapshot(raw,self.binding,self.config['body_joint_names'])
        if seq<self.body_index:
            raise BridgeError('body measurement sequence rolled back')
        if seq==self.body_index:
            return  # duplicate never renews measurement freshness
        stamp=self._time(source,received_ns,'body')
        if self.body and stamp<=self.body[-1][0]:
            raise BridgeError('body measurement clock did not advance')
        self.body.append((stamp,q))
        self.body_index=seq

    def _camera(self,raw,received_ns,*,decode_image,build_state):
        number,source=camera_snapshot(raw,self.binding,self.config['camera_key'])
        if number<self.camera_frame_number or self.camera_stamp is not None and source<self.camera_stamp:
            raise BridgeError('camera frame or source clock rolled back')
        if number==self.camera_frame_number or source==self.camera_stamp:
            return
        self.camera_frame_number=number
        self.camera_stamp=source
        anchor=self._time(source,received_ns,'camera')
        bodies=[r for r in self.body if r[0]<=anchor]
        hands=[r for r in self.hands if all(t<=anchor for t in r[2])]
        if not bodies or not hands:
            return
        body,hand=bodies[-1],hands[-1]
        if anchor-body[0]>=MAX_AGE_NS or any(anchor-t>=MAX_AGE_NS for t in hand[2]):
            return
        if self.feedback_cache is None or self.feedback_cache.read(received_ns) is None:
            return
        image=decode_image(raw)
        state=build_state(body[1],self.config['body_joint_names'],hand[1],self.mapping)
        self.history.append(image.images[self.config['camera_key']],state,anchor)
        self.last_camera_ns=anchor
        self.accepted_camera_frames+=1

    def poll(self):
        from gear_sonic.camera.sensor_server import ImageMessageSchema
        from revo2_control.sonic_contract import validate_feedback,TopologyFeedbackPacket,feedback_hand
        from md_wla.deploy.brainco.live import raw_state_from_feedback
        from md_wla.deploy.brainco.transport import FeedbackCache
        self.clock_map.require(time.monotonic_ns(),self.binding['robot_boot_id'])
        self.body_status=None
        sub=self.subscribers['feedback'];raw=sub.poll()
        if raw is not None:
            packet=validate_feedback(raw)
            if (not isinstance(packet,TopologyFeedbackPacket)
                    or packet.session_id!=self.binding['hand_session_id']
                    or packet.agent_boot_id!=self.binding['hand_agent_boot_id']):
                raise BridgeError('dual-hand measured feedback identity changed')
            if self.feedback_cache is None:
                self.feedback_cache=FeedbackCache(packet.session_id,packet.agent_boot_id)
            if self.feedback_cache.accept(packet,received_ns=sub.last_received_ns):
                stamps=tuple(self._time(feedback_hand(packet,s).measured_agent_monotonic_ns,
                                       sub.last_received_ns,'hand') for s in ('left','right'))
                self.hands.append((max(stamps),packet,stamps))
            self.latest_feedback=(packet,sub.last_received_ns)
        sub=self.subscribers['body'];raw=sub.poll()
        if raw is not None:self._body(raw,sub.last_received_ns)
        if 'status' in self.subscribers:
            sub=self.subscribers['status'];raw=sub.poll()
            if raw is not None:self.body_status=(raw,sub.last_received_ns)
        sub=self.subscribers['camera'];raw=sub.poll()
        if raw is not None:
            self._camera(raw,sub.last_received_ns,decode_image=ImageMessageSchema.deserialize,
                         build_state=raw_state_from_feedback)

    def require_fresh(self,now_ns):
        self.clock_map.require(now_ns,self.binding['robot_boot_id'])
        super().require_fresh(now_ns)


def make_r3_sensors(profile,mapping,binding,clock):
    from md_wla.deploy.brainco.live import LiveSensors
    validate_binding(binding,profile,clock,
                     thor_boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                     calibration_bytes=Path(profile['calibration']).read_bytes())
    class R3LiveSensors(R3SensorMixin,LiveSensors):
        pass
    sensors=R3LiveSensors(profile,mapping)
    sensors.binding=binding
    sensors.clock_map=clock
    sensors.camera_frame_number=-1
    sensors.accepted_camera_frames=0
    return sensors
