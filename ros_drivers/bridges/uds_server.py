"""ROS 侧共享的单客户端 UDS 服务。兼容 Noetic 的 Python 3.8。"""
import asyncio
import fcntl
import json
import logging
import math
import os
import socket
import stat
import time

VEHICLE_FIELDS = (
    "connected armed in_air landed offboard failsafe failsafe_known armable health_known "
    "local_position_ok global_position_ok home_position_ok flight_mode status relative_altitude_m flight_phase"
).split()
ACTIONS = ("arm", "disarm", "takeoff", "land", "hold", "offboard_start", "offboard_stop")


def xyz(point):
    return [point.x, point.y, point.z]


class Telemetry:
    def __init__(self):
        self.vehicle = None
        self.updated = {}
        self.odom = dict(valid=False, pos_enu=[0]*3, vel_enu=[0]*3, quat_wxyz=[1, 0, 0, 0])
        self.gps = dict(valid=False, lat_deg=0, lon_deg=0, alt_amsl_m=0)
        self.battery = dict(valid=False, percentage=0)

    def state(self, msg):
        if not math.isfinite(msg.relative_altitude_m):
            logging.warning("忽略非有限高度的 ROS 状态")
            return
        if not msg.connected:
            self.updated.clear()
        self.vehicle = time.monotonic(), {key: getattr(msg, key) for key in VEHICLE_FIELDS}

    def odometry(self, msg):
        pose = msg.pose.pose
        q = pose.orientation
        pos, vel, quat = xyz(pose.position), xyz(msg.twist.twist.linear), [q.w, q.x, q.y, q.z]
        if not all(map(math.isfinite, pos + vel + quat)) or math.hypot(*quat) <= 1e-6:
            self.odom = dict(self.odom, valid=False)
            return
        self.updated["odom"] = time.monotonic()
        self.odom = dict(valid=True, pos_enu=pos, vel_enu=vel, quat_wxyz=quat)

    def fix(self, msg):
        if msg.status.status < 0 or not all(map(math.isfinite, (msg.latitude, msg.longitude, msg.altitude))):
            self.gps = dict(self.gps, valid=False)
            return
        self.updated["gps"] = time.monotonic()
        self.gps = dict(valid=True, lat_deg=msg.latitude, lon_deg=msg.longitude, alt_amsl_m=msg.altitude)

    def charge(self, msg):
        valid = 0 <= msg.percentage <= 1
        self.updated["battery"] = time.monotonic()
        self.battery = dict(valid=valid, percentage=msg.percentage * 100 if valid else 0)

    def snapshot(self):
        if self.vehicle is None:
            return None
        received, vehicle = self.vehicle
        now = time.monotonic()
        fresh = now - received <= 1.5

        def sensor(name, data):
            valid = (vehicle["connected"] and fresh and data["valid"]
                     and now - self.updated.get(name, -math.inf) <= 1.5)
            return dict(data, valid=valid)

        return dict(type="state", ts_mono_ms=int(received * 1000), ros_state_fresh=fresh,
                    px4_connected=vehicle["connected"], vehicle_state=vehicle,
                    odom=sensor("odom", self.odom), gps=sensor("gps", self.gps),
                    battery=sensor("battery", self.battery))


def valid_velocity(frame):
    return (frame.get("frame_id") in ("base_link", "odom")
            and all(type(frame.get(k)) in (float, int) and abs(frame[k]) < 1000
                    for k in ("vx", "vy", "vz", "yaw_rate")))


