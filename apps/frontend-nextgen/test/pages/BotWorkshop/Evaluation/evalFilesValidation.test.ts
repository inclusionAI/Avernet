import {
  formatFileSize,
  MAX_TOTAL_FILE_BYTES,
  validateEvalUploadFiles,
} from '@/pages/BotWorkshop/Evaluation/evalFilesValidation';

function fakeFile(name: string, size: number): File {
  return { name, size } as File;
}

describe('评测数据上报文件校验', () => {
  test('合法样本集和报告不返回错误', () => {
    const samples = Array.from({ length: 20 }, (_, index) => fakeFile(`sample-${index}.jsonl`, 1024));
    const report = fakeFile('report.pdf', 1024);

    expect(validateEvalUploadFiles(samples, report)).toEqual({});
  });

  test('样本集超过20个文件时提示数量超限', () => {
    const samples = Array.from({ length: 21 }, (_, index) => fakeFile(`sample-${index}.jsonl`, 1024));
    const report = fakeFile('report.pdf', 1024);

    expect(validateEvalUploadFiles(samples, report).sampleError).toBe(
      '最多选择20个评测样本文件，当前选择了21个',
    );
  });

  test('样本单文件超过24MiB时提示大小超限', () => {
    const samples = [fakeFile('sample.jsonl', 24 * 1024 * 1024 + 1)];
    const report = fakeFile('report.pdf', 1024);

    expect(validateEvalUploadFiles(samples, report).sampleError).toContain('评测样本单文件不能超过24.0MiB：sample.jsonl');
  });

  test('样本类型不符合提示时返回类型错误', () => {
    const samples = [fakeFile('sample.zip', 1024)];
    const report = fakeFile('report.pdf', 1024);

    expect(validateEvalUploadFiles(samples, report).sampleError).toBe(
      '不支持的文件类型：sample.zip，仅支持 JSONL、CSV、Excel',
    );
  });

  test('报告单文件超过24MiB时提示大小超限', () => {
    const samples = [fakeFile('sample.jsonl', 1024)];
    const report = fakeFile('report.pdf', 24 * 1024 * 1024 + 1);

    expect(validateEvalUploadFiles(samples, report).reportError).toContain('评测报告不能超过24.0MiB：report.pdf');
  });

  test('样本加报告合计超过128MiB时提示合计超限', () => {
    const samples = [fakeFile('sample.jsonl', MAX_TOTAL_FILE_BYTES)];
    const report = fakeFile('report.pdf', 1024);

    expect(validateEvalUploadFiles(samples, report).totalError).toContain('样本和报告合计不能超过128.0MiB');
  });

  test('文件大小按KiB或MiB格式化', () => {
    expect(formatFileSize(512)).toBe('512B');
    expect(formatFileSize(3 * 1024)).toBe('3.0KiB');
    expect(formatFileSize(24 * 1024 * 1024)).toBe('24.0MiB');
  });
});
