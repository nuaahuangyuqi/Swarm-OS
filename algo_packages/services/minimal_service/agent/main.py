from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        last_sample = None
        while not sdk.is_stopping:
            sample = await sdk.get_telemetry()
            if sample and sample.enu_pose and sample.updated_at_ms != last_sample:
                last_sample = sample.updated_at_ms
                # 用当前位置模拟一次检测，替换这里即可接入实际感知算法。
                pose = sample.enu_pose
                target = dict(label="demo", x_e_m=pose["x_e_m"], y_n_m=pose["y_n_m"])
                await sdk.capability.publish("vision.target_detect", dict(seq=sample.sample_seq, detections=[target]))
            await sdk.sleep(0.1)
