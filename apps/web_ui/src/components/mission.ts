import type { Catalog, Start, Geo } from '../api/client'
import type { MapDraft } from '../map/types'
import { enuToLla } from '../utils/geo'

export const patrolId = 'pkg.patrol.dual_area'
export function rectangle(width = 24, height = 12): MapDraft {
  return {
    type: 'polygon',
    points: [
      [-1, -1],
      [1, -1],
      [1, 1],
      [-1, 1],
    ].map(([x, y]) => ({ x: (x * width) / 2, y: (y * height) / 2, z: 0 })),
  }
}
export function startBody(
  pkg: Pick<Catalog, 'package_id' | 'version'>,
  participants: string[],
  params: Record<string, unknown> = {},
  draft?: MapDraft,
  origin?: Geo,
): Start {
  const type = draft?.type ?? 'none'
  const points = draft?.points ?? []
  const spatial: Start['inputs']['spatial'] = origin
    ? {
        type,
        frame: 'WGS84' as const,
        points: points.map((point) => {
          const [lat_deg, lon_deg] = enuToLla(
            { lat: origin.lat_deg, lon: origin.lon_deg, alt_amsl: origin.alt_amsl_m ?? 0 },
            point,
          )
          return { lat_deg, lon_deg }
        }),
      }
    : { type, frame: 'LOCAL_ENU' as const, points: points.map((p) => ({ x_e_m: p.x, y_n_m: p.y })) }
  return {
    package_id: pkg.package_id,
    version: pkg.version,
    participants,
    inputs: { spatial, params },
    ...(origin && { enu_origin: origin }),
  }
}
