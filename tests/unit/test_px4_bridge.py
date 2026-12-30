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
from swarm_common import Stream, uid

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

    ready = True

    def client(cls, path):
        def call_async(req):
            future = asyncio.get_running_loop().create_future()
            future.set_result(proxy(path, cls)(**vars(req)))
            return future
        return NS(call_async=call_async, service_is_ready=lambda: ready)

    if version == 1:
        ros = ros1_bridge.mapping(NS(Subscriber=subscribe, Publisher=publisher, ServiceProxy=proxy, Time=NS(now=lambda: 42)))
    else:
        ros = ros2_bridge.mapping(NS(create_subscription=lambda c, p, cb, n: subscribe(p, c, cb),
                                     create_publisher=lambda c, p, n: publisher(p, c, n), create_client=client,
                                     get_clock=lambda: NS(now=lambda: NS(to_msg=lambda: 42))))
    if version == 2:
        ready = False
        with pytest.raises(RuntimeError, match="unavailable"):
            asyncio.run(ros.command("arm", {}))
        assert not calls
        ready = True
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
        if version == 1:
            from concurrent.futures import ThreadPoolExecutor
            import threading

            # 耗尽默认池，hold 和 land 仍应通过独立通道响应。
            loop = asyncio.get_running_loop()
            loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
            gate = threading.Event()
            blocked = loop.run_in_executor(None, gate.wait)
            try:
                for action in ("hold", "land"):
                    assert await asyncio.wait_for(ros.command(action, {}), 1) == (True, "ok")
            finally:
                gate.set()
                await blocked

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
                assert not await adapter.execute("arm", {}, 1)
                assert not requests
                assert not await adapter.execute("takeoff", {}, 1)
                assert not requests
                telemetry.odom["valid"] = True
                telemetry.updated["odom"] = time.monotonic()
                healthy = vehicle()
                healthy.in_air, healthy.flight_phase = False, "ground"
                healthy.health_known = healthy.armable = healthy.local_position_ok = True
                telemetry.state(healthy)
                await until(lambda: adapter.sample("s", 3).flight_health.armable)
                pending = asyncio.create_task(adapter.execute("takeoff", {"alt_rel_m": 2.5}, 1))
                await until(lambda: requests)
                assert requests == [("takeoff", {"altitude_m": 2.5})]
                healthy.in_air, healthy.flight_phase = True, "airborne"
                telemetry.state(healthy)
                await until(lambda: adapter.in_air)
                assert not await adapter.execute("disarm", {}, 1)
                assert len(requests) == 1
                denied = await adapter.execute("arm", {}, 1)
                assert not denied and denied.message == "arm" and not pending.done()
                slow.set()
                assert (await pending).message == "takeoff"
                assert await adapter.emergency_hold() and await adapter.emergency_land()
                frame = Stream(context_epoch=1, run_id="r", seq=1, timestamp_ms=0, mode="velocity",
                               frame="BODY_FLU", payload=dict(vx_f_mps=1, vy_l_mps=0, vz_u_mps=0.5))
                await asyncio.sleep(0.51)
                telemetry.state(healthy)
                await until(lambda: adapter.send_stream(frame))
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
            healthy = vehicle()
            healthy.health_known = healthy.armable = True
            telemetry.state(healthy)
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
        try:
            future.set_result(asyncio.run(coro))
        except Exception as exc:
            future.set_exception(exc)
        return future

    async def hold():
        events.append("hold")

    async def stop():
        events.append("stop")
        node._offboard.active = False

    async def land():
        events.append("land")

    async def failed_stop():
        events.append("stop")
        raise RuntimeError("stop failed")

    node._connection = NS(system=NS(action=NS(hold=hold, land=land)), submit=submit)
    node._snapshot = module.Snapshot(connected=True, flight_phase="airborne")
    node._shutting_down = False
    node._lock = threading.Lock()
    node.get_logger = Mock()
    node._commands = NS(clear=lambda: events.append("clear"))
    node._offboard = NS(active=True, stop=stop)
    for active in (True, False):
        events.clear()
        reply = node._hold(None) if version == 1 else node._hold(None, NS())
        assert reply.success and events == ["clear", "stop", "hold"]
    node._offboard.stop = failed_stop
    events.clear()
    asyncio.run(node._hold_async())
    asyncio.run(node._land_async())
    assert events == ["stop", "hold", "stop", "land"]
    request = NS(data=False)
    reply = node._offboard_control(request) if version == 1 else node._offboard_control(request, NS())
    assert not reply.success and "stop failed" in reply.message
    node._offboard.stop = stop
    node._offboard.active = True
    node._on_telemetry("armed", False)
    assert not node._offboard.active and events[-1] == "stop"
    node._snapshot.flight_phase = "taking_off"
    node._snapshot.in_air = False
    node._on_telemetry("in_air", True)
    assert not node._snapshot.in_air
    node._snapshot.health = NS(is_armable=False, is_local_position_ok=True,
                               is_global_position_ok=True, is_home_position_ok=True)
    if version == 2:
        node._arm_require_global_position = True
        assert not node._armable(node._snapshot.health)
    else:
        node._simulation = False
        module.rospy.is_shutdown.return_value = False
        node.state_pub = Mock()
        node._snapshot.position_velocity_ned = NS(position=NS(down_m=-3))
        node._publish_state()
        assert node.state_pub.publish.call_args.args[0].relative_altitude_m == 3
    node._snapshot.armed = node._snapshot.offboard = True
    node._snapshot.battery = node._snapshot.euler = node._snapshot.position = NS()
    node._on_connection(False, "disconnected")
    assert node._snapshot == module.Snapshot(connected=False, connection_status="disconnected")
    assert node._offboard is None


