import type { TodoOwner } from '@/domain/todos/models';
import { filterTodoOwners, personalizeTodoOwners } from '@/domain/todos/ownerFilter';

const owner = (userId: string, userName: string): TodoOwner => ({ userId, userName });

describe('personalizeTodoOwners', () => {
  it('把已在列表中的当前用户移动到首位并保持其他负责人顺序', () => {
    expect(
      personalizeTodoOwners(
        [owner('u-1', '成员一'), owner('u-2', '当前用户'), owner('u-3', '成员三')],
        owner('u-2', '当前用户'),
      ),
    ).toEqual([
      owner('u-2', '当前用户'),
      owner('u-1', '成员一'),
      owner('u-3', '成员三'),
    ]);
  });

  it('只移除当前用户的重复项，不改变其他负责人的相对顺序', () => {
    expect(
      personalizeTodoOwners(
        [owner('u-1', '成员一'), owner('u-2', '当前用户'), owner('u-3', '成员三'), owner('u-2', '重复当前用户')],
        owner('u-2', '当前用户'),
      ),
    ).toEqual([
      owner('u-2', '当前用户'),
      owner('u-1', '成员一'),
      owner('u-3', '成员三'),
    ]);
  });

  it('当前用户不在完整候选集时默认不补入，仅在明确允许时补入首位', () => {
    const owners = [owner('u-1', '成员一'), owner('u-3', '成员三')];

    expect(personalizeTodoOwners(owners, owner('u-2', '当前用户'))).toEqual(owners);
    expect(
      personalizeTodoOwners(owners, owner('u-2', '当前用户'), { includeCurrentOwnerWhenMissing: true }),
    ).toEqual([owner('u-2', '当前用户'), owner('u-1', '成员一'), owner('u-3', '成员三')]);
  });

  it('缺少当前身份时保持原顺序', () => {
    const owners = [owner('u-1', '成员一'), owner('u-2', '成员二')];
    expect(personalizeTodoOwners(owners, undefined)).toEqual(owners);
    expect(personalizeTodoOwners(owners, { userId: '  ', userName: '空身份' })).toEqual(owners);
  });

  it('当前用户在搜索不匹配时不会出现在过滤结果中', () => {
    const personalized = personalizeTodoOwners(
      [owner('u-1', '成员一'), owner('u-2', '当前用户'), owner('u-3', '成员三')],
      owner('u-2', '当前用户'),
    );

    expect(filterTodoOwners(personalized, '成员')).toEqual([
      owner('u-1', '成员一'),
      owner('u-3', '成员三'),
    ]);
    expect(filterTodoOwners(personalized, '当前')).toEqual([owner('u-2', '当前用户')]);
  });
});

describe('filterTodoOwners', () => {
  it('按姓名或工号本地过滤，空关键字保持原顺序', () => {
    const owners = [owner('u-1', 'Alice'), owner('u-2', '张三'), owner('u-3', 'Bob')];
    expect(filterTodoOwners(owners, '')).toEqual(owners);
    expect(filterTodoOwners(owners, ' alice ')).toEqual([owner('u-1', 'Alice')]);
    expect(filterTodoOwners(owners, 'u-3')).toEqual([owner('u-3', 'Bob')]);
  });
});
