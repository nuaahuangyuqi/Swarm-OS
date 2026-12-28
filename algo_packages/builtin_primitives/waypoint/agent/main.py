class Waypoint:
    capability = "control.l2_waypoint"

    async def start(self, cmd, motion_token, ctx):
        if cmd.action != "goto":
            return False
        mode = "REL_HOME" if "z_rel_m" in cmd.params else "SWARM_ENU"
        return ctx.send_stream("position", "ENU", cmd.params, motion_token, z_mode=mode)

    async def cancel(self):
        pass

    async def reset(self):
        pass


def main():
    return Waypoint()
