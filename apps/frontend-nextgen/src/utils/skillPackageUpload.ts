// src/utils/skillPackageUpload.ts
//
// Skill 本地目录 / ZIP 上传共享纯工具：
// 1. 统一前后端大小与数量上限（与后端 skill_package.py 保持一致）；
// 2. 支持拖拽目录递归读取（循环 readEntries 处理 Chromium 单批 100 条限制，提前剪枝 .git / __MACOSX，
//    并在超过上限时快速终止，避免拖入 node_modules 卡死浏览器）；
// 3. 在发包前拦截超限与空目录，给出面向用户的明确中文错误。

export const MAX_SKILL_UPLOAD_FILES = 500;
export const MAX_SKILL_UPLOAD_FILE_BYTES = 10 * 1024 * 1024;
export const MAX_SKILL_UPLOAD_EXPANDED_BYTES = 50 * 1024 * 1024;
export const MAX_SKILL_UPLOAD_ZIP_BYTES = 10 * 1024 * 1024;

export class SkillUploadValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'SkillUploadValidationError';
  }
}

export function isSkillZipFile(file: File): boolean {
  return /\.zip$/i.test(file.name);
}

export function formatSkillSizeMiB(bytes: number): string {
  return `${(bytes / 1024 / 1024).toFixed(1)} MiB`;
}