def daemon_for(path, *, active=True, **settings):
    cfg = load_config(ROOT / "configs/agent_px4.example.yaml")
    cfg.source_type = "sim"
    cfg.adapter_config.update(bridge_socket=path, **settings)
    daemon = AgentDaemon(cfg)
    daemon.client = NS(control=NS(closed=False, send=Mock(), last_seen=time.monotonic(), last_rtt_ms=1))
    if active:
        daemon.schedule.active = "r"
        daemon.schedule.running_since = time.monotonic()
        daemon.motion.grant()
    return daemon


def reports(daemon, kind="event.report"):
    return [call.args[1] for call in daemon.channel.send.call_args_list if call.args[0] == kind]


def velocity(daemon, **values):
    payload = dict(vx_mps=1, vy_mps=0, vz_mps=0, yaw_rate_radps=0)
    payload.update(values)
    return Stream(context_epoch=daemon.epoch, run_id="r", seq=1, timestamp_ms=0,
                  mode="velocity", frame="ENU", payload=payload)


class FakeDriver:
    def __init__(self):
        self.v = vehicle()
        self.telemetry = Telemetry()
        self.telemetry.odom.update(valid=True, pos_enu=[1, 2, 3], vel_enu=[1, 0, 0])
        self.frozen = False
        self.auto_offboard = True
        self.calls = []
        self.velocities = []
        self.gates = {}
        self.reject = None

    def snapshot(self):
        if not self.frozen:
            self.telemetry.state(self.v)
            self.telemetry.updated.update(odom=time.monotonic(), battery=time.monotonic())
        return self.telemetry.snapshot()

    async def command(self, action, params):
        self.calls.append(action)
        if action in self.gates:
            await self.gates[action].wait()
        if self.reject == action:
            return False, "denied"
        if action == "offboard_start" and self.auto_offboard:
            self.v.flight_mode, self.v.offboard = "OFFBOARD", True
        if action in ("hold", "land", "offboard_stop"):
            self.v.flight_mode, self.v.offboard = ("LAND" if action == "land" else "HOLD"), False
        return True, action

    def server(self, path):
        return BridgeServer(path, self.snapshot, self.command, self.velocities.append)


async def connect(daemon):
    await daemon.adapter.connect()
    await until(lambda: daemon.adapter.device_connected)


async def enter(daemon):
    await until(lambda: daemon.motion.stream(velocity(daemon)))
    await until(lambda: daemon.adapter.offboard_state == "OFFBOARD_ACTIVE")
    await until(lambda: daemon.adapter.flight_mode == "OFFBOARD")


