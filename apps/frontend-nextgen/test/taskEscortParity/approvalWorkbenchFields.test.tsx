/** @jest-environment jsdom */
import { ApprovalPeople } from '@/pages/TaskEscort/ApprovalWorkbenchFields';
import '@testing-library/jest-dom';
import { render, screen, within } from '@testing-library/react';

// Match the backend's string-only trim + leading-zero equivalence, not numeric coercion.
describe.each([
  { field: 'approvedBy', decision: '已同意', otherDecision: '已驳回' },
  { field: 'rejectedBy', decision: '已驳回', otherDecision: '已同意' },
])('ApprovalPeople $field', ({ field, decision, otherDecision }) => {
  it.each([
    ['000123', ' 123 '],
    [' \t123 ', '000000000123'],
    ['000000000123', ' 000123\t'],
    ['000', '0'],
    ['0', ' 00000 '],
    ['0009007199254740993', '9007199254740993'],
  ])('matches displayed ID %j with recorded actor %j without changing its display', (id, actor) => {
    render(
      <ApprovalPeople
        ids={[id]}
        names={['发布审批人']}
        approvedBy={field === 'approvedBy' ? [actor] : []}
        rejectedBy={field === 'rejectedBy' ? [actor] : []}
      />,
    );
    const person = within(screen.getByRole('listitem'));
    expect(person.getByText('发布审批人')).toBeInTheDocument();
    expect(person.getByText(id.trim()).textContent).toBe(id);
    expect(person.getByText(decision)).toBeInTheDocument();
    expect(person.queryByText(otherDecision)).not.toBeInTheDocument();
  });

  it.each([
    ['123', '9123'],
    ['9123', '123'],
    ['000123', '0009123'],
    ['123', '123x'],
    ['human_123', '123'],
    ['9007199254740992', '9007199254740993'],
  ])('does not match displayed ID %j with a different recorded actor %j', (id, actor) => {
    render(
      <ApprovalPeople
        ids={[id]}
        names={['发布审批人']}
        approvedBy={field === 'approvedBy' ? [actor] : []}
        rejectedBy={field === 'rejectedBy' ? [actor] : []}
      />,
    );
    const person = within(screen.getByRole('listitem'));
    expect(person.getByText(id).textContent).toBe(id);
    expect(person.queryByText(decision)).not.toBeInTheDocument();
    expect(person.queryByText(otherDecision)).not.toBeInTheDocument();
  });
});

it('preserves original IDs, ordering and blank name slots while matching both decision lists', () => {
  const ids = [' 000123 ', '000456', '9123', '000789'];
  const names = ['发布审批人', '', '相近工号审批人', '复核审批人'];
  const approvedBy = ['123'];
  const rejectedBy = [' 456 ', '789'];
  render(<ApprovalPeople ids={ids} names={names} approvedBy={approvedBy} rejectedBy={rejectedBy} />);
  const people = screen.getAllByRole('listitem');
  expect(people).toHaveLength(4);

  const first = within(people[0]);
  expect(first.getByText('发布审批人')).toBeInTheDocument();
  expect(first.getByText('000123').textContent).toBe(' 000123 ');
  expect(first.getByText('已同意')).toBeInTheDocument();
  expect(first.queryByText('已驳回')).not.toBeInTheDocument();

  const unnamed = within(people[1]);
  expect(unnamed.getByText('000456').textContent).toBe('000456');
  expect(unnamed.getByText('已驳回')).toBeInTheDocument();
  expect(unnamed.queryByText('已同意')).not.toBeInTheDocument();
  expect(unnamed.queryByText('相近工号审批人')).not.toBeInTheDocument();

  const similar = within(people[2]);
  expect(similar.getByText('相近工号审批人')).toBeInTheDocument();
  expect(similar.getByText('9123')).toBeInTheDocument();
  expect(similar.queryByText('已同意')).not.toBeInTheDocument();
  expect(similar.queryByText('已驳回')).not.toBeInTheDocument();

  const last = within(people[3]);
  expect(last.getByText('复核审批人')).toBeInTheDocument();
  expect(last.getByText('000789').textContent).toBe('000789');
  expect(last.getByText('已驳回')).toBeInTheDocument();
  expect(last.queryByText('已同意')).not.toBeInTheDocument();

  expect(ids).toEqual([' 000123 ', '000456', '9123', '000789']);
  expect(names).toEqual(['发布审批人', '', '相近工号审批人', '复核审批人']);
  expect(approvedBy).toEqual(['123']);
  expect(rejectedBy).toEqual([' 456 ', '789']);
});
