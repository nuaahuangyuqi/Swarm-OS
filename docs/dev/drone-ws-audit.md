# Batch 10 · drone_ws 接口与补丁核验

基线为平台 `bfc0d7485481e48d6ce65a8618bcd8f946bd466c` 加本批未提交改动。核验对象为 [the-ninth-moon/drone_ws](https://github.com/the-ninth-moon/drone_ws) 的两个带注释标签，已核对解引用后的提交和检出 HEAD。

| 目录 | 标签及提交 | 导入与逐文件比较 |
|---|---|---|
| `ros_drivers/ros1_drone_ws/` | [v2.1-ros1](https://github.com/the-ninth-moon/drone_ws/commit/4e1b221de8ebc1d0ee2c62f2b30ac886ed5a9248) · `4e1b221de8ebc1d0ee2c62f2b30ac886ed5a9248` | 24 个文件，改动 node.py、offboard_stream.py |
| `ros_drivers/ros2_drone_ws/` | [v2.1-ros2](https://github.com/the-ninth-moon/drone_ws/commit/85ff4008eed9aacaf8cfef4871f556b5f2ea3588) · `85ff4008eed9aacaf8cfef4871f556b5f2ea3588` | 25 个文件，改动 node.py |

两份均以 `git archive HEAD src` 提取完整 `drone_bringup`、`drone_interfaces`、`drone_px4_node`，无嵌套 Git、管理台、外部 UDP 客户端、drone_server 或 sim_uav。上游两个提交均无单独 LICENSE/COPYRIGHT 文件，六个 package.xml 的 MIT 声明和源码注释原样保留。驱动使用的 PX4 MAVLink 连接与上层地面站 UDP 协议分离。

## 两套驱动公开接口

依据各自 `src/drone_interfaces/{msg/VehicleState.msg,srv/Takeoff.srv}`、`src/drone_px4_node/drone_px4_node/node.py` 的注册、发布与回调，以及 ROS 2 同目录 `vision_bridge.py`。下表列出驱动实际读写的字段。ROS 2 的消息、服务类型分别对应同名包的 msg、srv 子模块。

| 话题及方向（相对驱动） | 类型 | 字段、单位与桥接 |
|---|---|---|
| 发布 `/drone/state` | drone_interfaces/VehicleState | bool 型 connected、armed、in_air、landed、offboard、failsafe、failsafe_known、armable、health_known、local_position_ok、global_position_ok、home_position_ok。string 型 flight_mode、status、flight_phase。float32 型 relative_altitude_m。无 Header，桥在收到时以本机单调时钟记时 |
| 发布 `/drone/telemetry/odometry` | nav_msgs/Odometry | header.stamp（ROS 时间）、header.frame_id="odom"、child_frame_id="base_link"。pose.pose.position.{x,y,z} 为 ENU 米，twist.twist.linear.{x,y,z} 为 ENU m/s，pose.pose.orientation.{w,x,y,z} 为四元数，分量均为 float64 |
| 发布 `/drone/telemetry/gps/fix` | sensor_msgs/NavSatFix | header.stamp、frame_id="gps"，latitude、longitude、altitude 为 float64 度、度、米，来自 MAVSDK absolute_altitude_m。status.status 为 int8，负值无定位，status.service 为 uint16 GPS 标志 |
| 发布 `/drone/telemetry/battery` | sensor_msgs/BatteryState | header.stamp，voltage、current、percentage 为 float32。驱动将 remaining_percent 除以 100，桥将有效的 0–1 比例转成 0–100，非法值标无效。实际电池读数待联调 |
| 发布 `/drone/telemetry/imu` | sensor_msgs/Imu | header.stamp、frame_id="base_link"，linear_acceleration、angular_velocity 的 x/y/z 和 orientation 的 w/x/y/z 为 float64，FLU。本批不转发 |
| 订阅 `/drone/cmd_vel` | geometry_msgs/TwistStamped | header.stamp、header.frame_id 为 ROS 时间和 string，twist.linear.{x,y,z} 为 float64 m/s，twist.angular.z 为 float64 rad/s。base_link 表示 BODY_FLU，odom 表示局部 ENU。实际话题没有 control 路径段 |
| ROS 2 可选发布 `/drone/telemetry/vision` | nav_msgs/Odometry | 默认调试话题，header.stamp、odom、base_link，pose.pose.position.{x,y,z} 和 orientation.{x,y,z,w} 为 float64。视觉功能默认关闭，本批不转发 |

| 服务 | 类型 | 请求与响应 |
|---|---|---|
| `/drone/control/arm` | std_srvs/SetBool | bool data，true 解锁、false 上锁。返回 bool success、string message |
| `/drone/control/takeoff` | drone_interfaces/Takeoff | float32 altitude_m，返回 bool accepted、string message。适配器将 alt_rel_m 转为 altitude_m |
| `/drone/control/land` | std_srvs/Trigger | 空请求，返回 bool success、string message |
| `/drone/control/hold` | std_srvs/Trigger | 本批新增，两端均为空请求，返回 bool success、string message |
| `/drone/control/offboard` | std_srvs/SetBool | bool data，true 启动、false 停止。返回 bool success、string message |
| `/drone/control/reboot` | std_srvs/Trigger | 空请求，返回 bool success、string message，未开放给 UDS |
| ROS 2 可选 `/drone/control/vision_reset` | std_srvs/Trigger | 空请求，返回 bool success、string message，空中拒绝重对齐，未开放给 UDS |

## 安全补丁与差异

- ROS 1 的 node.py 第 75、231 行和 ROS 2 的第 102、326 行分别注册并实现 HOLD。`_hold` 先清 CommandStore，再向 MAVSDK 循环提交 `_hold_async`。断连拒绝，连接时仅对活跃流执行 stop，随后调用原生 action.hold，即使未进入 Offboard 也会调用。沿用上游的 stop 异常日志与服务回执机制。服务受理不能证明已悬停，仍须检查飞控遥测。
- ROS 1 新增 OffboardStream.active 只读属性，armed=false 时锁外异步停流。断连清空 flight_phase，发布时再次检查连接。ROS 2 已有 `_release_offboard_after_landing`、断连清空和发布保护，未重复修改。
- 两版状态定时器均为 20 Hz。ROS 1 普通遥测为 10 Hz，ROS 2 为 20 Hz。公共桥每 50 ms 推送最新快照，重复推送不更新源时间。推送频率不代表新样本频率。
- ROS 1 沿用 is_armable 和 position.relative_altitude_m。ROS 2 已支持 arm_require_global_position 及本地 NED 高度兜底，并附带可选 VIO。未放宽 ROS 1 的解锁条件。
- 两版 failsafe_known=false，无独立遥控器接管信号。SDK 健康未知字段为 null，rc_override 的布尔占位不能证明无人接管。T31 再做完整新鲜度事件、位姿旋转和健康映射，T32 再做 Offboard 进入与保护。本批不自动启动 Offboard，非零场地平移或偏航时不提供未经变换的场地位姿，非零偏航时拒绝 ENU 速度。当前骨架不能据此放行真机。

## 进程与验证

在各自 Linux ROS 环境分别构建对应工作区，加载 ROS 与工作区环境。启动模板只用于已配置的 ROS 侧，要求 Bash 4.3+、已安装匹配的 MAVSDK 和 ROS 包、与 Agent 同用户且私有可写的套接字目录。以下从仓库根目录执行，选择匹配当前 ROS_VERSION 的 SITL 配置，使用与 Agent 私有配置相同的桥接路径。

```bash
bash ros_drivers/bridges/start.sh /run/swarm/px4_bridge_dev-px4-01.sock \
  "$PWD/ros_drivers/ros${ROS_VERSION}_drone_ws/src/drone_bringup/config/sitl.yaml"
```

Agent 在独立 swarmos 环境读取 `configs/agent_px4.example.yaml` 派生的私有配置，SITL 设 source_type=sim。Agent 不负责启动 ROS。套接字权限 0600，后连接替换旧客户端，旧任务仅能写旧连接。断开清理在途请求，不重发历史动作。已交付到 ROS 的服务不能靠断开 UDS 撤销，未获回执时需先核对实际状态。

macOS 验证入口为 `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_px4_bridge.py`。8 例覆盖真实 UDS、单客户端替换、并发乱序、超时、断连、0.5/1/2 s 退避、新会话、ROS 接口桩和两个实际节点的回调。节点测试替代了 ROS、MAVSDK 和跨线程提交。已核对源码差异并检查 Python 和脚本语法。本机无 roscore、ros2，未验证 catkin/colcon 构建、服务发现、真实线程调度、SITL 或实飞。
