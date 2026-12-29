import {mapColors} from './scene';
export const DRONE_HEADING_MARKER_PX = 24;

const markers = new Map<string, HTMLCanvasElement>();

export function droneHeadingMarker(online: boolean, selected: boolean, theme: keyof typeof mapColors = 'dark'): HTMLCanvasElement {
  const colors = mapColors[theme];
  const color = selected ? colors.accent : online ? colors.cyan : colors.coordinate;
  const cached = markers.get(color);
  if (cached) return cached;

  const marker = document.createElement('canvas');
  marker.width = marker.height = DRONE_HEADING_MARKER_PX * 3;
  const ctx = marker.getContext('2d')!;
  ctx.scale(3, 3);
  // 图形尖端朝上，两个二维引擎各自将 ENU 偏航换成屏幕旋转角。
  ctx.beginPath();
  ctx.moveTo(12, 2);
  ctx.lineTo(22, 20);
  ctx.lineTo(12, 16);
  ctx.lineTo(2, 20);
  ctx.closePath();
  ctx.strokeStyle = colors.plate;
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.fillStyle = color;
  ctx.fill();
  ctx.stroke();
  markers.set(color, marker);
  return marker;
}
