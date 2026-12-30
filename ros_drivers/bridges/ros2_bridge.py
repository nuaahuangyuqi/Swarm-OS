import asyncio
import sys

from .ros_mapping import RosMapping
from .uds_server import BridgeServer


def mapping(node):
    def service(path, cls):
        client = node.create_client(cls, path)

        async def call(fields):
            if not client.service_is_ready():
                raise RuntimeError("ROS 2 service unavailable")
            pending = client.call_async(cls.Request(**fields))
            try:
                while not pending.done():
                    await asyncio.sleep(0.01)
                return pending.result()
            finally:
                if not pending.done():
                    client.remove_pending_request(pending)
        return call

    return RosMapping(lambda path, cls, cb: node.create_subscription(cls, path, cb, 10),
                      lambda path, cls: node.create_publisher(cls, path, 1),
                      service, lambda: node.get_clock().now().to_msg())


async def main(path):
    import rclpy

    rclpy.init(args=[])
    node = rclpy.create_node("swarm_px4_bridge")
    try:
        ros = mapping(node)
        async with BridgeServer(path, ros.telemetry.snapshot, ros.command, ros.velocity):
            while rclpy.ok():
                rclpy.spin_once(node, timeout_sec=0)
                await asyncio.sleep(0.001)
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
