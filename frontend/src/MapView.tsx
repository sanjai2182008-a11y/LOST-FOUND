import { FormEvent, useEffect, useMemo, useState } from 'react'
import { MapContainer, Marker, Popup, TileLayer, useMap, useMapEvents } from 'react-leaflet'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { ArrowRight, CalendarDays, Crosshair, LoaderCircle, MapPin, Search, Shield, SlidersHorizontal, X } from 'lucide-react'
import { Item, request, token } from './api'

type MapReport = Item & { map_latitude: number; map_longitude: number; location_available: boolean }
type NearbyResult = { item: Item; score: number; distance_km: number; explanation: string }
type MapViewProps = { items: Item[]; initialLostId?: number | null; onOpenReport: (item: Item) => void }
type Center = { latitude: number; longitude: number }

const fallback: [number, number] = [20.5937, 78.9629]
const markerFor = (kind: 'lost' | 'found') => L.divIcon({ className: 'locato-pin-wrap', html: `<span class="locato-pin locato-pin-${kind}"></span>`, iconSize: [26, 34], iconAnchor: [13, 32], popupAnchor: [0, -28] })
const icons = { lost: markerFor('lost'), found: markerFor('found') }
const dateLabel = (value: string) => new Date(value).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })

function CenterMap({ center }: { center: Center | null }) {
  const map = useMap()
  useEffect(() => { map.flyTo(center ? [center.latitude, center.longitude] : fallback, center ? 14 : 5, { duration: .6 }) }, [map, center?.latitude, center?.longitude])
  return null
}

function ResizeMap() {
  const map = useMap()
  useEffect(() => {
    const element = map.getContainer()
    const observer = new ResizeObserver(() => map.invalidateSize({ pan: false }))
    observer.observe(element)
    return () => observer.disconnect()
  }, [map])
  return null
}

function ViewportListener({ onMove }: { onMove: (bounds: { west: number; south: number; east: number; north: number }) => void }) {
  const map = useMapEvents({ moveend: () => { const bounds = map.getBounds(); onMove({ west: bounds.getWest(), south: bounds.getSouth(), east: bounds.getEast(), north: bounds.getNorth() }) } })
  return null
}

function PrivatePhoto({ src, alt, className = '' }: { src?: string; alt: string; className?: string }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    setUrl('')
    if (!src) return
    const controller = new AbortController()
    let objectUrl = ''
    fetch(`${import.meta.env.VITE_API_URL || ''}${src}`, { headers: token() ? { Authorization: `Bearer ${token()}` } : {}, signal: controller.signal })
      .then(response => response.ok ? response.blob() : Promise.reject(new Error('Image unavailable')))
      .then(blob => { objectUrl = URL.createObjectURL(blob); setUrl(objectUrl) }).catch(() => setUrl(''))
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl) }
  }, [src])
  return url ? <img className={className} src={url} alt={alt} /> : <div className={`${className} map-photo-placeholder`} aria-label="No photo available"><MapPin size={17} /></div>
}