def test_s1_s10_source_and_ground(socket_path):
    from swarm_comm.realtime import RealtimeStateStore
    from swarm_comm.server import NodeSession
    from swarm_common import Sample

    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        node = NodeSession("a", "", d.config.comm_config)
        node.control = node.stream = d.channel
        store = RealtimeStateStore({"a": node}, "", "")

        async with driver.server(socket_path):
            await connect(d)
            await enter(d)
            driver.frozen = True
            first = d.sample("s", 123)
            node.sync = d.snapshot()
            assert node.sample(d.channel, d.channel, Sample(**first))
            status = store.telemetry()["a"]
            assert status["agent_online"] and status["device_connected"] and status["telemetry_freshness"] == "FRESH"
            assert first["z_up_m"] is first["enu_pose"]["z_up_m"] is first["lat_deg"] is None
            for key in ("armable", "local_position_ok", "global_position_ok", "home_position_ok", "failsafe"):
                assert first["flight_health"][key] is None
            for i in range(4):
                await asyncio.sleep(0.05)
                assert d.sample("s", 124+i) == first
                assert not node.sample(d.channel, d.channel, Sample(**first))
            await until(lambda: d.motion.state == "DETACHED")
            node.sync = d.snapshot()
            assert store.telemetry()["a"]["telemetry_freshness"] == "STALE"
            assert not d.adapter.send_stream(velocity(d))
            driver.v.connected = False
            driver.frozen = False
            await until(lambda: len(reports(d)) >= 2)
            await asyncio.sleep(0.12)
            assert [e["code"] for e in reports(d)] == ["ROS_STATE_STALE", "PX4_DISCONNECTED"]
            assert not d.adapter.device_connected and not d.motion.stream(velocity(d))
            driver.v.connected = True
            await until(lambda: d.adapter.device_connected)
            assert not d.active and not d.motion.stream(velocity(d))
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_s2_s6_actions(socket_path):
    from swarm_common import Command, uid

    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        v = driver.v

        def ground():
            v.in_air, v.armed, v.landed = False, False, True
            v.flight_phase, v.relative_altitude_m = "ground", 0

        async def basic(action, **params):
            cmd = Command(cmd_id=uid("cmd"), cmd_seq=1, context_epoch=d.epoch, run_id="r",
                          capability="control.basic", action=action, params=params, timestamp_ms=0)
            return (await d.motion.discrete(cmd)).status

        async def completed():
            await until(lambda: d.motion.current is None)
            assert reports(d, "control.status")[-1]["status"] == "SUCCEEDED"

        ground()
        async with driver.server(socket_path):
            await connect(d)
            assert await basic("arm") == "REJECTED"
            v.health_known = v.local_position_ok = True
            await until(lambda: d.adapter.sample("s", 1).flight_health.armable is False)
            assert await basic("arm") == "REJECTED" and not driver.calls
            v.armable = True
            await until(lambda: d.adapter.sample("s", 1).flight_health.armable)
            for flight in range(2):
                assert await basic("arm") == "ACCEPTED"
                v.armed = True
                await completed()
                assert await basic("takeoff", alt_rel_m=11) == "REJECTED"
                assert await basic("takeoff", alt_rel_m=2) == "ACCEPTED"
                v.in_air, v.landed, v.flight_phase, v.relative_altitude_m = True, False, "taking_off", 2
                await asyncio.sleep(0.1)
                assert d.motion.current
                v.flight_phase, v.relative_altitude_m = "airborne", 1
                await asyncio.sleep(0.1)
                assert d.motion.current
                v.relative_altitude_m = 1.95 if flight == 0 else 2
                await completed()
                await enter(d)
                assert await basic("land") == "ACCEPTED"
                ground()
                await completed()
                assert d.adapter.offboard_state == "OFFBOARD_IDLE" and not d.adapter.control_lost
            assert driver.calls == ["arm", "takeoff", "offboard_start", "land"] * 2
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_sitl_takeoff_stable_outside_tolerance(socket_path, monkeypatch):
    from swarm_common import Command, uid

    async def scenario():
        d = daemon_for(socket_path)
        driver = FakeDriver()
        driver.v.in_air = False
        driver.v.relative_altitude_m = 1.80
        async with driver.server(socket_path):
            await connect(d)
            cmd = Command(cmd_id=uid("cmd"), cmd_seq=1, context_epoch=d.epoch, run_id="r",
                          capability="control.basic", action="takeoff", params={"alt_rel_m": 2}, timestamp_ms=0)
            assert (await d.motion.discrete(cmd)).status == "ACCEPTED"
            driver.v.in_air = True
            await asyncio.sleep(0.08)
            # 墙钟跨越 1 小时也不能让 2 秒悬停判据提前满足。
            monkeypatch.setattr(time, "time_ns", lambda: 3_600_000_000_000_000_000)
            await asyncio.sleep(0.15)
            assert d.motion.current
            await until(lambda: d.motion.current is None, timeout=4)
            status = reports(d, "control.status")[-1]
            assert status["status"] == "FAILED" and "1.80 m" in status["message"]
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_s3_s4_motion_and_coordinates(socket_path):
    import math
    from swarm_comm.channel import Channel, periodic

    async def scenario():
        d = daemon_for(socket_path, common_height_calibrated=True)
        a = d.adapter
        driver = FakeDriver()
        odom = driver.telemetry.odom
        odom["vel_enu"][2] = 0.4
        driver.telemetry.battery.update(valid=True, percentage=105)
        gate = driver.gates["offboard_start"] = asyncio.Event()
        async with driver.server(socket_path):
            await connect(d)
            for angle in (0, math.pi/2, -math.pi/2, math.pi):
                odom["quat_wxyz"] = [math.cos(angle/2), 0, 0, math.sin(angle/2)]
                await until(lambda: a.sample("s", 1).enu_pose["yaw_rad"] == pytest.approx(angle))
            assert not d.motion.stream(velocity(d))
            odom["vel_enu"][2] = 0
            await asyncio.sleep(0.15)
            assert not d.motion.stream(velocity(d)) and not driver.calls
            offset, a.offset = a.offset, None
            assert a.sample("s", 1).z_up_m == 3
            a.offset = offset
            a.offset.dx_m, a.offset.dy_m, a.offset.dz_m = 4, 5, 6
            a.offset.dyaw_rad = math.pi/2
            sample = a.sample("s", 1)
            assert sample.battery_percent == 100 and sample.z_up_m == 9
            assert sample.enu_pose == pytest.approx(dict(x_e_m=2, y_n_m=6, z_up_m=9, z_rel_m=2.5, yaw_rad=-math.pi/2))
            assert sample.enu_vel == pytest.approx(dict(vx_e_mps=0, vy_n_mps=1, vz_u_mps=0))
            await asyncio.sleep(0.5)
            for bad in [dict(vx_mps=math.nan), dict(vy_mps=math.inf), dict(vx_mps=2, vy_mps=1),
                        dict(vz_mps=1.1), dict(yaw_rate_radps=-1.1)]:
                assert not d.motion.stream(velocity(d, **bad))
            for _ in range(3):
                assert d.motion.stream(velocity(d))
            await until(lambda: len(driver.velocities) == 3 and driver.calls)
            assert driver.calls == ["offboard_start"] and a.offboard_state == "OFFBOARD_ENTERING"
            assert driver.velocities[0]["frame_id"] == "odom"
            assert driver.velocities[0]["vx"] == pytest.approx(0) and driver.velocities[0]["vy"] == -1
            # 服务回执挂起期间仍可按节拍入队心跳。
            channel = Channel(d.config.agent_id, "ground", None, Mock())
            heartbeat = asyncio.create_task(periodic(0.02, channel.ping))
            try:
                await until(lambda: len(channel.pings) >= 3, 0.3)
                assert a.offboard_state == "OFFBOARD_ENTERING"
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)
            a.release_control()
            await until(lambda: "offboard_stop" in driver.calls)
            gate.set()
            await until(lambda: not a._pending)
            assert a.offboard_state == "OFFBOARD_IDLE"
            await enter(d)
            d.motion._interrupt()
            await until(lambda: driver.velocities[-1]["vx"] == driver.velocities[-1]["vy"] == 0)
            assert a.offboard_state == "OFFBOARD_ACTIVE" and driver.calls.count("offboard_stop") == 2
            await a.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["taking_off", "offboard", "late"])
