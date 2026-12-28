"""真实 UDS，ROS 外部接口用同字段的桩替代。"""
import ast
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from ros_drivers.bridges import ros1_bridge, ros2_bridge
from ros_drivers.bridges.uds_server import BridgeServer, Telemetry, VEHICLE_FIELDS
from swarm_agent.adapters.px4_bridge import Px4BridgeAdapter
from swarm_agent.adapters.sim import SimAdapter
from swarm_agent.config import load_config
from swarm_agent.daemon import AgentDaemon
from swarm_common import Stream

ROOT = Path(__file__).resolve().parents[2]


def test_config_and_isolation():
    old = load_config(ROOT / "configs/agent.example.yaml")
    assert old.adapter_config == {} and isinstance(AgentDaemon(old).adapter, SimAdapter)
    cfg = load_config(ROOT / "configs/agent_px4.example.yaml")
    for source in ("sim", "real"):
        cfg.source_type = source
        adapter = AgentDaemon(cfg).adapter
        assert isinstance(adapter, Px4BridgeAdapter)
        assert adapter.device_profile.source_type == source and adapter.socket == cfg.adapter_config["bridge_socket"]
    for source, kind in (("real", "sim"), ("sim", "unknown"), ("bad", "px4_bridge")):
        cfg.source_type, cfg.adapter_type = source, kind
        with pytest.raises(ValueError):
            AgentDaemon(cfg)
    for folder in ("apps/swarm_agent", "packages"):
        for path in (ROOT / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                else:
                    continue
                assert not {n.split(".")[0] for n in names} & {"rospy", "rclpy", "mavsdk"}, path


def vehicle():
    fields = dict.fromkeys(VEHICLE_FIELDS, False)
    fields.update(connected=True, in_air=True, armed=True, flight_mode="HOLD", flight_phase="airborne",
                  status="connected", relative_altitude_m=2.5)
    return NS(**fields)


def twist():
    return NS(header=NS(), twist=NS(linear=NS(), angular=NS()))


@pytest.mark.parametrize("version", [1, 2])
def test_ros_mapping(monkeypatch, version):
    topics, calls = {}, []
    pub = Mock()
    for package, names in {
        "drone_interfaces.msg": ["VehicleState"], "drone_interfaces.srv": ["Takeoff"],
        "std_srvs.srv": ["Trigger", "SetBool"], "geometry_msgs.msg": ["TwistStamped"],
        "nav_msgs.msg": ["Odometry"], "sensor_msgs.msg": ["NavSatFix", "BatteryState"]
    }.items():
        classes = {name: type(name, (), {"Request": NS}) for name in names}
        if "TwistStamped" in classes:
            classes["TwistStamped"] = twist
        monkeypatch.setitem(sys.modules, package, NS(**classes))

    def subscribe(path, cls, cb):
        topics[path] = cb

    def publisher(path, cls, queue_size):
        assert path == "/drone/cmd_vel" and queue_size == 1
        return pub

    def proxy(path, cls):
        def invoke(**fields):
            calls.append((path, cls.__name__, fields))
            ok = {"accepted": True} if cls.__name__ == "Takeoff" else {"success": True}
            return NS(message="ok", **ok)
        return invoke

    def client(cls, path):
        def call_async(req):
            future = asyncio.get_running_loop().create_future()
            future.set_result(proxy(path, cls)(**vars(req)))
            return future
        return NS(call_async=call_async)

    if version == 1:
        ros = ros1_bridge.mapping(NS(Subscriber=subscribe, Publisher=publisher, ServiceProxy=proxy, Time=NS(now=lambda: 42)))
    else:
        ros = ros2_bridge.mapping(NS(create_subscription=lambda c, p, cb, n: subscribe(p, c, cb),
                                     create_publisher=lambda c, p, n: publisher(p, c, n), create_client=client,
                                     get_clock=lambda: NS(now=lambda: NS(to_msg=lambda: 42))))
    topics["/drone/state"](vehicle())
    vector = NS(x=1, y=2, z=3)
    topics["/drone/telemetry/odometry"](NS(pose=NS(pose=NS(position=vector, orientation=NS(w=1, x=0, y=0, z=0))),
                                          twist=NS(twist=NS(linear=vector))))
    topics["/drone/telemetry/gps/fix"](NS(status=NS(status=0), latitude=39, longitude=116, altitude=52))
    topics["/drone/telemetry/battery"](NS(percentage=0.86))
    data = ros.telemetry.snapshot()
    assert data["vehicle_state"] == vars(vehicle()) and data["ros_state_fresh"]
    assert data["odom"] == dict(valid=True, pos_enu=[1, 2, 3], vel_enu=[1, 2, 3], quat_wxyz=[1, 0, 0, 0])
    assert data["gps"] == dict(valid=True, lat_deg=39, lon_deg=116, alt_amsl_m=52)
    assert data["battery"] == dict(valid=True, percentage=86)
    ros.velocity(dict(frame_id="odom", vx=1, vy=2, vz=3, yaw_rate=-0.5))
    msg = pub.publish.call_args.args[0]
    assert msg.header.frame_id == "odom" and msg.header.stamp == 42
    assert msg.twist.linear == vector and msg.twist.angular.z == -0.5

    async def scenario():
        for action, name, cls, fields in [
            ("arm", "arm", "SetBool", dict(data=True)), ("disarm", "arm", "SetBool", dict(data=False)),
            ("takeoff", "takeoff", "Takeoff", dict(altitude_m=2.5)), ("land", "land", "Trigger", {}),
            ("hold", "hold", "Trigger", {}), ("offboard_start", "offboard", "SetBool", dict(data=True)),
            ("offboard_stop", "offboard", "SetBool", dict(data=False))
        ]:
            assert await ros.command(action, {"altitude_m": 2.5} if action == "takeoff" else {}) == (True, "ok")
            assert calls[-1] == ("/drone/control/" + name, cls, fields)

    asyncio.run(scenario())


async def until(check, timeout=2):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.005)