export default function MapView({ items, initialLostId, onOpenReport }: MapViewProps) {
  const [reports, setReports] = useState<MapReport[]>([])
  const [kind, setKind] = useState<'all' | 'lost' | 'found'>('all')
  const [category, setCategory] = useState('')
  const [term, setTerm] = useState('')
  const [mapSearch, setMapSearch] = useState('')
  const [center, setCenter] = useState<Center | null>(null)
  const [bounds, setBounds] = useState<{ west: number; south: number; east: number; north: number } | null>(null)
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [lostId, setLostId] = useState(initialLostId ? String(initialLostId) : '')
  const [nearby, setNearby] = useState<NearbyResult[]>([])
  const [detail, setDetail] = useState<Item | null>(null)
  const [busy, setBusy] = useState(false)
  const [nearbyBusy, setNearbyBusy] = useState(false)
  const [error, setError] = useState('')

  const categories = useMemo(() => [...new Set(items.map(item => item.category).filter(Boolean))].sort(), [items])
  const eligibleLost = useMemo(() => items.filter(item => item.report_type === 'lost' && item.can_edit && item.location_available && item.status !== 'archived'), [items])

  useEffect(() => {
    if (!lostId && eligibleLost.length) setLostId(String(eligibleLost[0].id))
  }, [eligibleLost, lostId])

  useEffect(() => {
    if (initialLostId && eligibleLost.some(item => item.id === initialLostId)) setLostId(String(initialLostId))
  }, [eligibleLost, initialLostId])

  useEffect(() => {
    const selected = eligibleLost.find(item => String(item.id) === lostId)?.private_location
    if (selected?.latitude != null && selected.longitude != null) setCenter({ latitude: selected.latitude, longitude: selected.longitude })
  }, [eligibleLost, lostId])

  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams()
    if (kind !== 'all') params.set('report_type', kind)
    if (category) params.set('category', category)
    if (term.trim()) params.set('search', term.trim())
    if (dateFrom) params.set('date_from', dateFrom)
    if (dateTo) params.set('date_to', dateTo)
    if (bounds) Object.entries(bounds).forEach(([key, value]) => params.set(key, String(value)))
    setBusy(true); setError('')
    request<MapReport[]>(`/map/items?${params}`, { signal: controller.signal })
      .then(setReports).catch(caught => { if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : 'Map reports could not be loaded.') })
      .finally(() => { if (!controller.signal.aborted) setBusy(false) })
    return () => controller.abort()
  }, [kind, category, term, dateFrom, dateTo, bounds])

  useEffect(() => {
    if (!lostId) { setNearby([]); return }
    const controller = new AbortController()
    setNearbyBusy(true)
    request<{ items: NearbyResult[] }>(`/items/${lostId}/nearby`, { signal: controller.signal })
      .then(result => setNearby(result.items)).catch(caught => { if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : 'Nearby reports could not be loaded.') })
      .finally(() => { if (!controller.signal.aborted) setNearbyBusy(false) })
    return () => controller.abort()
  }, [lostId])

  async function searchPlace(event: FormEvent) {
    event.preventDefault()
    if (mapSearch.trim().length < 3) { setError('Enter at least three characters to search for a place.'); return }
    setError('')
    try {
      const result = await request<{ results: Center[] }>(`/geocode?q=${encodeURIComponent(mapSearch.trim())}`)
      if (!result.results.length) { setError('No location found. Try a nearby landmark.'); return }
      setCenter(result.results[0]); setBounds(null)
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Location search is unavailable.') }
  }

  async function openDetail(id: number) {
    try { setDetail(await request<Item>(`/items/${id}`)) }
    catch (caught) { setError(caught instanceof Error ? caught.message : 'The report could not be opened.') }
  }

  const point: [number, number] = center ? [center.latitude, center.longitude] : fallback
  return <>
    <div className="page-heading map-page-heading"><div><div className="eyebrow muted-eyebrow"><MapPin size={12} /> LOCATO DISCOVERY</div><h1>Map / Nearby Found Items</h1><p>Explore approximate report locations and find nearby items. Browsing never requests your device location.</p></div><div className="map-count"><span className="map-legend lost"><i />Lost</span><span className="map-legend found"><i />Found</span><span>{busy ? 'Updating…' : `${reports.length} mapped`}</span></div></div>
    {error && <div className="inline-alert map-error"><span>{error}</span><button onClick={() => setError('')} aria-label="Dismiss error"><X size={15} /></button></div>}
    <div className="map-workspace">
      <section className="panel map-canvas-panel" aria-label="Interactive lost and found map">
        <div className="map-toolbar">
          <label className="map-search-field"><Search size={15} /><input value={term} onChange={event => setTerm(event.target.value)} placeholder="Search item, category, colour or location" aria-label="Search reports on map" /></label>
          <form className="map-place-search" onSubmit={searchPlace}><MapPin size={15} /><input value={mapSearch} onChange={event => setMapSearch(event.target.value)} placeholder="Find address or landmark" aria-label="Find map address or landmark" /><button aria-label="Search place" disabled={busy}><Search size={14} /></button></form>
        </div>
        <div className="map-filter-row"><div className="map-type-filters" role="group" aria-label="Report type filter">{(['all', 'lost', 'found'] as const).map(value => <button key={value} className={kind === value ? 'selected' : ''} onClick={() => setKind(value)}>{value === 'all' ? 'All reports' : `${value[0].toUpperCase()}${value.slice(1)}`}</button>)}</div><label className="map-select-label"><SlidersHorizontal size={13} /><select aria-label="Filter by category" value={category} onChange={event => setCategory(event.target.value)}><option value="">All categories</option>{categories.map(value => <option key={value}>{value}</option>)}</select></label><label className="map-date-field"><CalendarDays size={13} /><input type="date" aria-label="Reports from date" value={dateFrom} onChange={event => setDateFrom(event.target.value)} /></label><label className="map-date-field"><span>to</span><input type="date" aria-label="Reports through date" value={dateTo} onChange={event => setDateTo(event.target.value)} /></label></div>
        <div className="locato-map-shell"><MapContainer center={point} zoom={center ? 13 : 5} className="locato-map" scrollWheelZoom><TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://tile.openstreetmap.org/{z}/{x}/{y}.png" maxZoom={19} /><CenterMap center={center} /><ResizeMap /><ViewportListener onMove={setBounds} />{reports.map(report => <Marker key={report.id} position={[report.map_latitude, report.map_longitude]} icon={icons[report.report_type]}><Popup><article className="map-popup"><PrivatePhoto src={report.image_url || report.images?.[0]?.url} alt={report.name} className="map-popup-photo" /><div className="map-popup-copy"><span className={`report-kind ${report.report_type}`}>{report.report_type} item</span><b>{report.name}</b><small>{report.category} · {report.location || 'Approximate area'}</small><small>Reported {dateLabel(report.occurred_at)}</small><button type="button" className="text-link" onClick={() => void openDetail(report.id)}>Open public report <ArrowRight size={12} /></button></div></article></Popup></Marker>)}</MapContainer><div className="map-attribution-note"><Shield size={12} /> Approximate pins · exact coordinates are private</div></div>
        <div className="map-bottom-row"><span><i className="map-dot lost-dot" />Lost report</span><span><i className="map-dot found-dot" />Found report</span><button onClick={() => { setCenter(null); setBounds(null) }}><Crosshair size={13} /> Reset map</button></div>
      </section>
      <aside className="panel nearby-panel"><div className="panel-head nearby-head"><div><h3>Found Near My Lost Location</h3><p>Ranked using several clues; distance is only one signal.</p></div><MapPin size={17} /></div>
        {eligibleLost.length ? <label className="nearby-report-select">Choose your lost report<select value={lostId} onChange={event => setLostId(event.target.value)}>{eligibleLost.map(item => <option value={item.id} key={item.id}>{item.name} · {item.location}</option>)}</select></label> : <div className="nearby-empty"><MapPin size={20} /><b>No located lost reports yet</b><span>Add a map location to one of your lost reports to see relevant nearby finds.</span></div>}
        {nearbyBusy ? <div className="map-loading"><LoaderCircle size={17} className="spin" /> Finding nearby reports…</div> : <div className="nearby-list">{nearby.map(result => <article key={result.item.id} className="nearby-card"><PrivatePhoto src={result.item.image_url || result.item.images?.[0]?.url} alt={result.item.name} className="nearby-photo" /><div className="nearby-card-copy"><span className="potential-label">Potential match · {result.score}%</span><b>{result.item.name}</b><small>{result.item.category} · {result.item.location}</small><small>About {result.distance_km < .5 ? 'under 0.5 km' : `${result.distance_km} km`} away</small><button type="button" className="text-link" onClick={() => void openDetail(result.item.id)}>Open found report <ArrowRight size={12} /></button></div></article>)}{!nearby.length && eligibleLost.length > 0 && <div className="empty-mini">No relevant found reports in the nearby search area yet.</div>}</div>}
        <p className="privacy-footnote"><Shield size={12} /> Only approximate distances are shown. AI recommendations do not prove ownership.</p>
      </aside>
    </div>
    {detail && <div className="modal-scrim" onMouseDown={event => { if (event.target === event.currentTarget) setDetail(null) }}><div className="modal map-report-modal"><div className="modal-head"><div><div className="eyebrow muted-eyebrow">PUBLIC REPORT · {detail.report_type.toUpperCase()}</div><h2>{detail.name}</h2><p>{detail.category} · Reported {dateLabel(detail.occurred_at)}</p></div><button className="icon-button" onClick={() => setDetail(null)} aria-label="Close report"><X size={18} /></button></div>{(detail.image_url || detail.images?.length) && <PrivatePhoto src={detail.image_url || detail.images?.[0]?.url} alt={detail.name} className="map-detail-photo" />}<p className="map-detail-location"><MapPin size={14} /> {detail.location || 'Approximate area'}</p><p className="map-detail-description">{detail.description}</p><div className="modal-foot"><button className="btn btn-secondary" onClick={() => setDetail(null)}>Close</button><button className="btn btn-primary" onClick={() => { setDetail(null); onOpenReport(detail) }}>View in reports <ArrowRight size={14} /></button></div></div></div>}
  </>
}
