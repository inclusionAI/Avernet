import type { TodoOwner } from './models';

export interface PersonalizeTodoOwnersOptions {
  /**
   * 当前登录用户不在完整候选集时是否补入首位。
   * 默认不补入：待办空间成员接口已按权限返回完整候选人，完整列表中缺席即表示
   * 当前用户没有候选人权限；仅在调用方明确确认可补入时才开启。
   */
  includeCurrentOwnerWhenMissing?: boolean;
}

/**
 * 待办列表负责人筛选的个性化排序：当前登录用户固定第一位，其余负责人保持原顺序。
 * 只移除当前用户的重复项；不改变其他负责人的相对顺序或去重行为。
 */
export function personalizeTodoOwners(
  owners: readonly TodoOwner[],
  currentOwner?: Pick<TodoOwner, 'userId' | 'userName'> | null,
  options: PersonalizeTodoOwnersOptions = {},
): TodoOwner[] {
  const currentUserId = currentOwner?.userId.trim();
  if (!currentUserId) return [...owners];

  const others: TodoOwner[] = [];
  let matched: TodoOwner | undefined;
  for (const owner of owners) {
    if (owner.userId === currentUserId) {
      matched ??= owner;
      continue;
    }
    others.push(owner);
  }

  const includeMissing = options.includeCurrentOwnerWhenMissing ?? false;
  if (!matched && !includeMissing) return others;

  const top: TodoOwner = matched
    ? {
        ...matched,
        userName: matched.userName || currentOwner?.userName || currentUserId,
      }
    : {
        userId: currentUserId,
        userName: currentOwner?.userName || currentUserId,
      };

  return [top, ...others];
}

/** 负责人下拉的本地关键字过滤；空关键字返回原顺序。 */
export function filterTodoOwners(owners: readonly TodoOwner[], keyword: string): TodoOwner[] {
  const normalized = keyword.trim().toLocaleLowerCase();
  if (!normalized) return [...owners];
  return owners.filter(
    (owner) =>
      owner.userName.toLocaleLowerCase().includes(normalized) ||
      owner.userId.toLocaleLowerCase().includes(normalized),
  );
}
