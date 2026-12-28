"""ROS 1/2 共享名称、请求与消息字段。仅启动 ROS 进程时加载消息包。"""
from .uds_server import Telemetry


class RosMapping:
    def __init__(self, subscribe, publisher, service, now):
        from drone_interfaces.msg import VehicleState
        from drone_interfaces.srv import Takeoff
        from geometry_msgs.msg import TwistStamped
        from nav_msgs.msg import Odometry
        from sensor_msgs.msg import BatteryState, NavSatFix
        from std_srvs.srv import SetBool, Trigger

        self.telemetry = Telemetry()
        self.subscriptions = [
            subscribe("/drone/state", VehicleState, self.telemetry.state),
            subscribe("/drone/telemetry/odometry", Odometry, self.telemetry.odometry),
            subscribe("/drone/telemetry/gps/fix", NavSatFix, self.telemetry.fix),
            subscribe("/drone/telemetry/battery", BatteryState, self.telemetry.charge),
        ]
        self.services = {}
        for name, cls in (("arm", SetBool), ("takeoff", Takeoff), ("land", Trigger),
                          ("hold", Trigger), ("offboard", SetBool)):
            self.services[name] = service("/drone/control/" + name, cls)
        self.twist = TwistStamped
        self.publisher = publisher("/drone/cmd_vel", TwistStamped)
        self.now = now

    async def command(self, action, params):
        name, fields = action, {}
        if action in ("arm", "disarm"):
            name, fields = "arm", {"data": action == "arm"}
        elif action in ("offboard_start", "offboard_stop"):
            name, fields = "offboard", {"data": action == "offboard_start"}
        elif action == "takeoff":
            fields = {"altitude_m": float(params["altitude_m"])}
        reply = await self.services[name](fields)
        return (reply.accepted if name == "takeoff" else reply.success), reply.message

    def velocity(self, frame):
        msg = self.twist()
        msg.header.stamp = self.now()
        msg.header.frame_id = frame["frame_id"]
        linear = msg.twist.linear
        linear.x, linear.y, linear.z = float(frame["vx"]), float(frame["vy"]), float(frame["vz"])
        msg.twist.angular.z = float(frame["yaw_rate"])
        self.publisher.publish(msg)
