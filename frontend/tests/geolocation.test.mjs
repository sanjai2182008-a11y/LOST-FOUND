import test from 'node:test'
import assert from 'node:assert/strict'
import { locationErrorMessage, requestDeviceLocation, selectedLocation } from '../src/geolocation.mjs'

test('manual map selection keeps a validated latitude and longitude pair', () => {
  assert.deepEqual(selectedLocation(19.076, 72.8777), { latitude: 19.076, longitude: 72.8777 })
  assert.throws(() => selectedLocation(91, 72), RangeError)
})

test('GPS permission granted resolves the device point after an explicit request', async () => {
  let options
  const geolocation = { getCurrentPosition(success, _failure, receivedOptions) {
    options = receivedOptions
    success({ coords: { latitude: 19.076, longitude: 72.8777 } })
  } }
  assert.deepEqual(await requestDeviceLocation(geolocation), { latitude: 19.076, longitude: 72.8777 })
  assert.deepEqual(options, { enableHighAccuracy: false, timeout: 12000, maximumAge: 60000 })
})

test('GPS permission denied returns a manual-search fallback message', async () => {
  const denied = { code: 1, message: 'Permission denied' }
  const geolocation = { getCurrentPosition(_success, failure) { failure(denied) } }
  await assert.rejects(requestDeviceLocation(geolocation), error => error === denied)
  assert.match(locationErrorMessage(denied), /permission was denied/i)
})

test('unsupported GPS and transient failures keep manual location entry available', async () => {
  await assert.rejects(requestDeviceLocation(null), error => error.code === 0)
  assert.match(locationErrorMessage({ code: 0 }), /does not support location/i)
  assert.match(locationErrorMessage({ code: 2 }), /select a point manually/i)
})
