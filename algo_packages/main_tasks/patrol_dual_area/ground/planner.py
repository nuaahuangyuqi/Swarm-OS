"""平面米制坐标下的双机巡检规划，输入点按多边形边界顺序排列。"""
import math


def clip(points, boundary, left):
    """按东西方向中线裁剪，在跨界边上插入交点。"""
    region = []
    x0, y0 = points[-1]
    for x, y in points:
        if min(x0, x) < boundary < max(x0, x):
            region.append((boundary, y0 + (y - y0) * (boundary - x0) / (x - x0)))
        if (left and x <= boundary) or (not left and x >= boundary):
            region.append((x, y))
        x0, y0 = x, y
    return region


def sweep(region, spacing):
    low = min(y for x, y in region)
    high = max(y for x, y in region)
    # 10 Hz 仿真下每条航线至少两个步进，不能超出端侧 180 秒等待窗口。
    if high <= low or (high - low) / spacing > 800:
        raise ValueError("分区高度无效或航线过密")
    lanes = math.ceil((high - low) / spacing)
    path = []
    for i in range(lanes):
        y = low + (i + 0.5) * (high - low) / lanes
        xs = []
        # 半开区间防止扫描线穿过顶点时重复计数。
        for (x0, y0), (x1, y1) in zip(region, region[1:] + region[:1]):
            if min(y0, y1) <= y < max(y0, y1):
                xs.append(x0 + (x1 - x0) * (y - y0) / (y1 - y0))
        if len(xs) != 2:
            raise ValueError("分区扫描线必须只有一个连续区间")
        west, east = sorted(xs)
        if west == east:
            raise ValueError("航线宽度为零")
        # 两机不共用中线上的转弯点，窄分区按比例缩小内缩量。
        margin = min(0.5, (east - west) / 4)
        ends = (west + margin, east - margin)
        path.extend((x, y) for x in (ends[::-1] if i % 2 else ends))
    return path


def plan(points, spacing):
    if type(spacing) not in (int, float) or not math.isfinite(spacing) or spacing <= 0:
        raise ValueError("航线间距必须为有限正数")
    # 鞋带公式的有向面积可同时识别共线和零面积输入。
    area2 = sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(points, points[1:] + points[:1]))
    if not area2:
        raise ValueError("巡检区域面积为零")
    xs = [x for x, y in points]
    boundary = (min(xs) + max(xs)) / 2
    regions = [clip(points, boundary, left) for left in (True, False)]
    return [(region, sweep(region, spacing)) for region in regions]


def overlays(agent, region, path, frame, convert):
    return [dict(overlay_id=f"{agent}-{shape}", source=agent, label=f"{agent} {label}",
                 frame=frame, geometry_type=shape, points=[convert(x, y) for x, y in points])
            for shape, label, points in (("polygon", "分区", region), ("polyline", "航线", path))]


def summarize(agents, reports):
    succeeded = sum(reports.get(agent, {}).get("success") is True for agent in agents)
    detections = sum(reports.get(agent, {}).get("detection_count", 0) for agent in agents)
    return succeeded == len(agents), dict(total_agents=len(agents), succeeded_agents=succeeded,
                                          detection_count=detections)
