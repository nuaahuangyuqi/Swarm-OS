#!/usr/bin/env bash
# 先 source 对应 ROS 和已构建的工作区。参数为 UDS 路径、驱动 YAML 绝对路径。
set -eu
socket=${1:?请指定 UDS 路径}
config=${2:?请指定驱动配置绝对路径}
cd "$(dirname "$0")/../.."
case "${ROS_VERSION:-}" in
  1) roslaunch drone_bringup drone_px4.launch config:="$config" & ;;
  2) ros2 launch drone_bringup drone_px4.launch.py config:="$config" & ;;
  *) echo "请先加载 ROS 1 或 ROS 2 环境" >&2; exit 1 ;;
esac
driver=$!
python3 -m "ros_drivers.bridges.ros${ROS_VERSION}_bridge" "$socket" &
bridge=$!
cleanup() {
  kill -TERM "$bridge" "$driver" 2>/dev/null || true
  wait
}
trap cleanup EXIT
wait -n