def test_s5_hold(socket_path, phase):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        driver.v.flight_mode, driver.v.flight_phase = "TAKEOFF", "taking_off"
        if phase == "late":
            gate = driver.gates["hold"] = asyncio.Event()
        async with driver.server(socket_path):
            await connect(d)
            if phase == "offboard":
                driver.v.flight_phase = "airborne"
                await enter(d)
            await d.motion.hold("LINK_LOST")
            assert driver.calls[-1] == "hold"
            if phase == "late":
                assert reports(d)[-1]["code"] == "HOLD_TIMEOUT"
                gate.set()
                await until(lambda: d.adapter.in_safe_hold)
                assert not d.active and d.motion.state == "DETACHED" and not d.adapter._pending
            else:
                assert d.motion.hold_feedback == "CONFIRMED" and d.adapter.in_safe_hold
                assert d.motion.state == "HOLDING" and not d.adapter.control_lost
            await d.adapter.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("mode,reason", [
    ("POSCTL", "RC_OVERRIDE"), ("HOLD", "CONTROL_LOST"), ("LAND", "CONTROL_LOST"),
    ("UNKNOWN", "CONTROL_LOST"), ("RETURN_TO_LAUNCH", "CONTROL_LOST"),
    ("failsafe", "FAILSAFE"), ("jump", "POSITION_FAULT"), ("lost", "POSITION_FAULT"),
])
def test_s7_s8_and_position(socket_path, mode, reason):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        v = driver.v
        v.health_known = v.local_position_ok = True
        async with driver.server(socket_path):
            await connect(d)
            await enter(d)
            epoch = d.epoch
            if mode == "jump":
                driver.telemetry.odom["pos_enu"][0] += 10
            elif mode == "lost":
                v.local_position_ok = False
            elif mode == "failsafe":
                v.failsafe_known = v.failsafe = True
            else:
                v.flight_mode, v.offboard = mode, False
            await until(lambda: d.motion.state == "DETACHED")
            assert not d.active and d.motion.resume("r", epoch)
            assert d.adapter.rc_override == d.adapter.takeover_seen == (reason == "RC_OVERRIDE")
            assert d.adapter.control_lost == (reason == "CONTROL_LOST")
            assert d.adapter.offboard_state == "OFFBOARD_IDLE"
            assert not d.adapter.send_stream(velocity(d)) and not await d.adapter.execute("arm", {}, 1)
            await asyncio.sleep(0.12)
            assert [(e["code"], e["severity"]) for e in reports(d)] == [(reason, "CRITICAL")]
            assert driver.calls.count("offboard_start") == 1 and driver.velocities[-1]["vx"] == 0
            cfg = dict(run_id="next", kind="main_task", grant_control=True,
                       package_id="central", version="1", manifest_hash="hash")
            assert (await d.start(cfg))["status"] == "REJECTED"
            v.flight_mode, v.offboard, v.failsafe = "HOLD", False, False
            v.armed, v.in_air, v.landed, v.local_position_ok = False, False, True, True
            v.flight_phase = "ground"
            await until(lambda: not d.adapter.armed)
            assert (await d.start(cfg))["status"] == "READY"
            assert d.active == "next" and not d.adapter.safety_fault
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_s9_sigkill_and_socket_ownership(socket_path):
    async def scenario():
        path = Path(socket_path)
        driver = FakeDriver()
        path.write_text("keep")
        with pytest.raises(FileExistsError):
            async with driver.server(path):
                pytest.fail("误删普通文件")
        assert path.read_text() == "keep"
        path.unlink()
        async with await asyncio.start_unix_server(lambda r, w: w.close(), socket_path):
            with pytest.raises(OSError):
                async with driver.server(path):
                    pytest.fail("抢占监听中的 socket")
            assert path.is_socket()

        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", """
