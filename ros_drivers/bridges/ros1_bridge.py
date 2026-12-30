import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor

from .ros_mapping import RosMapping
from .uds_server import BridgeServer


def mapping(rospy):
    emergency = ThreadPoolExecutor(max_workers=2, thread_name_prefix="emergency")

    def service(path, cls):
        pool = emergency if path.endswith(("/hold", "/land")) else None

        async def call(fields):
            # rospy 服务为同步调用，每次独立代理，不能阻塞状态推送和急停。
            def invoke():
                return rospy.ServiceProxy(path, cls)(**fields)
            return await asyncio.get_running_loop().run_in_executor(pool, invoke)
        return call

    return RosMapping(rospy.Subscriber, lambda path, cls: rospy.Publisher(path, cls, queue_size=1),
                      service, rospy.Time.now)


async def main(path):
    import rospy

    rospy.init_node("swarm_px4_bridge")
    ros = mapping(rospy)
    async with BridgeServer(path, ros.telemetry.snapshot, ros.command, ros.velocity):
        while not rospy.is_shutdown():
            await asyncio.sleep(0.1)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
