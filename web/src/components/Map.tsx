import { MapContainer, Marker, Polyline, Popup, TileLayer, useMap } from 'react-leaflet'
import { divIcon, latLngBounds } from 'leaflet'
import { useEffect, useMemo } from 'react'
import type { DayPlan } from '../types'
import 'leaflet/dist/leaflet.css'

/**
 * The day's sights, on the map, in the order they are visited.
 *
 * These are real coordinates from the Wikivoyage listings — the same ones `tools/geo.py`
 * clustered the day around. So the map is not decoration: it is the evidence that the day
 * holds together geographically, and a day that looks scattered here *is* scattered.
 *
 * Listings without coordinates (about half the corpus) are simply absent. Dropping a pin on
 * a guessed location would be inventing data, which is the one thing this project does not do.
 */
export function DayMap({ day }: { day: DayPlan }) {
  const stops = useMemo(
    () =>
      day.blocks
        .map((b, i) => ({ ...b.finding, order: i + 1 }))
        .filter((f) => f.lat !== null && f.lon !== null),
    [day],
  )

  if (stops.length === 0) return null

  const points = stops.map((s) => [s.lat as number, s.lon as number] as [number, number])

  return (
    <div className="map">
      <MapContainer
        center={points[0]}
        zoom={12}
        scrollWheelZoom={false}
        style={{ height: '100%', width: '100%' }}
      >
        <TileLayer
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        />
        {points.length > 1 && (
          <Polyline positions={points} pathOptions={{ color: '#c2410c', weight: 2, dashArray: '5 6' }} />
        )}
        {stops.map((s) => (
          <Marker
            key={s.name}
            position={[s.lat as number, s.lon as number]}
            icon={divIcon({
              className: 'pin',
              html: `<span>${s.order}</span>`,
              iconSize: [26, 26],
              iconAnchor: [13, 13],
            })}
          >
            <Popup>
              <strong>{s.name}</strong>
              <br />
              <a href={s.source} target="_blank" rel="noreferrer">
                Wikivoyage
              </a>
            </Popup>
          </Marker>
        ))}
        <FitTo points={points} />
      </MapContainer>
    </div>
  )
}

/** Frame every stop, so a day is never half off-screen. */
function FitTo({ points }: { points: [number, number][] }) {
  const map = useMap()
  useEffect(() => {
    if (points.length === 1) map.setView(points[0], 13)
    else map.fitBounds(latLngBounds(points), { padding: [34, 34], maxZoom: 14 })
  }, [map, points])
  return null
}
