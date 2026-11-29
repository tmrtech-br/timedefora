# SPDX-License-Identifier: AGPL-3.0-only
"""Pedido IDR Takion. Origem AGPL: chiaki-ng lib/src/streamconnection.c:1285–1302."""
from pyremoteplay.takion_pb2 import TakionMessage


def send_idr_request(stream):
    message = TakionMessage(type=TakionMessage.IDRREQUEST)
    stream.send_data(message.SerializeToString(), 1, 2, True)
