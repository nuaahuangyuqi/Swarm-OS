# /// script
# requires-python = ">=3.12"
# dependencies = ["websockets==15.0.1", "pydantic==2.14.4"]
# ///
import argparse
import asyncio
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from journal import Journal, clock_ms
from swarm_common import Ack, Hello, Sample, uid
from swarm_comm.client import AgentClient
from swarm_comm.config import CommConfig
from swarm_comm.rpc import reject


def telemetry(session, seq):
    return Sample(session_id=session, sample_seq=seq, rel_alt_m=0, z_up_m=0,
                  enu_pose=dict(x_e_m=1, y_n_m=2, z_rel_m=0, z_up_m=0, yaw_rad=0),
                  enu_vel=dict(vx_e_mps=0, vy_n_mps=0, vz_u_mps=0),
                  armed=False, in_air=False, flight_mode="MOCK", rc_override=False,
                  battery_percent=90, updated_at_ms=clock_ms()).model_dump()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--ca-cert")
    parser.add_argument("--sndbuf", type=int)
    parser.add_argument("--telemetry-hz", type=float, default=20)
    parser.add_argument("--margin-ms", type=int, default=2)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    url = urlsplit(args.url)
    if url.scheme not in ("ws", "wss") or not url.hostname or url.path.strip("/") or url.query or url.fragment:
        parser.error("--url 应为 ws://host:port 或 wss://host:port")
    if args.telemetry_hz <= 0 or args.margin_ms < 0:
        parser.error("频率须为正，余量须非负")
    context = None
    if url.scheme == "wss":
        context = ssl.create_default_context(cafile=args.ca_cert)
    elif args.ca_cert:
        parser.error("--ca-cert 仅用于 wss")
    hello = Hello(agent_id=args.agent, device_token=args.token, device_id="dev-" + args.agent,
                  source_type="sim", adapter_type="sim", agent_boot_id=uid("aboot"),
                  last_ground_boot_id=None, hardware_capabilities=["telemetry.pose"],
                  installed_packages=[], context_epoch=2, control_state="ACTIVE",
                  active_run_id=args.trial_id, active_motion_source=None, device_connected=True,
                  effective_capabilities=["telemetry.pose", "mock.counter"], running_instances=[])
    log = Journal(args.out_dir, args.agent, args.trial_id)

    async def execute(cmd):
        if (cmd.capability, cmd.action) != ("mock.counter", "count"):
            return reject(cmd, 1001)
        log.trace("count", cmd.cmd_id)
        return Ack(cmd_id=cmd.cmd_id, status="ACCEPTED")

    def emergency(payload):
        client.holding_epoch = payload.context_epoch
        client.sync()
        log.trace("emergency", payload.cmd_id, payload.action)

    config = CommConfig(sndbuf=args.sndbuf, telemetry_hz=args.telemetry_hz, margin_ms=args.margin_ms)
    client = AgentClient(args.url, hello, execute=execute, telemetry=telemetry, config=config,
                         ssl_context=context, on_message=log.message, on_trace=log.trace,
                         on_emergency=emergency)
    await client.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