import asyncio, sys
from types import SimpleNamespace
from ros_drivers.bridges.uds_server import BridgeServer, Telemetry

async def main():
    telemetry = Telemetry()
    def snapshot():
        telemetry.state(SimpleNamespace(**fields))
        return telemetry.snapshot()
    async with BridgeServer(sys.argv[1], snapshot, None, None):
        print("ready", flush=True)
        await asyncio.Event().wait()
""" + f"fields = {vars(vehicle())!r}\nasyncio.run(main())", socket_path, cwd=ROOT, stdout=asyncio.subprocess.PIPE)
        d = daemon_for(socket_path)
        try:
            assert await asyncio.wait_for(child.stdout.readline(), 3) == b"ready\n"
            await connect(d)
            session = d.sample("s", 1)["session_id"]
            with pytest.raises(BlockingIOError):
                async with driver.server(socket_path):
                    pytest.fail("抢占活跃 Bridge")
            assert d.adapter.device_connected
        finally:
            if child.returncode is None:
                child.kill()
            await child.wait()
        await until(lambda: not d.adapter.device_connected)
        assert path.is_socket() and not d.active and d.motion.state == "DETACHED"
        assert reports(d)[-1]["code"] == "BRIDGE_DISCONNECTED"
        async with driver.server(socket_path):
            await until(lambda: d.adapter.device_connected)
            sample = d.sample("s", 999)
            assert sample["session_id"] != session and sample["sample_seq"] == 1
            assert not d.motion.stream(velocity(d))
            await d.adapter.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["OFFBOARD_TIMEOUT", "OFFBOARD_REJECTED", "PX4_DISCONNECTED"])
def test_s3_s10_revoke_on_failure(socket_path, reason):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05, cmd_timeout_s=0.25)
        driver = FakeDriver()
        async with driver.server(socket_path):
            await connect(d)
            if reason == "PX4_DISCONNECTED":
                await enter(d)
                driver.v.connected = False
            else:
                if reason == "OFFBOARD_TIMEOUT":
                    driver.gates["offboard_start"] = asyncio.Event()
                else:
                    driver.reject = "offboard_start"
                await until(lambda: d.motion.stream(velocity(d)))
            await until(lambda: d.motion.state == "DETACHED")
            assert reports(d)[-1]["code"] == reason
            assert not d.active and not d.adapter._pending and d.adapter.offboard_state == "OFFBOARD_IDLE"
            assert not d.motion.stream(velocity(d))
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_offboard_ack_before_telemetry(socket_path):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        driver.auto_offboard = False
        async with driver.server(socket_path):
            await connect(d)
            await until(lambda: d.motion.stream(velocity(d)))
            await until(lambda: d.adapter.offboard_state == "OFFBOARD_ACTIVE")
            first = d.sample("s", 1)["sample_seq"]
            await until(lambda: d.sample("s", 2)["sample_seq"] >= first + 3)
            assert d.adapter.flight_mode == "HOLD" and d.motion.state == "ACTIVE"
            assert not d.adapter.control_lost and not reports(d)
            driver.v.flight_mode, driver.v.offboard = "OFFBOARD", True
            await until(lambda: d.adapter.flight_mode == "OFFBOARD")
            driver.v.flight_mode, driver.v.offboard = "HOLD", False
            await until(lambda: d.motion.state == "DETACHED", 0.3)
            assert d.adapter.control_lost and not d.active
            assert reports(d)[-1]["code"] == "CONTROL_LOST"
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_offboard_unconfirmed_timeout(socket_path):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05, offboard_confirm_timeout_s=0.25)
        driver = FakeDriver()
        driver.auto_offboard = False
        async with driver.server(socket_path):
            await connect(d)
            await until(lambda: d.motion.stream(velocity(d)))
            await until(lambda: d.adapter.offboard_state == "OFFBOARD_ACTIVE")
            start = time.monotonic()
            await until(lambda: d.motion.state == "DETACHED", 0.6)
            assert time.monotonic() - start >= 0.22
            assert d.adapter.device_connected and d.adapter.control_lost and not d.active
            assert reports(d)[-1]["code"] == "CONTROL_LOST"
            assert not d.adapter.send_stream(velocity(d))
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_idle_bridge_reconnect(socket_path):
    async def scenario():
        d = daemon_for(socket_path, active=False)
        driver = FakeDriver()
        await d.adapter.connect()
        await until(lambda: reports(d))
        assert reports(d)[0]["code"] == "BRIDGE_DISCONNECTED"
        assert reports(d)[0]["severity"] == "WARN" and d.snapshot().control_state == "IDLE"
        async with driver.server(socket_path):
            await until(lambda: d.snapshot().device_connected)
            assert d.snapshot().control_state == "IDLE"
            driver.v.flight_mode = "POSCTL"
            await until(lambda: d.adapter.rc_override)
            assert not d.adapter.takeover_seen
            assert reports(d)[-1]["severity"] == "CRITICAL" and d.snapshot().control_state == "IDLE"
            assert not await d.adapter.emergency_hold()
            driver.v.flight_mode = "HOLD"
            await until(lambda: not d.adapter.rc_override)
            assert await d.adapter.emergency_hold()
            await d.adapter.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["RC_OVERRIDE", "FAILSAFE", "CONTROL_LOST"])
def test_offboard_grace_does_not_delay_safety(socket_path, reason):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        driver.auto_offboard = False
        async with driver.server(socket_path):
            await connect(d)
            await until(lambda: d.motion.stream(velocity(d)))
            await until(lambda: d.adapter.offboard_state == "OFFBOARD_ACTIVE")
            if reason == "RC_OVERRIDE":
                driver.v.flight_mode = "POSCTL"
            elif reason == "FAILSAFE":
                driver.v.failsafe_known = driver.v.failsafe = True
            else:
                driver.v.in_air = False
            await until(lambda: d.motion.state == "DETACHED", 0.3)
            assert reports(d)[-1]["code"] == reason
            assert d.adapter.control_lost == (reason == "CONTROL_LOST")
            await d.adapter.disconnect()

    asyncio.run(scenario())


@pytest.mark.parametrize("version", [1, 2])
def test_driver_axes_and_offboard_races(monkeypatch, version):
    import importlib.util
    from unittest.mock import AsyncMock

    root = ROOT / f"ros_drivers/ros{version}_drone_ws/src/drone_px4_node/drone_px4_node"

    def load(name):
        spec = importlib.util.spec_from_file_location("driver." + name, root / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, spec.name, module)
        spec.loader.exec_module(module)
        return module

    transform = load("frame_transform")
    for yaw, forward, right in [(0, 2, 1), (90, 1, -2), (180, -2, -1), (-90, -1, 2)]:
        for sign in (-1, 1):
            v = transform.ros_odom_to_mavsdk_body(sign, 2 * sign, 3, 0, yaw)
            assert (v.forward_m_s, v.right_m_s, v.down_m_s) == pytest.approx((sign*forward, sign*right, -3))
    monkeypatch.setitem(sys.modules, "mavsdk.offboard", NS(VelocityBodyYawspeed=Mock()))
    stream_class = load("offboard_stream").OffboardStream

    async def scenario():
        gate = asyncio.Event()
        rpc = NS(start=AsyncMock(side_effect=gate.wait), stop=AsyncMock(), set_velocity_body=AsyncMock())
        cmd = NS(frame_id="base_link", x=0, y=0, z=0, yaw_rate=0)
        stream = stream_class(NS(offboard=rpc), NS(get=lambda: (cmd, True)), lambda: 0)
        start = asyncio.create_task(stream.start())
        await until(lambda: rpc.start.await_count)
        stop = asyncio.create_task(stream.stop())
        await asyncio.sleep(0)
        gate.set()
        with pytest.raises(RuntimeError, match="superseded"):
            await start
        await stop
        assert not stream.active and rpc.stop.await_count == 1
        await stream.start()
        rpc.stop.side_effect = RuntimeError("stop failed")
        with pytest.raises(RuntimeError, match="stop failed"):
            await stream.stop()
        rpc.stop.side_effect = None
        await stream.stop()
        await stream.start()
        rpc.set_velocity_body.side_effect = RuntimeError("setpoint failed")
        await until(lambda: rpc.stop.await_count == 4)
        assert not stream.active
        rpc.set_velocity_body.side_effect = None
        await stream.start()
        rpc.set_velocity_body.side_effect = RuntimeError("zero failed")
        await stream.stop()
        assert not stream.active and rpc.stop.await_count == 5

    asyncio.run(scenario())


def test_uds_serial_writes_and_disconnect_stop(socket_path, monkeypatch):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        draining = set()
        collisions = []
        drain = asyncio.StreamWriter.drain

        async def slow(writer):
            if writer in draining:
                collisions.append(writer)
            draining.add(writer)
            try:
                await asyncio.sleep(0.012)
                await drain(writer)
            finally:
                draining.discard(writer)

        monkeypatch.setattr(asyncio.StreamWriter, "drain", slow)
        async with driver.server(socket_path):
            await connect(d)
            replies = await asyncio.gather(*(d.adapter.execute("hold", {}, i) for i in range(12)))
            assert all(replies) and not collisions
            await enter(d)
            await d.adapter.disconnect()
            await until(lambda: "offboard_stop" in driver.calls)
            assert driver.velocities[-1] == dict(type="cmd_vel", frame_id="base_link",
                                                 vx=0, vy=0, vz=0, yaw_rate=0)
            assert not collisions

    asyncio.run(scenario())


def test_px4_emergency_and_backpressure(socket_path, monkeypatch):
    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        request = NS(cmd_id=uid("cmd"), action="hold")
        async with driver.server(socket_path):
            await connect(d)
            await enter(d)
            transport = d.adapter._writer.transport
            with monkeypatch.context() as patch:
                patch.setattr(transport, "get_write_buffer_size", lambda: transport.get_write_buffer_limits()[1])
                assert not d.motion.stream(velocity(d))
            assert (await d.emergency(request)).status == "ACCEPTED"
            assert driver.calls == ["offboard_start", "hold"]
            await d.adapter.disconnect()
            assert (await d.emergency(request)).status == "REJECTED"

    asyncio.run(scenario())


def test_px4_late_basic_ack(socket_path):
    async def scenario():
        driver = FakeDriver()
        adapter = adapter_for(socket_path)
        gate = asyncio.Event()
        driver.v.in_air = False
        driver.gates.update(takeoff=gate, land=gate)
        async with driver.server(socket_path):
            await adapter.connect()
            await until(lambda: adapter.device_connected)
            asyncio.get_running_loop().call_later(6, gate.set)
            replies = await asyncio.gather(adapter.execute("takeoff", {"alt_rel_m": 2}, 1),
                                           adapter.execute("land", {}, 2))
            assert all(replies)
            await adapter.disconnect()

    asyncio.run(scenario())


def test_px4_monitor_preemption_and_failsafe(socket_path):
    from swarm_common import Command

    async def scenario():
        d = daemon_for(socket_path, stable_airborne_s=0.05)
        driver = FakeDriver()
        driver.v.in_air = False
        driver.v.flight_phase = "taking_off"
        async with driver.server(socket_path):
            await connect(d)
            cmd = Command(cmd_id=uid("cmd"), cmd_seq=1, context_epoch=d.epoch, run_id="r",
                          capability="control.basic", action="takeoff", params={"alt_rel_m": 2}, timestamp_ms=0)
            assert (await d.motion.discrete(cmd)).status == "ACCEPTED"
            token = d.motion.motion_token
            assert not d.motion.stream(velocity(d))
            driver.v.in_air = True
            driver.v.flight_phase = "airborne"
            await until(lambda: d.adapter.can_stream(velocity(d)))
            for value in [100, float("nan"), "bad", None]:
                assert not d.motion.stream(velocity(d, vx_mps=value))
            assert d.motion.motion_token == token and d.motion.source == "control.basic:takeoff"
            driver.v.failsafe_known = driver.v.failsafe = True
            await until(lambda: not d.active)
            result = reports(d, "control.status")[-1]
            assert result["status"] == "FAILED" and result["message"] == "飞控保护已触发"
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_real_height_tolerance_and_landed_drift(socket_path):
    from swarm_common import Command

    async def scenario():
        cfg = load_config(ROOT / "configs/agent_px4.example.yaml")
        cfg.source_type = "real"
        cfg.adapter_config.update(bridge_socket=socket_path, takeoff_tolerance_m=0.2)
        d = AgentDaemon(cfg)
        d.schedule.active = "r"
        d.schedule.running_since = time.monotonic()
        d.motion.grant()
        statuses = []
        d.motion.on_status = lambda item, local: statuses.append(item.status)
        driver = FakeDriver()
        driver.v.in_air = False
        async with driver.server(socket_path):
            await connect(d)
            for action, alt in [("takeoff", 1.85), ("land", 0.25)]:
                cmd = Command(cmd_id=uid("cmd"), cmd_seq=1, context_epoch=d.epoch, run_id="r",
                              capability="control.basic", action=action,
                              params={"alt_rel_m": 2} if action == "takeoff" else {}, timestamp_ms=0)
                assert (await d.motion.discrete(cmd)).status == "ACCEPTED"
                driver.v.relative_altitude_m = alt
                driver.v.in_air = action == "takeoff"
                if action == "land":
                    driver.v.flight_phase, driver.v.landed, driver.v.in_air = "ground", True, False
                await until(lambda: d.motion.current is None)
            assert statuses == ["SUCCEEDED", "SUCCEEDED"]
            await d.adapter.disconnect()

    asyncio.run(scenario())


def test_bridge_start_sigterm(tmp_path):
    import os
    import subprocess

    for name in ("roslaunch", "python3"):
        child = tmp_path / name
        child.write_text('#!/bin/bash\necho $$ > "$TRACE/' + name + '.pid"\nexec sleep 30\n')
        child.chmod(0o700)
    env = dict(os.environ, ROS_VERSION="1", TRACE=str(tmp_path), PATH=f"{tmp_path}:" + os.environ["PATH"])
    parent = subprocess.Popen(["bash", "ros_drivers/bridges/start.sh", "unused", "unused"],
                              cwd=ROOT, env=env, start_new_session=True)
    try:
        for _ in range(100):
            if all((tmp_path / (name + ".pid")).exists() for name in ("roslaunch", "python3")):
                break
            time.sleep(0.02)
        children = [int(f.read_text()) for f in tmp_path.glob("*.pid")]
        assert len(children) == 2 and parent.poll() is None
        parent.terminate()
        assert parent.wait(timeout=3) == 143
        for pid in children:
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()


@pytest.mark.parametrize("version", [1, 2])
def test_velocity_limits(version):
    import math
    import runpy

    path = ROOT / f"ros_drivers/ros{version}_drone_ws/src/drone_px4_node/drone_px4_node/command_store.py"
    store = runpy.run_path(str(path))["CommandStore"](max_speed_m_s=2, max_vertical_speed_m_s=0.5)
    for z in (3, -3):
        assert store.update(2, 2, z, 0, "odom")[0]
        cmd, fresh = store.get()
        assert fresh and math.hypot(cmd.x, cmd.y, cmd.z) == pytest.approx(2)
        assert abs(cmd.z) <= 0.5
        store.update(0, 0, z, 0, "odom")
        assert store.get()[0].z == math.copysign(0.5, z)


def test_sensor_expiry_and_orientation():
    data = Telemetry()
    state = vehicle()
    data.state(state)
    vector = NS(x=0, y=0, z=0)
    quat = NS(w=0, x=0, y=0, z=0)
    msg = NS(pose=NS(pose=NS(position=vector, orientation=quat)), twist=NS(twist=NS(linear=vector)))
    data.odometry(msg)
    assert not data.snapshot()["odom"]["valid"]
    quat.w = 1
    for disconnect in (False, True):
        data.odometry(msg)
        data.fix(NS(status=NS(status=0), latitude=39, longitude=116, altitude=12))
        data.charge(NS(percentage=0.5))
        names = ("odom", "gps", "battery")
        assert all(data.snapshot()[name]["valid"] for name in names)
        if disconnect:
            state.connected = False
            data.state(state)
        else:
            for name in names:
                data.updated[name] -= 2
        assert not any(data.snapshot()[name]["valid"] for name in names)


def test_vision_waits_for_ned(monkeypatch):
    import importlib.util

    for name in ("mavsdk", "nav_msgs.msg", "rclpy.node", "std_srvs.srv", "driver.vision_transform", "numpy"):
        monkeypatch.setitem(sys.modules, name, Mock())
    path = ROOT / "ros_drivers/ros2_drone_ws/src/drone_px4_node/drone_px4_node/vision_bridge.py"
    spec = importlib.util.spec_from_file_location("driver.vision_bridge", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    bridge = module.VisionBridge.__new__(module.VisionBridge)
    bridge._snapshot = lambda: NS(connected=True, quaternion=NS(), health=NS(is_local_position_ok=True),
                                  position_velocity_ned=None)
    bridge._require_landed = False
    bridge._alignment_position_mode = "px4"
    bridge._log_waiting = Mock()
    bridge._try_align(NS())
    bridge._log_waiting.assert_called_once()
