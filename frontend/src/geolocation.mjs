export function selectedLocation(latitude, longitude) {
  if (!Number.isFinite(latitude) || latitude < -90 || latitude > 90 ||
      !Number.isFinite(longitude) || longitude < -180 || longitude > 180) {
    throw new RangeError('Location coordinates are outside valid latitude/longitude bounds.')
  }
  return { latitude, longitude }
}

export function requestDeviceLocation(geolocation = globalThis.navigator?.geolocation) {
  return new Promise((resolve, reject) => {
    if (!geolocation) {
      const error = new Error('Device location is not available.')
      error.code = 0
      reject(error)
      return
    }
    geolocation.getCurrentPosition(
      position => {
        try { resolve(selectedLocation(position.coords.latitude, position.coords.longitude)) }
        catch (error) { reject(error) }
      },
      reject,
      { enableHighAccuracy: false, timeout: 12000, maximumAge: 60000 },
    )
  })
}

export function locationErrorMessage(error) {
  if (error?.code === 1) return 'Location permission was denied. You can still search or select a point manually.'
  if (error?.code === 0) return 'This device does not support location access. Select a point or enter a place manually.'
  return 'Could not read your location. Search or select a point manually.'
}
