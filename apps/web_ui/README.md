# 本地集群联调台

在仓库根目录执行 `conda run -n swarmos python apps/web_ui/run_demo.py`。
打开 http://127.0.0.1:5173 ，默认连接示例 Ground。若终端缓冲输出，可给 conda run 加 --no-capture-output。
仅托管网页可执行 `conda run -n swarmos python -m http.server 5173 --bind 127.0.0.1 --directory apps/web_ui`。
单独使用时请确保 Ground 允许该 Origin，使用实际的操作员 Token。示例凭据仅用于本机仿真。
勾选设备并预检。若提示 3002，逐条确认后重新预检。TASK 急停需当前授权，DETACHED 禁止恢复。
用完按 Ctrl+C 停止服务。网页不存储凭据，不使用构建工具，不修改配置。
确认目录内没有要保留的文件后，从仓库根目录执行 `rm -rf apps/web_ui/*` 即可清空，也可删除整个目录。
