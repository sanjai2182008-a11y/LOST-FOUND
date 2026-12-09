const API = import.meta.env.VITE_API_URL || ''
export type User = { id: number; name: string; email: string; role: string }
export type Item = { id: number; report_type: 'lost'|'found'; name: string; category: string; description: string; color: string; occurred_at: string; location: string; status: string; image_url?: string; images?:{id:number;url:string}[]; image_similarity_score?:number; demo_record?: boolean; can_edit?:boolean; location_available?:boolean; hide_location_on_map?:boolean; private_location?:{latitude:number|null;longitude:number|null} }
export type Match = { id: number; score: number; status: string; factors: any; lost_item: Item; found_item: Item; verification_question?: { id: number; question: string } | null; can_claim?:boolean; can_confirm_availability?:boolean; availability_status?:'available'|'unavailable'|null; finder_confirmed_available?:boolean; created_at:string }
export type AgentRun = { id: number; match_id: number; agent_name: string; status: string; progress: number; output: any; is_demo: boolean; created_at: string }

export function token() { return localStorage.getItem('lfd-token') || '' }
export async function request<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (token()) headers.set('Authorization', `Bearer ${token()}`)
  if (options.body && !(options.body instanceof FormData) && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  const response = await fetch(`${API}/api${path}`, { ...options, headers })
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`)
  return body as T
}
export const signIn = (email: string, password: string) => request<{access_token:string; user:User}>('/auth/login', { method:'POST', body:JSON.stringify({email,password}) })