class BridgeServer:
    def __init__(self, path, snapshot, command, velocity):
        self.path = os.fspath(path)
        self.snapshot = snapshot
        self.command = command
        self.velocity = velocity
        self.client = None

    async def __aenter__(self):
        # 全程持锁，第二个 Bridge 不会用探测连接挤掉正在工作的 Agent。
        self.lock = open(self.path + ".lock", "a")
        listener = socket.socket(socket.AF_UNIX)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.path.lexists(self.path):
                old = os.lstat(self.path)
                if not stat.S_ISSOCK(old.st_mode):
                    raise FileExistsError(self.path)
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.setblocking(False)
                    try:
                        probe.connect(self.path)
                    except ConnectionRefusedError:
                        if not os.path.samestat(old, os.lstat(self.path)):
                            raise FileExistsError(self.path)
                        os.unlink(self.path)
                    else:
                        raise FileExistsError(self.path)
            # 直接绑定，避免 asyncio 按路径启动时自动删除已有 socket。
            listener.bind(self.path)
            self.bound = os.lstat(self.path)
            os.chmod(self.path, 0o600)
            listener.setblocking(False)
            self.server = await asyncio.start_unix_server(self._accept, sock=listener)
        except BaseException:
            listener.close()
            self.lock.close()
            raise
        return self

    async def __aexit__(self, *exc):
        try:
            self.server.close()
            if self.client:
                self.client.cancel()
                await asyncio.gather(self.client, return_exceptions=True)
            await self.server.wait_closed()
            if os.path.lexists(self.path) and os.path.samestat(self.bound, os.lstat(self.path)):
                os.unlink(self.path)
        finally:
            self.lock.close()

    async def _send(self, writer, frame):
        async with self._write_lock:
            writer.write((json.dumps(frame, allow_nan=False) + "\n").encode())
            await writer.drain()

    async def _stop_abandoned(self, entering):
        frame = self.snapshot()
        v = frame["vehicle_state"] if frame else {}
        mode = v.get("flight_mode", "").upper().split(".")[-1]
        if (not (entering or v.get("offboard") or mode == "OFFBOARD")
                or mode in ("MANUAL", "ALTCTL", "POSCTL", "STABILIZED", "ACRO", "RATTITUDE", "LAND", "RETURN_TO_LAUNCH")
                or v.get("flight_phase") == "landing" or (v.get("failsafe_known") and v.get("failsafe"))):
            return
        try:
            self.velocity(dict(type="cmd_vel", frame_id="base_link", vx=0, vy=0, vz=0, yaw_rate=0))
        except Exception:
            logging.exception("断连归零失败")
        try:
            ok, message = await asyncio.wait_for(self.command("offboard_stop", {}), 9)
            if not ok:
                logging.error("断连退出 Offboard 被拒绝 %s", message)
        except Exception:
            logging.exception("断连退出 Offboard 失败")

    async def _push(self, writer):
        while True:
            frame = self.snapshot()
            if frame:
                await self._send(writer, frame)
            await asyncio.sleep(0.05)

    async def _reply(self, writer, key, action, params):
        try:
            # 驱动的起飞/降落最长等待 8 秒，避免未就绪的 ROS 服务无限积累。
            ok, message = await asyncio.wait_for(self.command(action, params), 9.0)
        except Exception:
            # 服务异常不能冒充飞控明确拒执，让调用方按未知结果超时处理。
            logging.exception("ROS 服务未返回有效回执 %s", action)
            return
        await self._send(writer, dict(type="cmd_ack", req_id=key, accepted=ok, message=message))

    async def _accept(self, reader, writer):
        if self.client:
            self.client.cancel()
        self.client = asyncio.current_task()
        self._write_lock = asyncio.Lock()
        jobs = set()
        entering = False

        def finished(job):
            jobs.discard(job)
            if not job.cancelled() and job.exception():
                logging.error("UDS 写入失败 %s", job.exception())
                writer.close()

        def start(coro):
            job = asyncio.create_task(coro)
            jobs.add(job)
            job.add_done_callback(finished)

        start(self._push(writer))
        try:
            while self.client is asyncio.current_task():
                raw = await reader.readline()
                if not raw:
                    break
                try:
                    frame = json.loads(raw)
                except (ValueError, RecursionError):
                    logging.warning("忽略非法 UDS JSON")
                    continue
                if not isinstance(frame, dict):
                    continue
                if frame.get("type") == "cmd_vel" and valid_velocity(frame):
                    self.velocity(frame)
                elif frame.get("type") == "cmd":
                    key, action, params = frame.get("req_id"), frame.get("action"), frame.get("params")
                    if not isinstance(key, str) or not key or not isinstance(params, dict):
                        continue
                    height = params.get("altitude_m")
                    valid = (type(height) in (int, float) and 0.5 <= height <= 20)
                    if action not in ACTIONS or (action == "takeoff" and not valid):
                        await self._send(writer, dict(type="cmd_ack", req_id=key, accepted=False, message="invalid command"))
                    else:
                        if action in ("offboard_start", "offboard_stop", "hold", "land"):
                            entering = action == "offboard_start"
                        start(self._reply(writer, key, action, params))
        except (ConnectionError, ValueError) as exc:
            logging.warning("UDS 连接结束 %s", exc)
        finally:
            owner = self.client is asyncio.current_task()
            if owner:
                self.client = None
            writer.close()
            for job in jobs:
                job.cancel()
            if owner:
                await self._stop_abandoned(entering)
            await asyncio.gather(*jobs, return_exceptions=True)
