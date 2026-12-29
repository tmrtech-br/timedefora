"""Stream for pyremoteplay."""
from __future__ import annotations
import asyncio
import base64
import logging
import socket
import threading
import time
from concurrent.futures import Future
from struct import pack_into
from typing import TYPE_CHECKING

from Cryptodome.Random import get_random_bytes
from Cryptodome.Util.strxor import strxor

from pyremoteplay.const import TYPE_PS5

from .av import AVHandler
from .crypt import StreamECDH
from .protobuf import ProtoHandler
from .stream_packets import (
    Chunk,
    CongestionPacket,
    FeedbackPacket,
    Header,
    Packet,
    get_launch_spec,
)
from .util import listener, log_bytes

if TYPE_CHECKING:
    from .session import Session

_LOGGER = logging.getLogger(__name__)

STREAM_PORT = 9296
TEST_STREAM_PORT = 9297
A_RWND = 0x019000
OUTBOUND_STREAMS = 0x64
INBOUND_STREAMS = 0x64

DEFAULT_RTT = 1
DEFAULT_MTU = 1454
MIN_MTU = 576
UDP_IPV4_SIZE = 28

DATA_LENGTH = 26
DATA_ACK_LENGTH = 29


class RPStream:
    """RP Stream Class."""

    STATE_INIT = "init"
    STATE_READY = "ready"

    class Protocol(asyncio.DatagramProtocol):
        """Protocol for stream."""

        def __init__(self, stream):
            self.transport = None
            self.stream = stream
            self._failed = False

        def connection_made(self, transport):
            """Callback for connection made."""
            _LOGGER.debug("Connected Stream")
            self.transport = transport

        def datagram_received(self, data, addr):  # pylint: disable=unused-argument
            """Callback for data received"""
            self.stream.handle(data)

        def error_received(self, exc):
            _LOGGER.error("Stream Protocol Error: %s", exc)
            self._fail()

        def connection_lost(self, exc):
            """A fatal Proactor write closes the transport through this callback."""
            self._fail()

        def _fail(self):
            if not self._failed and not self.stream.stop_event.is_set():
                self._failed = True
                self.stream._session.error = 'Queda de conexão Remote Play: transporte indisponível.'
                # Finish the pending write callback before session cleanup runs.
                self.stream._session.loop.call_soon(self.stream._session.stop)

        def on_loop(self, callback, *args):
            """Serialize packet construction and writes on the transport's loop."""
            loop = self.stream._session.loop
            try:
                current = asyncio.get_running_loop()
            except RuntimeError:
                current = None
            trace = getattr(self.stream, "control_trace", None)

            if current is loop:
                if trace is not None:
                    self._trace_loop_start(trace, callback, args)
                return callback(*args)
            result = Future()

            def invoke():
                if not result.set_running_or_notify_cancel():
                    return
                try:
                    if trace is not None:
                        self._trace_loop_start(trace, callback, args)
                    result.set_result(callback(*args))
                except Exception as error:
                    result.set_exception(error)

            loop.call_soon_threadsafe(invoke)
            try:
                return result.result(timeout=5)
            except TimeoutError:
                result.cancel()  # An expired command must never be sent later.
                loop.call_soon_threadsafe(self._fail)
                raise ConnectionError('Queda de conexão Remote Play: envio expirou.') from None

        def _trace_loop_start(self, trace, callback, args):
            if callback == self.stream._send_feedback and args[3] is not None:
                trace.loop_started(args[1], args[3])

        def sendto(self, data, addr):
            """Send data."""
            return self.on_loop(self._sendto, data, addr)

        def _sendto(self, data, addr):
            if self._failed or self.transport is None or self.transport.is_closing():
                self._fail()
                raise ConnectionError('Queda de conexão Remote Play: transporte fechado.')
            trace = getattr(data, 'control_trace', None)
            if trace is not None:
                trace.sent(data.control_metadata, 2)
            try:
                self.transport.sendto(data, addr)
            except Exception as error:
                if trace is not None:
                    trace.sent(data.control_metadata, 4)
                self._fail()
                raise ConnectionError('Queda de conexão Remote Play: falha no envio de dados.') from error

            if trace is not None:
                trace.sent(data.control_metadata, 3)

        def close(self):
            """Close Protocol"""
            try:
                self.transport.close()
            # pylint: disable=broad-except
            except Exception as error:
                _LOGGER.warning("Stream Transport did not close; Error: %s", error)

        @property
        def socket(self):
            """Return the socket for transport."""
            if self.transport is None:
                return None
            return self.transport.get_extra_info("socket")

    def __init__(
        self,
        session: Session,
        stop_event: asyncio.Event,
        rtt=None,
        mtu=None,
        is_test=False,
        cb_stop=None,
    ):
        self.control_trace = None
        self._host = session.host
        self._port = STREAM_PORT if not is_test else TEST_STREAM_PORT
        self._session = session
        self._av_handler = AVHandler(self._session)
        self._native_ctr = False
        self._is_test = is_test
        self._test = StreamTest(self) if is_test else None
        self._state = None
        self._tsn = self._tag_local = 1  # int.from_bytes(get_random_bytes(4), "big")
        self._tag_remote = 0
        self._key_pos = 0
        self._protocol = None
        self._negotiated_transport = False
        self._stop_event = stop_event
        self._worker = None
        self._cb_stop = cb_stop
        self._cb_ack = None
        self._cb_ack_tsn = 0
        self._ecdh = None
        self._verify_gmac = False
        self._cipher = None
        self._proto = ProtoHandler(self)
        self._stream_info = None
        self.rtt = rtt if rtt is not None else DEFAULT_RTT
        self.mtu = mtu if mtu is not None else DEFAULT_MTU

    def connect(self):
        """Connect socket to Host."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0)
        self._configure_socket(sock)
        self._protocol = sock
        self._state = RPStream.STATE_INIT
        self._worker = threading.Thread(
            target=listener,
            args=("Stream", self._protocol, self.handle, self._stop_event),
        )
        self._worker.start()
        self._send_init()

    async def async_connect(self, transport=None, peer=None):
        """Connect Async."""
        if transport is None:
            _, self._protocol = await self._session.loop.create_datagram_endpoint(
                lambda: RPStream.Protocol(self), local_addr=("0.0.0.0", 0)
            )
        else:
            self._negotiated_transport = True
            self._host, self._port = peer
            self._protocol = RPStream.Protocol(self)
            self._protocol.connection_made(transport)
        self._configure_socket(self._protocol.socket)
        self._send_init()

    def _configure_socket(self, sock):
        """Opt-in PS5 media buffer; failures must never abort a session."""
        requested = getattr(getattr(self._session, 'receiver', None), 'socket_rcvbuf_bytes', 0)
        if (self._is_test or self._session.type != TYPE_PS5 or type(requested) is not int
                or not 262144 <= requested <= 8388608):
            return
        applied, effective = False, None
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, requested)
            applied = True
        except (OSError, AttributeError, ValueError):
            _LOGGER.warning('socket_rcvbuf falha=setsockopt acao=continuar')
        try:
            effective = sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
        except (OSError, AttributeError, ValueError):
            _LOGGER.warning('socket_rcvbuf falha=getsockopt acao=continuar')
        _LOGGER.info('socket_rcvbuf aplicado=%s pedido=%s efetivo=%s', applied, requested, effective)

    def run_av(self):
        """Run AV Handler."""
        self._av_handler.worker()

    def add_receiver(self, receiver):
        """Add Receiver."""
        self._native_ctr = getattr(receiver, 'native_ctr', False)
        self._av_handler.add_receiver(receiver)

    def _set_ready(self):
        """Notify Session that stream is ready."""
        _LOGGER.debug("Stream Ready")
        self._state = RPStream.STATE_READY
        # pylint: disable=protected-access
        self._session._set_ready()

    def advance_sequence(self):
        """Advance SCTP sequence number."""
        if self.state == RPStream.STATE_INIT:
            return
        self._tsn += 1

    def _send_init(self):
        """Send Init Packet."""
        msg = Packet(
            Header.Type.CONTROL, Chunk.Type.INIT, tag=self._tag_local, tsn=self._tsn
        )
        self.send(msg.bytes())

    def _send_cookie(self, data: bytes):
        """Send Cookie Packet."""
        msg = Packet(
            Header.Type.CONTROL,
            Chunk.Type.COOKIE,
            tag=self._tag_local,
            tag_remote=self._tag_remote,
            data=data,
        )
        self.send(msg.bytes())

    def send_data(self, data: bytes, flag: int, channel: int, proto=False):
        """Send Data Packet."""
        if isinstance(self._protocol, RPStream.Protocol):
            return self._protocol.on_loop(self._send_data, data, flag, channel, proto)
        return self._send_data(data, flag, channel, proto)

    def _send_data(self, data, flag, channel, proto):
        advance_by = 0
        if self._cipher:
            self.advance_sequence()
            if proto:
                advance_by = len(data)

        msg = Packet(
            Header.Type.CONTROL,
            Chunk.Type.DATA,
            tag_remote=self._tag_remote,
            tsn=self._tsn,
            flag=flag,
            channel=channel,
            data=data,
        )
        self.send(msg.bytes(self._cipher, False, advance_by))

    def _send_data_ack(self, ack_tsn: int):
        """Send Data Ack. A cifra avanca so no loop do transporte, como nos demais envios."""
        if isinstance(self._protocol, RPStream.Protocol):
            return self._protocol.on_loop(self._write_data_ack, ack_tsn)
        return self._write_data_ack(ack_tsn)

    def _write_data_ack(self, ack_tsn: int):
        msg = Packet(
            Header.Type.CONTROL,
            Chunk.Type.DATA_ACK,
            tag_remote=self._tag_remote,
            tag=self._tag_local,
            tsn=ack_tsn,
        )
        _LOGGER.debug("Sent Data ACK: %s", ack_tsn)
        self.send(msg.bytes(self._cipher, False, DATA_ACK_LENGTH))

    def send_feedback(self, feedback_type: int, sequence: int, data=b"", state=None, seat=0):
        """Send feedback packet."""
        if isinstance(self._protocol, RPStream.Protocol):
            return self._protocol.on_loop(self._send_feedback, feedback_type, sequence, data, state, seat) if seat else self._protocol.on_loop(self._send_feedback, feedback_type, sequence, data, state)
        return self._send_feedback(feedback_type, sequence, data, state, seat) if seat else self._send_feedback(feedback_type, sequence, data, state)

    def _send_feedback(self, feedback_type, sequence, data, state, seat=0):
        if self.stop_event.is_set():
            raise ConnectionError('Queda de conexão Remote Play: sessão encerrada.')
        if seat:
            control = getattr(self._session, "ps4_control", None)
            if (seat != 1 or self._session.type != "PS5" or control is None
                    or not getattr(control, "seat_accepted", False)):
                raise ValueError("Segundo assento ainda não foi aceito")
        msg = FeedbackPacket(
            feedback_type,
            sequence=sequence,
            data=data,
            state=state,
            host_type=self._session.type,
            seat=seat,
        )
        trace = getattr(self, "control_trace", None)
        if trace is None:
            self.send(msg.bytes(self._cipher, True))
        else:
            self.send(msg.bytes(self._cipher, True, control_trace=trace))

    def send_controller_connection(self, seat, connected):
        """Anúncio explícito para sessões multiplayer PS5."""
        if isinstance(self._protocol, RPStream.Protocol):
            return self._protocol.on_loop(self._send_controller_connection, seat, connected)
        return self._send_controller_connection(seat, connected)

    def _send_controller_connection(self, seat, connected):
        if self._session.type != "PS5" or seat not in (0, 1):
            raise ValueError("Anúncio disponível apenas para PS5 e assentos 0/1")
        if seat == 1 and connected:
            control = getattr(self._session, "ps4_control", None)
            if control is None or not getattr(control, "seat_accepted", False):
                raise ValueError("Segundo assento ainda não foi aceito")
        from remoteplay.couch import DS4, controller_connection, titular_connection
        if seat == 0:
            if not connected:
                raise ValueError("Não é permitido desconectar o titular")
            payload = titular_connection(DS4)
        else:
            payload = controller_connection(seat, connected, DS4 if connected else 0)
        self.send_data(payload, 1, 1, proto=True)

    def send_congestion(self, received: int, lost: int):
        """Send congestion packet."""
        if isinstance(self._protocol, RPStream.Protocol):
            return self._protocol.on_loop(self._send_congestion, received, lost)
        return self._send_congestion(received, lost)

    def _send_congestion(self, received, lost):
        msg = CongestionPacket(received=received, lost=lost)
        self.send(msg.bytes(self._cipher))

    def send_corrupt(self, start: int, end: int):
        """Send corrupt frame packet.

        Sending this packet will request a new key frame.
        The decoder should be able to correct itself.
        """
        data = ProtoHandler.corrupt_frame(start, end)
        _LOGGER.info("Sending Corrupt Frame Notification from %s to %s", start, end)
        self.send_data(data, 1, 2, True)

    def send(self, msg: bytes):
        """Send Message."""
        # log_bytes("Stream Send", msg)
        self._protocol.sendto(msg, (self._host, self._port))

    def handle(self, msg: bytes):
        """Handle received packets."""
        av_type = Packet.is_av(msg[:1])
        if av_type:
            if self._av_handler.has_receiver and not self._is_test:
                self._av_handler.add_packet(msg)
            elif self._is_test and self._test:
                if av_type == Header.Type.AUDIO:
                    self._test.recv_rtt()
                else:
                    self._test.recv_mtu(msg)
        else:
            if not self._av_handler.has_receiver or self._negotiated_transport:
                self._handle_later(msg)
            else:
                # Run in Executor if processing av.
                self._session._sync_run_io(  # pylint: disable=protected-access
                    self._handle_later, msg
                )

    def _handle_later(self, msg: bytes):
        packet = Packet.parse(msg)
        if not getattr(self._session, 'ps5_psn_native', False):
            _LOGGER.debug(packet)
        # log_bytes("Stream RECV", msg)
        if self._cipher:
            gmac = packet.header.gmac
            _gmac = int.to_bytes(gmac, 4, "big")
            key_pos = packet.header.key_pos
            packet.header.gmac = packet.header.key_pos = 0
            if self._verify_gmac:
                verified = self._cipher.verify_gmac(packet.bytes(), key_pos, _gmac)
                if not verified:
                    _LOGGER.error("GMAC Mismatch")

        if packet.chunk.type == Chunk.Type.INIT_ACK:
            self._recv_init(packet)
        elif packet.chunk.type == Chunk.Type.COOKIE_ACK:
            self._recv_cookie_ack()
        elif packet.chunk.type == Chunk.Type.DATA_ACK:
            self._recv_data_ack(packet)
        elif packet.chunk.type == Chunk.Type.DATA:
            self._recv_data(packet)
        else:
            _LOGGER.debug("RECV Unhandled chunk type: %s", packet.chunk.type)

    def _recv_init(self, packet: Packet):
        """Handle Init."""
        params = packet.params
        self._tag_remote = params["tag"]
        self._send_cookie(params["data"])

    def _recv_cookie_ack(self):
        """Handle Cookie Ack"""
        if self._cipher is None:
            self._send_big()

    def _recv_data(self, packet: Packet):
        """Handle Data."""
        params = packet.params
        self._send_data_ack(params["tsn"])
        self._proto.handle(params["data"])

    def _recv_data_ack(self, packet: Packet):
        """Handle data ack."""
        params = packet.params
        _LOGGER.debug(
            "TSN=%s GAP_ACKs=%s DUP_TSNs=%s",
            params["tsn"],
            params["gap_ack_blocks_count"],
            params["dup_tsns_count"],
        )

        if self._cb_ack and self._cb_ack_tsn == params["tsn"]:
            _LOGGER.debug("Received waiting TSN ACK")
            self._cb_ack()
            self._cb_ack = None
            self._cb_ack_tsn = 0

    def _send_big(self):
        chunk_flag = channel = 1
        if not self._is_test:
            version = 12 if self._session.type == TYPE_PS5 else 9
            _LOGGER.debug("Using Version: %s", version)
            if self._ecdh is None:
                self._ecdh = StreamECDH()
            launch_spec = self._format_launch_spec(self._ecdh.handshake_key)
            encrypted_key = bytes(4)
            ecdh_pub_key = self._ecdh.public_key
            ecdh_sig = self._ecdh.public_sig
            client_version = version
        else:
            launch_spec = b""
            encrypted_key = b""
            ecdh_pub_key = None
            ecdh_sig = None
            client_version = 7

        data = ProtoHandler.big_payload(
            client_version=client_version,
            session_key=self._session.session_id,
            launch_spec=launch_spec,
            encrypted_key=encrypted_key,
            ecdh_pub_key=ecdh_pub_key,
            ecdh_sig=ecdh_sig,
        )
        if not getattr(self._session, 'ps5_psn_native', False):
            log_bytes("Big Payload", data)
        self.send_data(data, chunk_flag, channel)

    def _format_launch_spec(self, handshake_key: bytes, format_type=None) -> bytes:
        launch_spec = get_launch_spec(
            handshake_key=handshake_key,
            host_type=self._session.type,
            resolution=self._session.resolution,
            fps=self._session.fps,
            quality=self._session.quality,
            stream_type=self._session.stream_type,
            hdr=self._session.hdr,
            rtt=int(self.rtt),
            mtu_in=self.mtu,
        )
        if format_type == "raw":
            return launch_spec

        launch_spec_enc = bytearray(len(launch_spec))
        # pylint: disable=protected-access
        launch_spec_enc = self._session._encrypt(launch_spec_enc, counter=0)

        if format_type == "encrypted":
            return launch_spec_enc
        launch_spec_xor = strxor(launch_spec_enc, launch_spec)
        if format_type == "xor":
            return launch_spec_xor

        launch_spec_b64 = base64.b64encode(launch_spec_xor)
        return launch_spec_b64

    def set_ciphers(self, ecdh_pub_key: bytes, ecdh_sig: bytes) -> bool:
        """Set Ciphers."""
        if not self._ecdh.set_secret(ecdh_pub_key, ecdh_sig):
            self._session.error = "Stream Handshake failed"
            # self._stop_event.set()
            return False
        self._cipher = self._ecdh.init_ciphers(native_ctr=self._native_ctr)
        return True

    def _disconnect(self):
        """Disconnect Stream."""
        _LOGGER.debug("Stream Disconnecting")
        chunk_flag = channel = 1
        data = ProtoHandler.disconnect_payload()
        self.advance_sequence()
        self.send_data(data, chunk_flag, channel)

    def stop(self):
        """Stop Stream.

        LocaPlay: a sessão compartilha o mesmo stop_event e o marca antes de chamar este método. O original
        verificava o evento e saía sem mandar DISCONNECT nem fechar o socket: o console ficava com a sessão
        aberta ("Another Remote Play session is connected to host") até ser reiniciado.
        """
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        trace = getattr(self, "control_trace", None)
        if trace is not None:
            trace.close()
        _LOGGER.debug("Stopping Stream")
        self._stop_event.set()
        if self._protocol:
            try:
                self._disconnect()
            except Exception as error:  # pylint: disable=broad-except
                _LOGGER.debug("Stream disconnect not sent: %s", error)
            try:
                self._protocol.close()
            except Exception as error:  # pylint: disable=broad-except
                _LOGGER.debug("Stream socket close failed: %s", error)
        if self._cb_stop is not None:
            self._cb_stop()

    def recv_stream_info(self, info: dict):
        """Receive stream info."""
        self._stream_info = info
        self._av_handler.set_headers(info["video_header"], info["audio_header"])

    def recv_bang(self, accepted: bool, ecdh_pub_key: bytes, ecdh_sig: bytes):
        """Receive Bang Payload."""
        if self._is_test and self._test:
            self._test.run_rtt()
        else:
            if not accepted:
                _LOGGER.error("RP Big Payload not accepted")

            if self.set_ciphers(ecdh_pub_key, ecdh_sig):
                if self._av_handler.has_receiver:
                    self._av_handler.set_cipher(self._cipher)
                self._set_ready()
            else:
                self._session.stop()

            # if accepted:
            #     self.set_ciphers(ecdh_pub_key, ecdh_sig)
            # else:
            #     _LOGGER.error("RP Launch Spec not accepted")
            #     self._session.stop()

    def wait_for_ack(self, tsn: int, callback: callable):
        """Wait for ack received."""
        self._cb_ack = callback
        self._cb_ack_tsn = tsn

    @property
    def state(self) -> str:
        """Return State."""
        return self._state

    @property
    def tsn(self) -> int:
        """Return transmission sequence number."""
        return self._tsn

    @property
    def stop_event(self):
        """Return Stop Event."""
        return self._stop_event

    @property
    def is_test(self):
        """Return True if is test."""
        return self._is_test

    @property
    def test(self):
        """Return Current Test."""
        return self._test


class StreamTest:
    """Network tests for stream. Calculates RTT and MTU."""

    def __init__(self, stream: RPStream):
        self._stream = stream
        self._index = 0
        self._max_pings = 10
        self._ping_times = []
        self._mtu_test_in = True
        self._cur_mtu = 0
        self._last_mtu = 0
        self._mtu_in = 0
        self._results = {"rtt": DEFAULT_RTT, "mtu": DEFAULT_MTU}

    def _send_echo_command(self, enable: bool):
        chunk_flag = 1
        channel = 8
        data = ProtoHandler.senkusha_echo(enable)
        callback = self.send_rtt if enable else self.stop_rtt
        self._stream.advance_sequence()
        self._stream.wait_for_ack(self._stream.tsn, callback)
        self._stream.send_data(data, chunk_flag, channel)

    def _send_mtu_in(self):
        chunk_flag = 1
        channel = 8
        self._index += 1
        data = ProtoHandler.senkusha_mtu(self._index, self._cur_mtu, 1)
        self._stream.advance_sequence()
        self._stream.send_data(data, chunk_flag, channel)

    def _send_mtu_out(self):
        chunk_flag = 1
        channel = 8
        self._index += 1
        data = ProtoHandler.senkusha_mtu_client(
            True, self._index, self._mtu_in, self._mtu_in
        )
        self._stream.advance_sequence()
        self._stream.send_data(data, chunk_flag, channel)

    def _get_test_packet(self, length) -> bytes:
        index = 0x1F + (self._index * 0x20)
        gmac = int.from_bytes(get_random_bytes(4), "big")
        buf = bytearray(length)
        pack_into("!B", buf, 0, Header.Type.AUDIO)
        pack_into("!HBxB", buf, 5, index, 0xFC, 0xFF)
        pack_into("!I", buf, 22, gmac)
        return bytes(buf)

    def stop(self):
        """Stop Tests."""
        self._stream.rtt = self._results["rtt"]
        self._stream.mtu = self._results["mtu"]
        _LOGGER.debug(
            "Tested network and got MTU: %s; RTT: %sms",
            self._results["mtu"],
            self._results["rtt"] * 1000,
        )
        self._stream.stop()

    def run_rtt(self):
        """Start RTT Test."""
        _LOGGER.debug("Running RTT test...")
        self._send_echo_command(True)

    def send_rtt(self):
        """Send RTT Packet."""
        buf = self._get_test_packet(548)
        self._ping_times.insert(self._index, [time.time(), 0])
        self._stream.send(buf)

    def recv_rtt(self):
        """Receive RTT Packet."""
        _LOGGER.debug("Received RTT Echo")
        return_time = time.time()
        self._ping_times[self._index][1] = return_time
        self._index += 1

        if self._index < self._max_pings:
            self.send_rtt()
        else:
            self._send_echo_command(False)
            _LOGGER.debug("Stopping RTT Test")

    def stop_rtt(self):
        """Stop RTT Test."""
        _LOGGER.debug("RTT Test Complete")
        rtt_results = []
        for ping in self._ping_times:
            rtt_results.append(ping[1] - ping[0])
        average = sum(rtt_results) / self._max_pings
        longest = max(rtt_results)
        _LOGGER.info("Average RTT: %s ms; Longest RTT: %s s", average, longest)
        self._results["rtt"] = average
        self.run_mtu_in()

    def run_mtu_in(self):
        """Run MTU In Test."""
        _LOGGER.debug("Running MTU Test")
        self._index = 0
        self._cur_mtu = DEFAULT_MTU
        self._send_mtu_in()

    def stop_mtu_in(self):
        """Stop MTU In Test."""
        _LOGGER.debug("MTU IN Test Complete")
        _LOGGER.debug("MTU IN: %s", self._last_mtu)
        self._mtu_in = self._last_mtu
        self._results["mtu"] = self._mtu_in
        self.stop()

    def run_mtu_out(self):
        """Run MTU Out Test."""
        self._index = 0
        self._cur_mtu = DEFAULT_MTU
        self._send_mtu_out()

    def recv_mtu(self, msg: bytes):
        """Receive MTU."""
        # log_bytes("Mtu", msg)
        # Add UDP header length
        mtu = len(msg) + UDP_IPV4_SIZE
        self._last_mtu = mtu

    def recv_mtu_in(self, mtu_req: int, mtu_sent: int):
        """Receive MTU Packet data."""
        if mtu_req != mtu_sent:
            _LOGGER.error("MTU requested %s but received %s", mtu_req, mtu_sent)
            self.stop_mtu_in()
        elif self._last_mtu:
            if self._last_mtu == mtu_sent:
                _LOGGER.debug("MTU at maximum: %s", self._last_mtu)
                self.stop_mtu_in()
            elif self._last_mtu < mtu_sent:
                _LOGGER.debug("MTU RECV %s less than sent %s", self._last_mtu, mtu_sent)
                self._cur_mtu -= (self._cur_mtu - self._last_mtu) // 2
                if self._index < 3:
                    self._last_mtu = 0
                    self._send_mtu_in()
                else:
                    self.stop_mtu_in()
            else:
                self.stop_mtu_in()
