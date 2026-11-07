"""User-confirmed compatible BrainCo hand coordinates; no synthetic-to-physical relabelling.

The operator confirmed SDK order == training order and normalized [0,1] units.
This adapter is observation-only. It does not alter the checkpoint normalizer,
installed md_wla package, model output field names, or any hand command owner.
"""
from __future__ import annotations
import json
import re
import numpy as np
from md_wla_thor.md_wla_plan_bridge import BridgeError

SCHEMA='md_wla_brainco.user_confirmed_hand_mapping.v1'
CHANNELS=('thumb_flex','thumb_opposition','index','middle','ring','pinky')
DEVICES={'left':'BCXTL1357J2500013','right':'BCXTR1357J2500010'}


class ConfirmedIdentityMapping:
    observation_ready=True
    status='user_confirmed_identity'
    hand_commands_supported=False

    def __init__(self,document):
        # The original model IDs are retained provenance for the confirmation,
        # not a checkpoint allowlist. Compatible six-channel models reuse this
        # physical identity mapping without a new operator confirmation.
        if (document.get('schema')!=SCHEMA or document.get('status')!=self.status
                or re.fullmatch(r'[0-9a-f]{64}', str(document.get('bundle_id'))) is None
                or re.fullmatch(r'[0-9a-f]{40}', str(document.get('training_source'))) is None
                or document.get('scope')!='measured_hand_observations_body_only_control'
                or tuple(document.get('sdk_channels',()))!=CHANNELS
                or tuple(document.get('training_channels',()))!=CHANNELS
                or document.get('sdk_units')!='normalized_0_1'
                or document.get('training_units')!='normalized_0_1'):
            raise BridgeError('user-confirmed hand mapping contract mismatch')
        sides=document.get('sides',{})
        if set(sides)!=set(DEVICES):raise BridgeError('both physical hand identities are required')
        for side,device in DEVICES.items():
            entry=sides[side]
            matrix=np.asarray(entry.get('feedback_matrix'),dtype=np.float64)
            bias=np.asarray(entry.get('feedback_bias'),dtype=np.float64)
            if (entry.get('device_id')!=device or matrix.shape!=(6,6) or bias.shape!=(6,)
                    or not np.array_equal(matrix,np.eye(6)) or not np.array_equal(bias,np.zeros(6))):
                raise BridgeError('only the explicitly confirmed identity mapping is supported')
        confirmation=document.get('confirmation',{})
        if (confirmation.get('confirmed_by')!='SiyuLuo'
                or confirmation.get('confirmed_at')!='2026-10-13T15:12:00+08:00'
                or confirmation.get('source')!='explicit_user_confirmation'
                or not confirmation.get('statement')):
            raise BridgeError('mapping requires the retained explicit user confirmation')
        self._manifest_json=json.dumps(document,sort_keys=True,separators=(',',':'),allow_nan=False)

    def map_feedback(self,side,position_norm):
        if side not in DEVICES:raise BridgeError('invalid hand side')
        values=np.asarray(position_norm,dtype=np.float32)
        if values.shape!=(6,) or not np.isfinite(values).all() or np.any(values<0) or np.any(values>1):
            raise BridgeError('hand feedback must contain six finite normalized measurements')
        result=values.copy();result.flags.writeable=False
        return result

    def map_action(self,*_):
        raise BridgeError('this approval binds observations only; no hand command ownership acquired')
