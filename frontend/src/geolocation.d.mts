export type SelectedLocation = { latitude: number; longitude: number }
export function selectedLocation(latitude: number, longitude: number): SelectedLocation
export function requestDeviceLocation(geolocation?: Pick<Geolocation, 'getCurrentPosition'> | null): Promise<SelectedLocation>
export function locationErrorMessage(error: unknown): string
