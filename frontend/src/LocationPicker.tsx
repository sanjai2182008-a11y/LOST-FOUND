import { FormEvent, useEffect, useState } from 'react'
import { MapContainer, Marker, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { LocateFixed, LoaderCircle, MapPin, Search } from 'lucide-react'
import { request } from './api'
import { locationErrorMessage, requestDeviceLocation, selectedLocation } from './geolocation.mjs'

export type SelectedLocation = { latitude: number; longitude: number }
type SearchResult = SelectedLocation & { display_name: string }
type Props = {
  value: string
  point: SelectedLocation | null
  onSelect: (point: SelectedLocation, description: string) => void
}

const fallback: [number, number] = [20.5937, 78.9629]
const pin = L.divIcon({ className: 'locato-pin-wrap', html: '<span class="locato-pin locato-pin-selected"></span>', iconSize: [26, 34], iconAnchor: [13, 32] })

function CenterMap({ point }: { point: SelectedLocation | null }) {
  const map = useMap()
  useEffect(() => {
    if (point) map.setView([point.latitude, point.longitude], Math.max(map.getZoom(), 15))
  }, [map, point?.latitude, point?.longitude])
  return null
}

function ClickToSelect({ onSelect }: { onSelect: (point: SelectedLocation) => void }) {
  useMapEvents({ click: (event) => onSelect({ latitude: event.latlng.lat, longitude: event.latlng.lng }) })
  return null
}

export default function LocationPicker({ value, point, onSelect }: Props) {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SearchResult[]>([])
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  async function search(event: FormEvent) {
    event.preventDefault()
    if (query.trim().length < 3) { setMessage('Enter at least three characters to search.'); return }
    setBusy(true); setMessage(''); setResults([])
    try {
      const result = await request<{ results: SearchResult[] }>(`/geocode?q=${encodeURIComponent(query.trim())}`)
      setResults(result.results)
      if (!result.results.length) setMessage('No places found. Try a nearby landmark or select a point on the map.')
    } catch (error) { setMessage(error instanceof Error ? error.message : 'Location search is unavailable.') }
    finally { setBusy(false) }
  }

  function locate() {
    setMessage('')
    requestDeviceLocation().then(selected => onSelect(selected, value.trim() || 'Selected device location'))
      .catch(error => setMessage(locationErrorMessage(error)))
  }

  function choose(result: SearchResult) {
    onSelect(selectedLocation(result.latitude, result.longitude), result.display_name)
    setResults([]); setQuery(''); setMessage('')
  }

  function choosePoint(selected: SelectedLocation) {
    onSelect(selectedLocation(selected.latitude, selected.longitude), value.trim() || 'Selected map location')
    setMessage('Map point selected. Add a nearby landmark in the location field for a readable description.')
  }

  const center: [number, number] = point ? [point.latitude, point.longitude] : fallback
  return <section className="location-picker" aria-label="Choose item location">
    <div className="location-tools">
      <form className="location-search" onSubmit={search}>
        <label htmlFor="location-search-input">Search address or landmark</label>
        <div className="location-search-row"><input id="location-search-input" value={query} onChange={event => setQuery(event.target.value)} placeholder="e.g. North Library" /><button className="btn btn-secondary btn-small" disabled={busy}>{busy ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />} Search</button></div>
      </form>
      <button type="button" className="btn btn-secondary btn-small gps-button" onClick={locate}><LocateFixed size={14} /> Use my location</button>
    </div>
    {results.length > 0 && <div className="location-results" role="listbox" aria-label="Place search results">{results.map((result, index) => <button key={`${result.latitude}:${result.longitude}:${index}`} type="button" role="option" onClick={() => choose(result)}><MapPin size={14} /><span>{result.display_name}</span></button>)}</div>}
    <div className="location-map-frame"><MapContainer center={center} zoom={point ? 15 : 5} scrollWheelZoom className="location-picker-map"><TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://tile.openstreetmap.org/{z}/{x}/{y}.png" maxZoom={19} /><CenterMap point={point} /><ClickToSelect onSelect={choosePoint} />{point && <Marker position={[point.latitude, point.longitude]} icon={pin} />}</MapContainer><span className="map-hint">Tap or click the map to place a pin</span></div>
    <p className="location-note">{message || (point ? `Location selected · ${point.latitude.toFixed(4)}, ${point.longitude.toFixed(4)} (kept private)` : 'Choose a place, use GPS, or select a point. Location permission is only requested when you press the button.')}</p>
  </section>
}