@pytest.fixture
def socket_path():
    # macOS 的 sockaddr_un 路径长度有限。
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        yield str(Path(root) / "test.sock")


def adapter_for(path):
    return Px4BridgeAdapter(None, dict(bridge_socket=path, cmd_timeout_s=0.15),
                            device_id="dev-test", agent_id="agt-test", source_type="sim")


def test_uds_roundtrip(socket_path):
    async def scenario():
        adapter = adapter_for(socket_path)
        telemetry = Telemetry()
        telemetry.state(vehicle())
        telemetry.charge(NS(percentage=0.75))
        requests, velocities = [], []
        slow = asyncio.Event()

        async def command(action, params):
            requests.append((action, params))
            if action == "takeoff":
                await slow.wait()
            return action != "arm", action

        async with BridgeServer(socket_path, telemetry.snapshot, command, velocities.append):
            await adapter.connect()
            try:
                await until(lambda: adapter.device_connected)
                sample = adapter.sample("s", 2)
                assert sample.armed and sample.in_air and sample.battery_percent == 75
                assert sample.flight_health.failsafe is sample.flight_health.armable is None
                assert sample.rel_alt_m == 2.5 and adapter.in_safe_hold
                pending = asyncio.create_task(adapter.execute("takeoff", {"alt_rel_m": 2.5}, 1))
                await until(lambda: requests)
                assert requests == [("takeoff", {"altitude_m": 2.5})]
                assert not await adapter.execute("disarm", {}, 1)
                assert len(requests) == 1
                denied = await adapter.execute("arm", {}, 1)
                assert not denied and denied.message == "arm" and not pending.done()
                slow.set()
                assert (await pending).message == "takeoff"
                assert await adapter.emergency_hold() and await adapter.emergency_land()
                frame = Stream(context_epoch=1, run_id="r", seq=1, timestamp_ms=0, mode="velocity",
                               frame="BODY_FLU", payload=dict(vx_f_mps=1, vy_l_mps=0, vz_u_mps=0.5))
                assert adapter.send_stream(frame)
                frame.payload["vx_f_mps"] = 30
                assert not adapter.send_stream(frame)
                adapter.cancel_motion()
                await until(lambda: len(velocities) == 2)
                assert velocities[0] == dict(type="cmd_vel", frame_id="base_link", vx=1, vy=0, vz=0.5, yaw_rate=0)
                assert velocities[1]["vx"] == velocities[1]["vz"] == 0
                telemetry.state(NS(**{**vars(vehicle()), "connected": False}))
                await until(lambda: not adapter.device_connected)
                assert not await adapter.execute("arm", {}, 1)
                telemetry.state(vehicle())
                await until(lambda: adapter.device_connected)
                # 状态推送仍在运行，源快照冻结不得被 20 Hz 重发续期。
                await until(lambda: not adapter.device_connected)
                assert adapter._writer and not adapter._writer.is_closing()
            finally:
                await adapter.disconnect()
        assert not adapter.device_connected and not adapter._pending and not Path(socket_path).exists()

    asyncio.run(scenario())


