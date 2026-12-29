export function agentYaml(
  id: string,
  device: string,
  deviceType: string,
  source: string,
  adapter: string,
  url: string,
  token: string,
  ros = 'noetic',
) {
  const fields = {
    agent_id: id,
    device_id: device,
    device_type: deviceType,
    source_type: source,
    adapter_type: adapter,
    device_token: token || '<请在机载机填写已登记凭据>',
    ground_url: url,
    packages_dir: './algo_packages',
    builtin_primitives_dir: './algo_packages/builtin_primitives',
    default_active_primitives: {},
    ...(adapter === 'px4_bridge' && {
      local_frame_offset: { dx_m: 0, dy_m: 0, dz_m: 0, dyaw_rad: 0 },
      adapter_config: {
        ros_distro: ros,
        bridge_socket: '/run/swarm/px4_bridge_' + device + '.sock',
        state_timeout_ms: 1500,
        cmd_timeout_s: 5,
        max_speed_mps: 1,
        max_vertical_speed_mps: 1,
        max_yaw_rate_radps: 0.8,
        takeoff_alt_range_m: [0.5, 10],
        stable_airborne_s: 0.5,
        stable_max_vz_mps: 0.35,
      },
    }),
  }
  return Object.entries(fields)
    .map(([k, v]) => k + ': ' + JSON.stringify(v))
    .join('\n')
}
