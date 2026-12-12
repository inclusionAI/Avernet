const SAMPLE_FILE_EXTENSIONS = new Set(['jsonl', 'csv', 'xls', 'xlsx']);
const REPORT_FILE_EXTENSIONS = new Set([
  'html',
  'htm',
  'md',
  'markdown',
  'json',
  'txt',
  'pdf',
  'xls',
  'xlsx',
  'doc',
  'docx',
]);

export const SAMPLE_MAX_FILE_COUNT = 20;
export const REPORT_MAX_FILE_COUNT = 1;
export const MAX_SINGLE_FILE_BYTES = 24 * 1024 * 1024;
export const MAX_TOTAL_FILE_BYTES = 128 * 1024 * 1024;

export interface EvaluationFileValidation {
  sampleError?: string;
  reportError?: string;
  totalError?: string;
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KiB`;
  return `${(bytes / 1024 / 1024).toFixed(1)}MiB`;
}

function getFileExtension(name: string): string {
  const index = name.lastIndexOf('.');
  return index === -1 ? '' : name.slice(index + 1).toLowerCase();
}

function isSupportedFile(name: string, extensions: Set<string>): boolean {
  return extensions.has(getFileExtension(name));
}

function findOversizedFile(files: File[]): File | undefined {
  return files.find((file) => file.size > MAX_SINGLE_FILE_BYTES);
}

function findUnsupportedFile(files: File[], extensions: Set<string>): File | undefined {
  return files.find((file) => !isSupportedFile(file.name, extensions));
}

export function validateEvalUploadFiles(
  sampleFiles: File[] | undefined,
  reportFile: File | undefined,
): EvaluationFileValidation {
  const samples = sampleFiles ?? [];
  const reports = reportFile ? [reportFile] : [];

  let sampleError: string | undefined;
  if (samples.length > SAMPLE_MAX_FILE_COUNT) {
    sampleError = `最多选择${SAMPLE_MAX_FILE_COUNT}个评测样本文件，当前选择了${samples.length}个`;
  }
  const oversizedSample = findOversizedFile(samples);
  if (!sampleError && oversizedSample) {
    sampleError = `评测样本单文件不能超过${formatFileSize(MAX_SINGLE_FILE_BYTES)}：${oversizedSample.name}（${formatFileSize(oversizedSample.size)}）`;
  }
  const unsupportedSample = findUnsupportedFile(samples, SAMPLE_FILE_EXTENSIONS);
  if (!sampleError && unsupportedSample) {
    sampleError = `不支持的文件类型：${unsupportedSample.name}，仅支持 JSONL、CSV、Excel`;
  }

  let reportError: string | undefined;
  if (reportFile && reports.length > REPORT_MAX_FILE_COUNT) {
    reportError = `评测结果报告仅支持上传${REPORT_MAX_FILE_COUNT}个文件`;
  }
  if (reportFile) {
    const oversizedReport = findOversizedFile(reports);
    if (!reportError && oversizedReport) {
      reportError = `评测报告不能超过${formatFileSize(MAX_SINGLE_FILE_BYTES)}：${oversizedReport.name}（${formatFileSize(oversizedReport.size)}）`;
    }
    const unsupportedReport = findUnsupportedFile(reports, REPORT_FILE_EXTENSIONS);
    if (!reportError && unsupportedReport) {
      reportError = `不支持的文件类型：${unsupportedReport.name}，仅支持 HTML、Markdown、JSON、TXT、PDF、Excel、Word`;
    }
  }

  let totalError: string | undefined;
  const totalBytes = [...samples, ...reports].reduce((sum, file) => sum + file.size, 0);
  if (totalBytes > MAX_TOTAL_FILE_BYTES) {
    totalError = `样本和报告合计不能超过${formatFileSize(MAX_TOTAL_FILE_BYTES)}，当前合计${formatFileSize(totalBytes)}`;
  }

  return { sampleError, reportError, totalError };
}
