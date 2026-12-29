import { isActiveDelivery, isProcessingDelivery, isQueuedDelivery } from '@/domain/collaboration/types';

it('keeps a private result waiting for capacity pending until its next status', () => {
  expect(isActiveDelivery('waiting_capacity')).toBe(true);
  expect(isQueuedDelivery('waiting_capacity')).toBe(true);
  expect(isProcessingDelivery('waiting_capacity')).toBe(false);
  expect(isActiveDelivery('rejected_capacity')).toBe(false);
  expect(isQueuedDelivery('expired')).toBe(false);
});
