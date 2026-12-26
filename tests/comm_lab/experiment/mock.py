"""固定数据与独立的接收端审计记录。故障参数只用于本机实验。"""
import asyncio
import time

from swarm_common import Ack, Sample, Stream, State

RUN = "run-20261224-120000-0001"

A, B = "agt-sim01", "agt-sim02"
STATE = State(context_epoch=2, control_state="ACTIVE", active_run_id=RUN, active_motion_source=None,
              device_connected=True, effective_capabilities=["telemetry.pose"],
              running_instances=[])
clock_ms = lambda: time.time_ns() // 1_000_000


def telemetry(session, seq):
    return Sample(session_id=session, sample_seq=seq, rel_alt_m=0, z_up_m=0,
                  enu_pose=dict(x_e_m=1, y_n_m=2, z_rel_m=0, z_up_m=0, yaw_rad=0),
                  enu_vel=dict(vx_e_mps=0, vy_n_mps=0, vz_u_mps=0),
                  armed=False, in_air=False, flight_mode="MOCK", rc_override=False,
                  battery_percent=90, updated_at_ms=clock_ms()).model_dump()


def stream(seq, epoch=2):
    return Stream(context_epoch=epoch, run_id=RUN, seq=seq, mode="velocity", frame="ENU", timestamp_ms=clock_ms(),
                  payload=dict(vx_mps=0, vy_mps=0, vz_mps=0, yaw_rate_radps=0)).model_dump()


class Audit:
    def __init__(self, directory, name):
        self.file = (directory / f"{name}.csv").open("a", buffering=1)

    def __call__(self, stage, msg):
        if msg.msg_type in ("control.discrete", "control.ack"):
            print(time.monotonic_ns(), stage, msg.sender, msg.target, msg.msg_id,
                  msg.reply_to or "-", msg.payload["cmd_id"], sep=",", file=self.file)

    async def execute(self, cmd):
        if delay := cmd.params.get("work_ms"):
            await asyncio.sleep(delay / 1000)
        print(time.monotonic_ns(), "count", cmd.cmd_id, sep=",", file=self.file)
        return Ack(cmd_id=cmd.cmd_id, status="ACCEPTED")
