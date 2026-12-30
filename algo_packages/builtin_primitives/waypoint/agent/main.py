import asyncio
import math


def positions(params):
    mode = params.get("z_mode", "REL_HOME")
    points = params.get("waypoints")
    if mode not in ("REL_HOME", "SWARM_ENU") or not isinstance(points, list) or not points:
        return None
    if params.get("frame", "LOCAL_ENU") not in ("LOCAL_ENU", "ENU"):
        return None
    height = "z_rel_m" if mode == "REL_HOME" else "z_up_m"
    default = params.get("alt_rel_m" if mode == "REL_HOME" else "z_up_m")
    targets = []
    for point in points:
        if not isinstance(point, dict):
            return None
        x, y, z = point.get("x_e_m"), point.get("y_n_m"), point.get(height, default)
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, z)):
            return None
        if mode == "REL_HOME" and z < 0:
            return None
        targets.append({"x_e_m": x, "y_n_m": y, height: z})
    return mode, targets


class Waypoint:
    capability = "control.l2_waypoint"
    token = None

    async def start(self, cmd, motion_token, ctx):
        if cmd.action == "goto":
            mode = "REL_HOME" if "z_rel_m" in cmd.params else "SWARM_ENU"
            height = "z_rel_m" if mode == "REL_HOME" else "z_up_m"
            values = [cmd.params.get(key) for key in ("x_e_m", "y_n_m", height)]
            if not all(type(v) in (int, float) and math.isfinite(v) for v in values) or values[2] < 0:
                return False
            return ctx.send_stream("position", "ENU", cmd.params, motion_token, z_mode=mode)
        if cmd.action != "follow_waypoints":
            return False
        plan = positions(cmd.params)
        if not plan:
            return False
        self.token = motion_token
        ctx.spawn(motion_token, self.follow(motion_token, ctx, *plan))
        return True

    async def follow(self, token, ctx, mode, targets):
        try:
            for point in targets:
                # 10 Hz 逐点确认，单点最多等待 30 秒，避免定位冻结后持续输出。
                for _ in range(300):
                    if self.token != token or not ctx.is_valid(token):
                        return
                    if not ctx.send_stream("position", "ENU", point, token, z_mode=mode):
                        ctx.finish(token, "FAILED", "位置流被拒绝")
                        return
                    await asyncio.sleep(0.1)
                    if self.token != token or not ctx.is_valid(token):
                        return
                    sample = ctx.get_telemetry()
                    pose = sample.enu_pose
                    z = sample.rel_alt_m if mode == "REL_HOME" else sample.z_up_m
                    goal = point["z_rel_m" if mode == "REL_HOME" else "z_up_m"]
                    if pose and z is not None and math.dist(
                        (pose["x_e_m"], pose["y_n_m"], z), (point["x_e_m"], point["y_n_m"], goal)
                    ) <= 0.1:
                        break
                else:
                    ctx.finish(token, "FAILED", "航点到达超时")
                    return
        except Exception as exc:
            ctx.finish(token, "FAILED", str(exc))
            return
        ctx.finish(token, "SUCCEEDED")

    async def cancel(self):
        self.token = None

    async def reset(self):
        await self.cancel()


def main():
    return Waypoint()
