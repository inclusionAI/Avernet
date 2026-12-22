import { describe, expect, it } from 'vitest'
import { isPermissionReadError, refetchIntervalUntilPermissionError } from '../read-permission'

describe('isPermissionReadError', () => {
  it('recognizes 401/403 fetchJson failures by status', () => {
    expect(isPermissionReadError({ status: 401, body: '{}' })).toBe(true)
    expect(isPermissionReadError({ status: 403, body: '{}' })).toBe(true)
  })

  it('keeps polling after other failures, missing status, or non-error values', () => {
    expect(isPermissionReadError({ status: 500, body: '{}' })).toBe(false)
    expect(isPermissionReadError({ status: 404, body: '{}' })).toBe(false)
    expect(isPermissionReadError(new Error('读取超时'))).toBe(false)
    expect(isPermissionReadError(null)).toBe(false)
    expect(isPermissionReadError(undefined)).toBe(false)
    expect(isPermissionReadError('403')).toBe(false)
  })
})

describe('refetchIntervalUntilPermissionError', () => {
  it('keeps the interval while there is no permission denial', () => {
    const interval = refetchIntervalUntilPermissionError(60_000)
    expect(interval({ state: { error: null } })).toBe(60_000)
    expect(interval({ state: { error: new Error('server hiccup') } })).toBe(60_000)
    expect(interval({ state: { error: { status: 502, body: '' } } })).toBe(60_000)
  })

  it('stops (false) once the query error is a 401/403 denial', () => {
    const interval = refetchIntervalUntilPermissionError(60_000)
    expect(interval({ state: { error: { status: 403, body: '' } } })).toBe(false)
    expect(interval({ state: { error: { status: 401, body: '' } } })).toBe(false)
  })

  it('passes through a false interval untouched', () => {
    const interval = refetchIntervalUntilPermissionError(false)
    expect(interval({ state: { error: null } })).toBe(false)
    expect(interval({ state: { error: { status: 403, body: '' } } })).toBe(false)
  })
})
