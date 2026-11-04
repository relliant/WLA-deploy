#!/usr/bin/env python3
"""Measured-observation adapter with strict/sessionless bindings; SUB only.

Keeps installed training history and hand calibration helpers. Native body time
is robot DDS receipt; camera time is robot frame retrieval. They are explicitly
host-observed diagnostic times, not certified sensor acquisition timestamps.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import time

from md_wla_live_control import session_identity
from md_wla_plan_bridge import BridgeError
from md_wla_viewer_telemetry import accepted_body_targets
import numpy as np


BODY_SCHEMA='md_wla.body_observation.v1'
BINDING_SCHEMA='md_wla.observation_binding.v1'
FIXED_BINDING_SCHEMA='md_wla.observation_binding.v2'
MAX_AGE_NS=200_000_000
# How old a measured sample may be when a plan is built from it. The receiver's
# own per-wire contract is 200 ms, but this field link delivers both wires with
# matching packet counts in bursts (measured 2026-10-19: 50 Hz body samples whose
# arrival gaps reach 387 ms end to end), and a 200 ms gate turns that into
# ``active plan expired`` instead of a measurement fault. The deployment default
# is 500 ms: it rides out the measured bursts and still leaves most of the
# receiver's 1 s plan window usable. ``--observation-lease-ms`` overrides it per
# run, and 200 restores the original contract exactly.
DEFAULT_OBSERVATION_LEASE_MS=500
MAX_OBSERVATION_LEASE_MS=1000
# A hand fault makes ``feedback_measurements_ready`` reject the whole dual-hand
# packet, so no new hand sample is accepted and the camera frame can no longer be
# paired (a plan needs a hand sample at or before the frame). One transient serial
# fault then ends the run ~lease later. Holding the last accepted hand sample for
# this many milliseconds keeps the body stream alive while the hands recover;
# 0 means the original fail-closed behaviour (no hold at all).
DEFAULT_HAND_STATE_HOLD_MS=0
MAX_HAND_STATE_HOLD_MS=5000

_HISTORY_NOT_READY=None


def history_not_ready_class():
    """The installed ``HistoryNotReady`` class, imported once.

    The runtime catches that exact class through ``history_not_ready_types``, so
    this override must raise the same type. The offline stub exists only for
    local tests, where the installed package is absent.
    """
    global _HISTORY_NOT_READY
    if _HISTORY_NOT_READY is None:
        try:
            from md_wla.deploy.brainco.observation import HistoryNotReady
        except Exception:
            class HistoryNotReady(Exception):
                """offline stand-in; the deployed runtime uses the installed class"""
        _HISTORY_NOT_READY=HistoryNotReady
    return _HISTORY_NOT_READY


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


def body_state44(raw):
    """Additive GR00T fields from the native body packet; State41 stays unchanged."""
    return {
        'body': np.asarray(raw['body_q'], dtype=np.float32),
        'projected_gravity': np.asarray(raw['projected_gravity'], dtype=np.float32),
    }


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
        if 'projected_gravity' in raw:
            self.latest_body_state44 = body_state44(raw)
        self.body_index=seq
        paused = raw.get('operator_paused', False)
        if type(paused) is not bool:
            raise BridgeError('operator_paused must be boolean')
        self.body_operator_paused = (paused, received_ns)
        self.viewer_body_targets = accepted_body_targets(
            raw.get('body_targets'), self.config['body_joint_names'], received_ns, self._time)

    def _camera(self,raw,received_ns,*,decode_image,build_state):
        number,source=camera_snapshot(raw,self.binding,self.config['camera_key'])
        if number<self.camera_frame_number or self.camera_stamp is not None and source<self.camera_stamp:
            raise BridgeError('camera frame or source clock rolled back')
        if number==self.camera_frame_number or source==self.camera_stamp:
            return
        self.camera_frame_number=number
        self.camera_stamp=source
        jpeg=raw.get('images',{}).get(self.config['camera_key'])
        if isinstance(jpeg,(bytes,bytearray)) and jpeg:
            self.last_camera_jpeg=bytes(jpeg)
            self.last_camera_jpeg_ns=received_ns
            self.last_camera_jpeg_frame=number
        anchor=self._time(source,received_ns,'camera')
        bodies=[r for r in self.body if r[0]<=anchor]
        hands=[r for r in self.hands if all(t<=anchor for t in r[2])]
        if not bodies or not hands:
            return
        body,hand=bodies[-1],hands[-1]
        limit=self.observation_lease_ns()
        hand_limit=self.hand_limit_ns()
        if anchor-body[0]>=limit or any(anchor-t>=hand_limit for t in hand[2]):
            return
        if self.feedback_cache is None or self.feedback_cache.read(received_ns) is None:
            return
        image=decode_image(raw)
        self.latest_gr00t_image = image.images[self.config['camera_key']]
        state=build_state(body[1],self.config['body_joint_names'],hand[1],self.mapping)
        self.history.append(image.images[self.config['camera_key']],state,anchor)
        self.last_camera_ns=anchor
        self.accepted_camera_frames+=1

    def staleness(self,now_ns):
        """Age in ms of each measured wire's newest accepted sample.

        A run that ends on a stall must name the wire that stalled, not just how
        long it stalled. Accepted stamps are already in the Thor domain (the
        measured mapping was applied on acceptance), so they compare directly with
        the caller's monotonic now_ns. A wire that never delivered has no entry.
        """
        ages={}
        camera=getattr(self,'last_camera_ns',None)
        if camera is not None:
            ages['camera_ms']=round((now_ns-camera)/1e6,1)
        if getattr(self,'body',None):
            ages['body_ms']=round((now_ns-self.body[-1][0])/1e6,1)
        if getattr(self,'hands',None):
            ages['hands_ms']=round((now_ns-self.hands[-1][0])/1e6,1)
        return ages

    def freshness(self,now_ns):
        """Which wire fails the receiver's own freshness test, and why.

        Two different faults look identical in an age-only report: the link
        stopped carrying a wire, or this process stopped turning delivered
        messages into accepted samples. So report both -- each subscriber's newest
        receipt age (did anything arrive?) and each wire's newest accepted age
        (did we accept it?) -- plus the first failing condition of the same test
        the runtime uses, in the same order.
        """
        limit_ns=self.observation_lease_ns()
        limit_ms=limit_ns/1e6
        hand_limit_ns=self.hand_limit_ns()
        hand_limit_ms=hand_limit_ns/1e6
        report={'observation_lease_ms':round(limit_ms,1),
                'hand_state_hold_ms':round(self.hand_state_hold_ns()/1e6,1)}
        for name,sub in getattr(self,'subscribers',{}).items():
            stamp=getattr(sub,'last_received_ns',0)
            report[name+'_receipt_ms']=None if not stamp else round((now_ns-stamp)/1e6,1)
        camera=getattr(self,'last_camera_ns',None)
        body=getattr(self,'body',None)
        hands=getattr(self,'hands',None)
        report['camera_accepted_ms']=None if camera is None else round((now_ns-camera)/1e6,1)
        report['body_accepted_ms']=round((now_ns-body[-1][0])/1e6,1) if body else None
        report['hands_accepted_ms']=round((now_ns-hands[-1][0])/1e6,1) if hands else None
        report['hand_feedback_lease_ok']=self.feedback_fresh(now_ns,hand_limit_ns)
        report['blocking']='none'
        if report['camera_accepted_ms'] is None or not report['camera_accepted_ms']<limit_ms:
            report['blocking']='camera'
        elif report['body_accepted_ms'] is None or not report['body_accepted_ms']<limit_ms:
            report['blocking']='body'
        elif not report['hand_feedback_lease_ok']:
            report['blocking']='hand_feedback_lease'
        elif report['hands_accepted_ms'] is None or not report['hands_accepted_ms']<hand_limit_ms:
            report['blocking']='hands'
        return report

    def poll(self):
        from gear_sonic.camera.sensor_server import ImageMessageSchema
        from md_wla.deploy.brainco.live import raw_state_from_feedback
        from md_wla.deploy.brainco.transport import FeedbackCache
        from revo2_control.sonic_contract import (
            TopologyFeedbackPacket,
            feedback_hand,
            validate_feedback,
        )
        self.clock_map.require(time.monotonic_ns(),self.binding['robot_boot_id'])
        if not hasattr(self, 'body_status'):
            self.body_status=None
        # Newest raw camera frame, kept for the read-only viewer. It is cached on
        # arrival rather than on plan acceptance, so an operator can tell a live
        # camera apart from a live body/hand pair while diagnosing a stall. This
        # attribute is never read by the control or inference path.
        if not hasattr(self, 'last_camera_jpeg'):
            self.last_camera_jpeg=None
            self.last_camera_jpeg_ns=None
            self.last_camera_jpeg_frame=None
        sub=self.subscribers['feedback'];raw=sub.poll()
        if raw is not None:
            packet=validate_feedback(raw)
            if (not isinstance(packet,TopologyFeedbackPacket)
                    or packet.session_id not in self.accepted_hand_sessions
                    or packet.agent_boot_id!=self.binding['hand_agent_boot_id']):
                raise BridgeError('dual-hand measured feedback identity changed')
            if (self.feedback_cache is None
                    or self.feedback_cache.agent_boot_id!=packet.agent_boot_id
                    or self.feedback_cache.session_id!=packet.session_id):
                # A new command session on the same measured source is not a new
                # sensor identity: hand_agent_boot_id above is what pins that. The
                # cache is per command session, so it rotates with the session and
                # only then can its 200 ms lease be renewed again.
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

    def observation_lease_ns(self):
        """The staleness limit this runtime uses when building a plan."""
        return getattr(self,'observation_limit_ns',MAX_AGE_NS)

    def hand_state_hold_ns(self):
        """How long a hand sample may be held past the lease while a fault lasts."""
        return getattr(self,'hand_hold_ns',0)

    def hand_limit_ns(self):
        return self.observation_lease_ns()+self.hand_state_hold_ns()

    def feedback_fresh(self,now_ns,limit_ns):
        """Accepted hand feedback is fresh within the same configurable window.

        ``FeedbackCache.read`` bakes in the package's fixed 200 ms lease; the
        cache's own accepted packet already carries the identity/sequence checks,
        so only the age comparison needs the configured limit.
        """
        cache=getattr(self,'feedback_cache',None)
        if cache is None or getattr(cache,'packet',None) is None:
            return False
        received=getattr(cache,'received_ns',None)
        return received is not None and 0<=now_ns-received<limit_ns

    def require_fresh(self,now_ns):
        """Same four wire checks as the installed runtime, with this run's limit.

        The installed ``LiveSensors`` hard-codes a 200 ms lease on every wire.
        That is the right contract for a healthy link but it ends a run whenever
        the measured wires arrive in bursts, so the limit is a deployment value
        here. A relaxed limit never skips a wire: all four conditions still run.
        """
        self.clock_map.require(now_ns,self.binding['robot_boot_id'])
        limit=self.observation_lease_ns()
        hand_limit=self.hand_limit_ns()
        if (getattr(self,'last_camera_ns',None) is None
                or not 0<=now_ns-self.last_camera_ns<limit
                or not getattr(self,'body',None)
                or not 0<=now_ns-self.body[-1][0]<limit
                or getattr(self,'hands',None) is None
                or any(not 0<=now_ns-stamp<hand_limit for stamp in self.hands[-1][2])
                or not self.feedback_fresh(now_ns,hand_limit)):
            raise history_not_ready_class()('live measurements are not fresh')


def accepted_hand_sessions(binding, hand_command_session=None):
    """Command sessions this observation may carry without being a new source.

    The feedback's ``session_id`` is the command session the hand agent last
    accepted, not a sensor identity: it is ``none`` before any sender starts and
    becomes this run's session once a command is published. The measured source is
    pinned by ``hand_agent_boot_id`` instead, which must stay equal.
    """
    sessions = {binding.get('hand_session_id'), 'none'}
    if hand_command_session:
        sessions.add(hand_command_session)
    return frozenset(session for session in sessions if session)


def observation_lease_from_ms(value):
    """Validate the deployment value and return it in nanoseconds."""
    if value is None:
        value=DEFAULT_OBSERVATION_LEASE_MS
    if type(value) is not int or not 1<=value<=MAX_OBSERVATION_LEASE_MS:
        raise BridgeError('observation lease must be an integer between 1 and '
                          +str(MAX_OBSERVATION_LEASE_MS)+' ms (got '+repr(value)+')')
    return value*1_000_000


def hand_state_hold_from_ms(value):
    """Validate the hand-state hold and return it in nanoseconds (0 disables)."""
    if value is None:
        value=DEFAULT_HAND_STATE_HOLD_MS
    if type(value) is not int or not 0<=value<=MAX_HAND_STATE_HOLD_MS:
        raise BridgeError('hand state hold must be an integer between 0 and '
                          +str(MAX_HAND_STATE_HOLD_MS)+' ms (got '+repr(value)+')')
    return value*1_000_000


def make_r3_sensors(profile,mapping,binding,clock,hand_command_session=None,observation_lease_ms=None,
                    hand_state_hold_ms=None):
    from md_wla.deploy.brainco.live import LiveSensors
    validate_binding(binding,profile,clock,
                     thor_boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                     calibration_bytes=Path(profile['calibration']).read_bytes())
    lease_ns=observation_lease_from_ms(observation_lease_ms)
    hold_ns=hand_state_hold_from_ms(hand_state_hold_ms)
    class R3LiveSensors(R3SensorMixin,LiveSensors):
        pass
    sensors=R3LiveSensors(profile,mapping)
    sensors.binding=binding
    sensors.clock_map=clock
    sensors.observation_limit_ns=lease_ns
    sensors.hand_hold_ns=hold_ns
    sensors.accepted_hand_sessions=accepted_hand_sessions(binding,hand_command_session)
    sensors.camera_frame_number=-1
    sensors.accepted_camera_frames=0
    return sensors