def test_timeout_late_ack_and_reconnect(socket_path, monkeypatch):
    async def scenario():
        adapter = adapter_for(socket_path)
        clients = asyncio.Queue()
        attempts = []
        original = asyncio.open_unix_connection

        async def connect(path):
            attempts.append(time.monotonic())
            return await original(path)

        monkeypatch.setattr(asyncio, "open_unix_connection", connect)
        telemetry = Telemetry()

        async def accept():
            reader, writer = await asyncio.wait_for(clients.get(), 3)
            telemetry.state(vehicle())
            writer.write(b'bad json\n[]\n{"type":"state"}\n' + json.dumps(telemetry.snapshot()).encode() + b'\n')
            await until(lambda: adapter.device_connected)
            return reader, writer

        def reply(writer, key):
            writer.write(json.dumps(dict(type="cmd_ack", req_id=key, accepted=True, message=key)).encode() + b"\n")

        server = await asyncio.start_unix_server(lambda r, w: clients.put_nowait((r, w)), socket_path)
        async with server:
            await adapter.connect()
            reader, writer = await accept()
            first_session = adapter.sample("s", 1).session_id
            result = await adapter.execute("arm", {}, 1)
            assert not result and "TimeoutError" in result.message and not adapter._pending
            old = json.loads(await reader.readline())["req_id"]
            task = asyncio.create_task(adapter.execute("hold", {}, 2))
            key = json.loads(await reader.readline())["req_id"]
            reply(writer, old)
            reply(writer, "unknown")
            reply(writer, key)
            assert (await task).message == key
            tasks = [asyncio.create_task(adapter.execute("land", {}, 3)) for _ in range(2)]
            for _ in tasks:
                await reader.readline()
            start = time.monotonic()
            writer.close()
            results = await asyncio.wait_for(asyncio.gather(*tasks), 0.1)
            assert all("ConnectionError" in r.message for r in results)
            assert not adapter.device_connected and not adapter._pending and not adapter.armed
        await until(lambda: len(attempts) == 3, 2)
        async with await asyncio.start_unix_server(lambda r, w: clients.put_nowait((r, w)), socket_path):
            reader, writer = await accept()
            assert adapter.session_gen == 2 and adapter.sample("s", 1).session_id != first_session
            for actual, expected in zip(attempts[1:], (0.5, 1.5, 3.5), strict=True):
                assert expected - 0.03 <= actual - start < expected + 0.4
            reply(writer, old)
            assert not adapter._pending
            await adapter.disconnect()
            assert await reader.read() == b""
            writer.close()

    asyncio.run(asyncio.wait_for(scenario(), 8))


