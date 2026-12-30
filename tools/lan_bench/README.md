### Ground 生成 IP SAN 自签证书

```sh
IP=192.168.1.10
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -keyout ground.key -out ground.crt \
  -subj "/CN=$IP" -addext "subjectAltName=IP:$IP"
scp ground.crt user@192.168.1.11:ground.crt
```

### Ground 启动（两机均在含 packages/ 和 tools/lan_bench/ 的目录执行）

```sh
# 将 devices.example.json 和 Agent 命令中的示例 token 换成同一个随机值
uv run --python 3.12 tools/lan_bench/ground_emitter.py --port 8765 \
  --devices tools/lan_bench/configs/devices.example.json --ssl-cert ground.crt --ssl-key ground.key \
  --cmd-hz 10 --stream-hz 20 --warmup 1 --duration 10 --trial-id lan01 --out-dir lan01
```

### Agent 启动（Ground 结束后按 Ctrl+C）

```sh
uv run --python 3.12 tools/lan_bench/agent_emitter.py --url wss://192.168.1.10:8765 \
  --agent agt-sim01 --token replace-with-a-random-token --ca-cert ~/ground.crt \
  --telemetry-hz 20 --margin-ms 2 --trial-id lan01 --out-dir lan01
```

### Ground 汇总对账

```sh
scp 'user@192.168.1.11:/path/to/project/lan01/agt-sim01.*' lan01/
uv run --python 3.12 tools/lan_bench/verify.py lan01
```
