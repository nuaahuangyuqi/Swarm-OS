class Waypoint:
    capability = "control.l2_waypoint"

    async def start(self, cmd, motion_token, ctx):
        if cmd.action != "goto":
            return False
        return ctx.send_stream("position", "ENU", cmd.params, motion_token)

    async def cancel(self):
        pass

    async def reset(self):
        pass


def main():
    return Waypoint()
