import { expect, it } from 'vitest'
import { extractObservations } from '../compression-observability-model'

it('retains only safe evidenceFields in the browser observation model', () => {
  const privateDigest = 'a'.repeat(64)
  const rawEvidence = [{ field: 'rawField', status: 'match', layerDigests: { structured: privateDigest } }]
  const [event] = extractObservations({ events: [{
    eventId: 'event-1',
    evidenceFields: [{ field: 'misplacedField', status: 'match', missingLayers: [] }],
    compression: {
      evidence: rawEvidence,
      evidenceCritical: rawEvidence,
      evidence_critical: rawEvidence,
      evidenceFields: [{
        field: 'approvalId', consumer: 'review', status: 'unavailable', missingLayers: ['finalRequest'],
        layerDigests: { structured: privateDigest },
      }],
    },
  }] })

  expect(event.evidenceFields).toEqual([
    { field: 'approvalId', consumer: 'review', status: 'unavailable', missingLayers: ['finalRequest'] },
  ])
  expect(event).not.toHaveProperty('evidence')
  expect(JSON.stringify(event)).not.toMatch(/rawField|misplacedField|layerDigests/)
  expect(JSON.stringify(event)).not.toContain(privateDigest)
})

it('requires parity evidence to be nested regardless of field casing', () => {
  const fields = [{ field: 'approvalId', status: 'match', missingLayers: [] }]
  const events = extractObservations({ events: [
    { eventId: 'flat-camel', evidenceFields: fields },
    { eventId: 'flat-snake', evidence_fields: fields },
    { eventId: 'nested-snake', compression: { evidence_fields: fields } },
  ] })
  expect(events.map((event) => event.evidenceFields)).toEqual([[], [], fields])
})
