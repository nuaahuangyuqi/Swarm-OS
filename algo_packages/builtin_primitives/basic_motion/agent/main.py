class BasicMotion:
    capability = "control.basic"

    async def start(self, cmd, motion_token, ctx):
        if cmd.action not in ("arm", "disarm", "takeoff", "land", "hold", "goto_enu"):
            return False
        return await ctx.execute(cmd.action, cmd.params, motion_token)

    def cancel(self):
        pass

    def reset(self):
        pass


def main():
    return BasicMotion()
