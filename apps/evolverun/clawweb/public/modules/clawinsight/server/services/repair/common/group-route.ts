export function groupRoute(raw: string, routeId: string): { webhook: string; timeout_seconds: number } | null {
  try {
    const value = JSON.parse(raw);
    if (
      !value ||
      typeof value !== "object" ||
      Array.isArray(value) ||
      !value.routes ||
      typeof value.routes !== "object" ||
      Array.isArray(value.routes)
    )
      return null;
    if (!Object.hasOwn(value.routes, routeId)) return null;
    const route = value.routes[routeId];
    if (
      !route ||
      typeof route !== "object" ||
      Array.isArray(route) ||
      typeof route.webhook !== "string" ||
      !Number.isInteger(route.timeout_seconds) ||
      route.timeout_seconds < 1 ||
      route.timeout_seconds > 60
    )
      return null;
    const url = new URL(route.webhook);
    if (url.protocol !== "https:" || url.username || url.password) return null;
    return { webhook: route.webhook, timeout_seconds: route.timeout_seconds };
  } catch {
    return null;
  }
}