export function getSkillRelativePath(file: File): string {
  return (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
}

export function attachRelativePath(file: File, relativePath: string): File {
  if (getSkillRelativePath(file) === relativePath && relativePath !== file.name) {
    return file;
  }
  try {
    Object.defineProperty(file, 'webkitRelativePath', {
      configurable: true,
      value: relativePath,
    });
  } catch {
    // 个别只读环境不允许覆写属性时回退原 File 对象。
  }
  return file;
}

function isGitSegment(path: string): boolean {
  return path.split('/').includes('.git');
}

function isOsMetadataPath(path: string): boolean {
  const parts = path.split('/');
  const name = parts[parts.length - 1];
  return name === '.DS_Store' || parts.includes('__MACOSX');
}

type WebkitEntry = {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file?: (resolve: (file: File) => void, reject: (err: unknown) => void) => void;
  createReader?: () => {
    readEntries: (resolve: (entries: WebkitEntry[]) => void, reject: (err: unknown) => void) => void;
  };
};

function readAllDirectoryEntries(entry: WebkitEntry, maxEntries: number): Promise<WebkitEntry[]> {
  const reader = entry.createReader?.();
  if (!reader) return Promise.resolve([]);
  return new Promise((resolve, reject) => {
    const collected: WebkitEntry[] = [];
    const next = () => {
      reader.readEntries((batch) => {
        if (!batch.length) {
          resolve(collected);
          return;
        }
        collected.push(...batch);
        if (collected.length >= maxEntries) {
          resolve(collected);
          return;
        }
        next();
      }, reject);
    };
    next();
  });
}

function readFileEntry(entry: WebkitEntry, prefix: string): Promise<File | null> {
  if (!entry.file) return Promise.resolve(null);
  return new Promise((resolve, reject) => {
    entry.file!(
      (file) => {
        const relativePath = prefix ? `${prefix}/${file.name}` : file.name;
        resolve(attachRelativePath(file, relativePath));
      },
      reject,
    );
  });
}

async function traverseEntry(
  entry: WebkitEntry,
  prefix: string,
  out: File[],
  maxFiles: number,
): Promise<void> {
  if (out.length > maxFiles) return;
  if (entry.isDirectory) {
    if (entry.name === '.git' || entry.name === '__MACOSX') return;
    const nextPrefix = prefix ? `${prefix}/${entry.name}` : entry.name;
    const remaining = maxFiles - out.length + 1;
    const children = await readAllDirectoryEntries(entry, remaining);
    for (const child of children) {
      await traverseEntry(child, nextPrefix, out, maxFiles);
      if (out.length > maxFiles) return;
    }
    return;
  }
  if (entry.isFile) {
    if (entry.name === '.DS_Store') return;
    const file = await readFileEntry(entry, prefix);
    if (file) out.push(file);
  }
}

/**
 * 读取拖拽放置的文件 / 目录。
 * 必须在同步阶段先取出 `webkitGetAsEntry()`（浏览器在首个微任务后会清空 DataTransferItemList），
 * 随后递归展开目录并在超过 `maxFiles + 1` 时提前终止。
 */
export async function readDroppedSkillFiles(
  dataTransfer: DataTransfer,
  maxFiles: number = MAX_SKILL_UPLOAD_FILES,
): Promise<File[]> {
  const items = Array.from(dataTransfer.items ?? []);
  const entries: WebkitEntry[] = [];
  for (const item of items) {
    const withEntry = item as DataTransferItem & { webkitGetAsEntry?: () => WebkitEntry | null };
    if (typeof withEntry.webkitGetAsEntry === 'function') {
      const entry = withEntry.webkitGetAsEntry();
      if (entry) entries.push(entry);
    }
  }
  if (entries.length === 0) {
    return Array.from(dataTransfer.files ?? []);
  }
  const collected: File[] = [];
  for (const entry of entries) {
    await traverseEntry(entry, '', collected, maxFiles);
    if (collected.length > maxFiles) break;
  }
  return collected;
}

/** 过滤 `.git` 与系统元数据，并在发包前校验文件数、单文件与总大小上限。 */
export function prepareSkillDirectoryFiles(rawFiles: File[]): { files: File[]; ignoredGitCount: number } {
  const files: File[] = [];
  let ignoredGitCount = 0;
  for (const file of rawFiles) {
    const relPath = getSkillRelativePath(file);
    if (isGitSegment(relPath)) {
      ignoredGitCount += 1;
      continue;
    }
    if (isOsMetadataPath(relPath)) continue;
    files.push(file);
  }
  if (files.length === 0) {
    throw new SkillUploadValidationError(
      ignoredGitCount > 0
        ? '所选目录仅包含 .git 或系统元数据，请确认目录包含 SKILL.md。'
        : '所选目录没有可上传的文件，请确认目录包含 SKILL.md。',
    );
  }
  if (files.length > MAX_SKILL_UPLOAD_FILES) {
    throw new SkillUploadValidationError(
      `文件数超过 ${MAX_SKILL_UPLOAD_FILES} 个，请移除 node_modules、.venv 等非必要文件后重试。`,
    );
  }
  let totalBytes = 0;
  for (const file of files) {
    const relPath = getSkillRelativePath(file);
    if (file.size > MAX_SKILL_UPLOAD_FILE_BYTES) {
      throw new SkillUploadValidationError(
        `单个文件 ${relPath} 大小为 ${formatSkillSizeMiB(file.size)}，超过 10 MiB，请删除或缩小文件后重试。`,
      );
    }
    totalBytes += file.size;
    if (totalBytes > MAX_SKILL_UPLOAD_EXPANDED_BYTES) {
      throw new SkillUploadValidationError(
        `文件总大小为 ${formatSkillSizeMiB(totalBytes)}，超过 50 MiB，请减少文件后重试。`,
      );
    }
  }
  return { files, ignoredGitCount };
}

/** 发包前校验单个 ZIP 压缩包格式与大小。 */
export function validateSkillZipSelection(file: File): void {
  if (!isSkillZipFile(file)) {
    throw new SkillUploadValidationError('仅支持 .zip 格式的 Skill 压缩包，请重新选择。');
  }
  if (file.size === 0) {
    throw new SkillUploadValidationError('压缩包为空，请确认包含 SKILL.md 等 Skill 文件。');
  }
  if (file.size > MAX_SKILL_UPLOAD_ZIP_BYTES) {
    throw new SkillUploadValidationError(
      `压缩后的 Skill 包大小为 ${formatSkillSizeMiB(file.size)}，超过 10 MiB，请减少文件后重试。`,
    );
  }
}
