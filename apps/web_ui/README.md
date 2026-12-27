# SwarmOS 态势工作台

首次在仓库根目录执行 `npm --prefix apps/web_ui install`。在两个终端从仓库根目录分别启动：

```sh
conda run -n swarmos python apps/web_ui/run_sim_backend.py
cd apps/web_ui && npm run dev
```

打开 http://127.0.0.1:5173 。默认连接本机 8765 的示例 Ground 和两台仿真机。两个终端分别按 Ctrl+C 退出。点击顶栏连接状态可更换地址和 Token，凭据明文保存在当前浏览器 localStorage，示例凭据只用于本机。

按 1 选仿真巡检，勾选设备，按预检提示人工确认服务，复检通过后启动。Shift 点击地图上的无人机可加减编队。2 打开包库，3 打开日志，F 定位，空格切换专注，⌘K / Ctrl+K 打开命令面板。标绘双击或 Enter 完成，Esc 退出。只有声明空间输入的包才提交对应的 LOCAL_ENU 标绘。

默认使用离线网格。需要天地图时，在本目录的 .env.local 设置 `VITE_TIANDITU_TOKEN` 并重启 Vite。该值会进入浏览器。没有任务地理原点时，地图以 src/map/scene.ts 的 DEFAULT_ORIGIN 作为显示参考，不能据此判断真实地理位置。
