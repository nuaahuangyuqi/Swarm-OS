import asyncio


class Demo:
    capability = "control.l2_demo"
    token = None

    async def start(self, cmd, motion_token, ctx):
        if cmd.action != "hold_position":
            return False
        self.token = motion_token
        ctx.spawn(motion_token, self.hold(motion_token, ctx))
        return True

    async def hold(self, token, ctx):
        target = None
        for _ in range(5):
            if self.token != token or not ctx.is_valid(token):
                return
            sample = ctx.get_telemetry()
            if not sample.enu_pose:
                ctx.finish(token, "FAILED", "无定位")
                return
            if target is None:
                target = dict(x_e_m=sample.enu_pose["x_e_m"], y_n_m=sample.enu_pose["y_n_m"],
                              z_rel_m=sample.rel_alt_m)
            if not ctx.send_stream("position", "ENU", target, token, z_mode="REL_HOME"):
                ctx.finish(token, "FAILED", "位置流被拒绝")
                return
            await asyncio.sleep(0.1)
        if self.token == token and ctx.is_valid(token):
            ctx.finish(token, "SUCCEEDED")

    async def cancel(self):
        self.token = None

    async def reset(self):
        await self.cancel()


def main():
    return Demo()
