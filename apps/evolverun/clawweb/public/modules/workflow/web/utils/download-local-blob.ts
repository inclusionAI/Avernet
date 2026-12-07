/** Trigger a user-requested local download; never interpolate paths into HTML or URLs. */
export function downloadLocalBlob(blob: Blob, filename: string): boolean {
  let url: string | undefined
  let link: HTMLAnchorElement | undefined
  try {
    url = URL.createObjectURL(blob)
    link = document.createElement('a')
    link.href = url
    link.download = filename
    document.body.appendChild(link)
    link.click()
    const created = url
    const revoke = URL.revokeObjectURL.bind(URL)
    setTimeout(() => revoke(created), 1000)
    return true
  } catch {
    if (url) URL.revokeObjectURL(url)
    return false
  } finally { link?.remove() }
}
