#!/usr/bin/env python3
"""One explicit-IPv4 address parser for every md_wla data-path endpoint.

The data path between the Thor host and the robot was pinned to the two WiFi
addresses it happened to use (192.168.103.188 / 192.168.103.74). That pin turned a
wired link into a code change instead of a configuration change. This module keeps
exactly the same strictness -- an explicit IPv4 address, never a hostname, DNS name
or wildcard -- while letting each entry name the addresses it actually uses.

Only addresses of the robot<->Thor data path belong here. The workstation's SSH
management path to either host is a separate concern and keeps its own aliases.
"""
from __future__ import annotations

import argparse

# Deployment defaults: the addresses the WiFi data path uses today. A wired link
# is expected to keep these ports and change only the addresses.
THOR_ADDRESS = '192.168.103.188'
ROBOT_ADDRESS = '192.168.103.74'
CAMERA_PORT = 5555
BODY_TOKEN_PORT = 5556
BODY_OBSERVATION_PORT = 5557
HAND_COMMAND_PORT = 5560
HAND_FEEDBACK_PORT = 5561
MODEL_PORT = 18077

# Ports no md_wla data-path socket may take over. 5556/5557 are absent on purpose:
# they are the body token and body observation ports themselves.
RESERVED_PORTS = (CAMERA_PORT, HAND_FEEDBACK_PORT, MODEL_PORT)
# Every port this data path uses at all; a socket may not claim one another wire owns.
WIRE_PORTS = (CAMERA_PORT, BODY_TOKEN_PORT, BODY_OBSERVATION_PORT, HAND_COMMAND_PORT,
              HAND_FEEDBACK_PORT, MODEL_PORT)

MAX_PORT = 65535
MIN_PORT = 1024


def parse_ipv4(value, label='address'):
    """Return an explicit IPv4 literal, refusing names, wildcards and shortcuts."""
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(label + ' must be an explicit IPv4 address')
    parts = value.split('.')
    if len(parts) != 4 or any(not part or not part.isdigit() for part in parts):
        raise ValueError(label + ' must be an explicit IPv4 address, not a name or wildcard')
    if any(len(part) > 1 and part[0] == '0' for part in parts):
        raise ValueError(label + ' must not use leading zeros')
    octets = [int(part) for part in parts]
    if any(octet > 255 for octet in octets):
        raise ValueError(label + ' octets must be 0-255')
    if value in ('0.0.0.0', '255.255.255.255'):
        raise ValueError(label + ' must not be a wildcard or broadcast address')
    return value


def ipv4(value):
    """argparse type wrapper for parse_ipv4 (keeps the same refusal messages)."""
    try:
        return parse_ipv4(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def endpoint(value, label='endpoint'):
    """Split an explicit tcp://<ipv4>:<port> into (address, port)."""
    if not isinstance(value, str) or not value.startswith('tcp://'):
        raise ValueError(label + ' must be an explicit tcp://<ipv4>:<port>')
    host, separator, port = value[len('tcp://'):].partition(':')
    if not separator:
        raise ValueError(label + ' must be an explicit tcp://<ipv4>:<port>')
    parse_ipv4(host, label + ' host')
    if not port.isdigit() or len(port) > 1 and port[0] == '0':
        raise ValueError(label + ' port must be plain decimal digits')
    number = int(port)
    if not MIN_PORT <= number <= MAX_PORT:
        raise ValueError(label + ' port must be between ' + str(MIN_PORT) + ' and ' + str(MAX_PORT))
    return host, number


def with_port(address, port):
    """Build the canonical endpoint string for an explicit address and port."""
    return 'tcp://' + parse_ipv4(address) + ':' + str(int(port))
