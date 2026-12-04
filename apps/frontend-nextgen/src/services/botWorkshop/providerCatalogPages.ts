/** The public API caps pages at 100; never treat its first page as a complete model catalog. */
export async function readModelPages<T>(
  fetch: (page: number, size: number) => Promise<{ items?: T[]; total?: number } | undefined | null>,
  size = 100,
): Promise<T[]> {
  const items: T[] = [];
  let total: number | undefined;
  for (let page = 1; ; page++) {
    const data = await fetch(page, size);
    const batch = data?.items ?? [];
    if (page === 1) total = data?.total;
    items.push(...batch);
    if (total !== undefined && items.length >= total) return items;
    if (batch.length < size) {
      if (total !== undefined) throw new Error('模型目录已变化，请重新加载');
      return items;
    }
  }
}