def test_single_client_replacement(socket_path):
    async def scenario():
        telemetry = Telemetry()
        telemetry.state(vehicle())
        velocities = []
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def blocked(action, params):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async with BridgeServer(socket_path, telemetry.snapshot, blocked, velocities.append):
            old, writer = await asyncio.open_unix_connection(socket_path)
            assert json.loads(await old.readline())["type"] == "state"
            writer.write(b'{"type":"cmd","req_id":"1","action":"hold","params":{}}\n')
            await entered.wait()
            new, current = await asyncio.open_unix_connection(socket_path)
            await cancelled.wait()
            await old.read()
            writer.close()
            current.write(b'bad\n{"type":"cmd_vel","frame_id":"odom","vx":1,"vy":0,"vz":0,"yaw_rate":0}\n')
            await until(lambda: velocities)
            assert velocities[0]["vx"] == 1
            start = time.monotonic()
            for _ in range(5):
                assert json.loads(await new.readline())["type"] == "state"
            assert 0.16 < time.monotonic() - start < 0.5
            current.close()

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("version", [1, 2])
def test_driver_hold_release_and_disconnect(monkeypatch, version):
    """直接加载引入的节点，外部 ROS、MAVSDK 和线程提交用桩替换。"""
    import importlib.util
    import threading
    from concurrent.futures import Future

    root = ROOT / f"ros_drivers/ros{version}_drone_ws/src"
    fields = (root / "drone_interfaces/msg/VehicleState.msg").read_text().splitlines()
    assert {row.split()[1] for row in fields} == set(VEHICLE_FIELDS)
    for module, names in {
        "geometry_msgs.msg": "TwistStamped", "nav_msgs.msg": "Odometry",
        "sensor_msgs.msg": "BatteryState Imu NavSatFix NavSatStatus",
        "std_srvs.srv": "SetBool SetBoolResponse Trigger TriggerResponse",
        "drone_interfaces.msg": "VehicleState", "drone_interfaces.srv": "Takeoff TakeoffResponse",
        "mavsdk": "telemetry", "rclpy.node": "Node", "rclpy.executors": "ExternalShutdownException",
        "rclpy._rclpy_pybind11": "RCLError", "driver.command_store": "CommandStore",
        "driver.frame_transform": "mavsdk_quaternion_to_ros", "driver.mavsdk_connection": "MavsdkConnection",
        "driver.offboard_stream": "OffboardStream", "driver.vision_bridge": "VisionBridge"
    }.items():
        monkeypatch.setitem(sys.modules, module, NS(**{name: NS for name in names.split()}))
    for module in ("rospy", "rclpy", "driver"):
        monkeypatch.setitem(sys.modules, module, Mock())
    path = root / "drone_px4_node/drone_px4_node/node.py"
    spec = importlib.util.spec_from_file_location("driver.node", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    node = module.DronePx4Node.__new__(module.DronePx4Node)
    events = []

    def submit(coro):
        future = Future()
        future.set_result(asyncio.run(coro))
        return future

    async def hold():
        events.append("hold")

    async def stop():
        events.append("stop")
        node._offboard.active = False

    node._connection = NS(system=NS(action=NS(hold=hold)), submit=submit)
    node._snapshot = module.Snapshot(connected=True, flight_phase="airborne")
    node._shutting_down = False
    node._lock = threading.Lock()
    node.get_logger = Mock()
    node._commands = NS(clear=lambda: events.append("clear"))
    node._offboard = NS(active=True, stop=stop)
    for active in (True, False):
        events.clear()
        reply = node._hold(None) if version == 1 else node._hold(None, NS())
        assert reply.success and events == (["clear", "stop", "hold"] if active else ["clear", "hold"])
    node._offboard.active = True
    node._on_telemetry("armed", False)
    assert not node._offboard.active and events[-1] == "stop"
    node._on_connection(False, "disconnected")
    assert node._snapshot.flight_phase == "" and node._offboard is None
