export function cardText(text: string): string {
  if (Buffer.byteLength(text) <= 1000) return text;
  let prefix = ""; for (const char of text) { if (Buffer.byteLength(prefix + char) > 900) break; prefix += char; }
  return `${prefix}\n（完整事项见任务页）`;
}

// Actionable text is either complete or explicitly delegated to the full Task.
// Never cut a material list or a permission URL in the middle.
export function ownerCardText(text: string, overflow: string): string {
  return Buffer.byteLength(text) <= 1024 ? text : overflow;
}
