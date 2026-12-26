from dataclasses import dataclass


@dataclass(frozen=True)
class CommConfig:
    heartbeat_s: float = 0.5
    rpc_timeout_ms: int = 1500
    write_high: int = 16384
    write_low: int = 4096
    sndbuf: int | None = None
    stream_sndbuf: int | None = 8192
    freshness_ms: int = 800
    margin_ms: int = 2
    local_limit_ms: int = 100
    backoff_s: tuple[float, ...] = (0.5, 1, 2, 4)
    stream_retry_s: float = 0.15
    stream_hz: float = 20
    telemetry_hz: float = 20
