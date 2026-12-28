# T01 地空契约样例

每个 JSON 是一条完整的 /ws/control 信封。按同名前缀配对 `*.request.json` 与 `*.response.json`，带 `.bad.` 的是独立反例。各组独立建立前置状态，不按文件顺序回放。凭据、摘要、ID 和时间均为示例值。启动样例假设已预部署匹配的巡检包且感知服务就绪，激活与控制样例假设当前授权版本为 2。

| 文件前缀 | legacy 当前行为 | target 目标契约 |
| --- | --- | --- |
| `ground.hello` | 文件按任务单命名，实际请求为 `agent.hello`，响应为 `ground.hello_ack`。必须传 `last_ground_boot_id`，首次连接传 null。错误令牌直接关闭连接（1008），无坏例响应文件。 | 省略 `last_ground_boot_id` 等价于 null。新增 `device_type`，默认 uav。鉴权失败先回 `accepted=false` 和 `AUTH_FAILED`，再关闭。 |
| `run.start` | 随机 Run ID，分布式 peers 包含本机。READY 返回授权版本。 | Run ID 带日期、时间及随机后缀。peers 排除本机，participants 包含全部参与设备。capabilities 和 device_profiles 按设备提供快照。端侧进程初始化完成时返回 READY 和实例状态 STARTING。两版坏例均为主任务错误地关闭授权，拒绝码 1001。 |
| `run.activate` | 本机激活后即可执行运动请求，见两机基线。 | 保留请求和 ACTIVATED 回执格式。过期版本仍拒绝并返回 6005。全队放行时序由 T06 验证，单机回执不能证明屏障已满足。 |
| `control.discrete` | params 必填。坏例传数组，载荷校验异常可中断控制链路，无正常 control.ack，故无坏例响应文件。 | params 缺省为 {}。坏例保留有效信封和 cmd_id，单条回 control.ack，状态 REJECTED、错误码 1001（INVALID_SCHEMA），连接和心跳继续。 |

依据 [M0 §1、§5](https://app.notion.com/p/444f008194df818a8d22c67708dc2c63) 和 [M4 附录 A.1–A.3](https://app.notion.com/p/444f008194df811ba682cb7b898b8e0f)。面向旧端须直接省略新增键 device_type、participants、capabilities、device_profiles，传 null 仍会触发严格校验。旧端要求的 last_ground_boot_id 和 params 仍需显式发送。
