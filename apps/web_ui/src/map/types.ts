export type PointENU = { x: number; y: number; z: number; yaw?: number }
export type MapOrigin = { lon: number; lat: number; alt_amsl: number }
export type Geometry = 'point' | 'polyline' | 'polygon'
export type MapDraft = { type: Geometry; points: PointENU[] }
export type MapOverlayItem = MapDraft & { key: string; label: string; color: string }
export type MapDrone = { sessionId: string; sampleSeq: number; drone_id: string; pose: PointENU; status: string; label: string }
export type MapLink = { from: PointENU; to: PointENU }
export type EntityKind = 'drone' | 'none'
export type EntitySelection = { kind: EntityKind; id: string | null }
export type MapSceneSnapshot = {
  origin: MapOrigin
  drones: MapDrone[]
  overlays: MapOverlayItem[]
  links: MapLink[]
  tracks: Record<string, PointENU[]>
  theme: 'light' | 'dark'
  selection: EntitySelection
  followDroneId: string | null
  tool: 'select' | Geometry
  draft: PointENU[]
}
export type ViewMode = '3d' | '2d'
export type Basemap = 'tianditu-img' | 'tianditu-vec' | 'dark-grid'
export type CursorInfo = { lon?: number; lat?: number; enu: PointENU; alt?: number }
export type CameraInfo = {
  height: number
  headingDeg: number
  pitchDeg: number
  scaleLabel: string
  scalePx: number
  fps?: number
}
export interface MapEngineCallbacks {
  onFailure?(error: unknown): void
  onCursorMove(info: CursorInfo): void
  onCameraChange(info: CameraInfo): void
  onSelectEntity(kind: EntityKind, id: string | null, shift?: boolean): void
  onMapClick(point: PointENU): void
  onMapDblClick(): void
  onContextMenu(point: PointENU, screenX: number, screenY: number, id?: string | null): void
}
export interface IMapEngine {
  readonly id: string
  readonly label: string
  mount(host: HTMLElement, callbacks: MapEngineCallbacks): void
  unmount(): void
  render(scene: MapSceneSnapshot): void
  setViewMode(mode: ViewMode): void
  setBasemap(preset: Basemap): void
  setGridVisible(visible: boolean): void
  zoomIn(): void
  zoomOut(): void
  fitScene(points?: PointENU[]): void
  flyTo(point: PointENU): void
  resize(): void
  resetView(): void
  northUp(): void
}
