import socket
from time import monotonic

from .config import CommConfig
from .traffic import monitor


def __getattr__(name):
    # 仅 Ground 显式导入时加载可选依赖。
    if name != "MeasuredProtocol":
        raise AttributeError(name)
    from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

    class MeasuredProtocol(WebSocketsSansIOProtocol):
        async def run_asgi(self):
            self.scope["transport"] = self.transport
            await super().run_asgi()

    return MeasuredProtocol


def noop(*args):
    pass


def configure_socket(transport, config, stream=False):
    sock = transport.get_extra_info("socket")
    if sock is None:
        return
    size = config.stream_sndbuf if stream else config.sndbuf
    if size is not None:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, size)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    transport.set_write_buffer_limits(high=config.write_high, low=config.write_low)
    return (sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY),
            sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF))


def watchdog(ch, transport, trace=noop, config=CommConfig()):
    side = "stream" if ch.stream else "control"
    trace("socket", side, *configure_socket(transport, config, ch.stream))

    def record(event, size, duration):
        trace(side + "." + event, ch.conn_id, size, round(duration*1000, 2), ch.overwrites, ch.max_depth)

    return monitor(ch, transport, record, rebuild=ch.stream)


def stamp_freshness(data, control, generated):
    data["echo_ping_id"], data["echo_age_ms"] = control.echo(generated)


def check_freshness(msg, control, config=CommConfig(), trace=noop):
    data = msg.payload
    received = monotonic()
    echo, age = data.get("echo_ping_id"), data.get("echo_age_ms")
    bound = control.age_bound(echo, age, received, margin_ms=config.margin_ms)
    local_ms = (received - getattr(msg, "_arrived", received))*1000
    ok = bound is not None and bound <= config.freshness_ms and local_ms <= config.local_limit_ms
    trace("freshness", msg.msg_id, ok, bound, local_ms, received)
    return ok
