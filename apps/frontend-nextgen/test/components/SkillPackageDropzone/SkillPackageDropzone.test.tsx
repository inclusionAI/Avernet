/** @jest-environment jsdom */

import { SkillPackageDropzone } from '@/components/SkillPackageDropzone/SkillPackageDropzone';
import { CapabilityPickerModal } from '@/components/BotWorkshop/Editor/CapabilityPickerModal';
import {
  MAX_SKILL_UPLOAD_FILES,
  MAX_SKILL_UPLOAD_ZIP_BYTES,
  prepareSkillDirectoryFiles,
  readDroppedSkillFiles,
  SkillUploadValidationError,
  validateSkillZipSelection,
} from '@/utils/skillPackageUpload';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

jest.mock('@/capabilities', () => ({
  getCapabilities: () => ({
    getBotSkillPickerSources: () => ({ status: 'available', value: ['market', 'workshop', 'mine'] }),
    getBotMcpPickerSources: () => ({ status: 'available', value: ['internal', 'open-platform'] }),
    perfTelemetry: {
      actionStart: () => null,
      actionEnd: () => {},
    },
  }),
}));

function makeFile(name: string, relativePath: string, size = 4): File {
  const file = new File([new Uint8Array(size)], name);
  Object.defineProperty(file, 'webkitRelativePath', { configurable: true, value: relativePath });
  return file;
}

describe('skillPackageUpload helpers', () => {
  it('filters .git and OS metadata files before upload', () => {
    const result = prepareSkillDirectoryFiles([
      makeFile('SKILL.md', 'demo/SKILL.md'),
      makeFile('HEAD', 'demo/.git/HEAD'),
      makeFile('.DS_Store', 'demo/.DS_Store'),
      makeFile('meta', '__MACOSX/demo/._SKILL.md'),
    ]);
    expect(result.files).toHaveLength(1);
    expect(result.ignoredGitCount).toBe(1);
  });

  it('rejects directories exceeding 500 files before network request', () => {
    const many = Array.from({ length: MAX_SKILL_UPLOAD_FILES + 1 }, (_, i) =>
      makeFile(`f${i}.txt`, `demo/f${i}.txt`),
    );
    expect(() => prepareSkillDirectoryFiles(many)).toThrow(SkillUploadValidationError);
    expect(() => prepareSkillDirectoryFiles(many)).toThrow(/500/);
  });

  it('rejects oversized or empty ZIP files', () => {
    expect(() => validateSkillZipSelection(new File([], 'empty.zip'))).toThrow(/为空/);
    const huge = new File([new Uint8Array(MAX_SKILL_UPLOAD_ZIP_BYTES + 1)], 'huge.zip');
    expect(() => validateSkillZipSelection(huge)).toThrow(/10 MiB/);
  });

  it('reads batched directory entries (>100), prunes .git/__MACOSX, and stops past limit', async () => {
    const fileEntry = (name: string) => ({
      isFile: true,
      isDirectory: false,
      name,
      file: (resolve: (f: File) => void) => resolve(new File(['x'], name)),
    });
    const batch1 = Array.from({ length: 100 }, (_, i) => fileEntry(`a${i}.txt`));
    const batch2 = [
      { isFile: false, isDirectory: true, name: '.git', createReader: () => ({ readEntries: (cb: (e: unknown[]) => void) => cb([fileEntry('HEAD')]) }) },
      { isFile: false, isDirectory: true, name: '__MACOSX', createReader: () => ({ readEntries: (cb: (e: unknown[]) => void) => cb([fileEntry('._a')]) }) },
      ...Array.from({ length: 10 }, (_, i) => fileEntry(`b${i}.txt`)),
    ];
    let call = 0;
    const rootEntry = {
      isFile: false,
      isDirectory: true,
      name: 'demo',
      createReader: () => ({
        readEntries: (resolve: (entries: unknown[]) => void) => {
          call += 1;
          if (call === 1) resolve(batch1);
          else if (call === 2) resolve(batch2);
          else resolve([]);
        },
      }),
    };
    const dt = {
      items: [{ webkitGetAsEntry: () => rootEntry }],
      files: [],
    } as unknown as DataTransfer;

    const files = await readDroppedSkillFiles(dt, 105);
    expect(files).toHaveLength(106); // stops at maxFiles + 1
  });
});

describe('SkillPackageDropzone', () => {
  it('renders spacious layout and routes nested folder/inner.zip to directory upload', async () => {
    const onDir = jest.fn();
    const onZip = jest.fn();
    render(
      <SkillPackageDropzone
        density="spacious"
        onSelectDirectoryFiles={onDir}
        onSelectZipFile={onZip}
      />,
    );

    const dropzone = screen.getByRole('button', { name: /拖拽到这里上传/ });
    const nestedZip = makeFile('inner.zip', 'folder/inner.zip');
    fireEvent.drop(dropzone, { dataTransfer: { files: [nestedZip] } });

    await waitFor(() => expect(onDir).toHaveBeenCalledWith([nestedZip]));
    expect(onZip).not.toHaveBeenCalled();
  });

  it('catches dropped directory read errors and displays an inline alert', async () => {
    const onDir = jest.fn();
    render(
      <SkillPackageDropzone
        density="spacious"
        onSelectDirectoryFiles={onDir}
      />,
    );

    const badEntry = {
      isFile: false,
      isDirectory: true,
      name: 'broken',
      createReader: () => ({
        readEntries: (_resolve: unknown, reject: (err: unknown) => void) => reject(new Error('perm denied')),
      }),
    };
    const dropzone = screen.getByRole('button', { name: /拖拽到这里上传/ });
    fireEvent.drop(dropzone, {
      dataTransfer: { items: [{ webkitGetAsEntry: () => badEntry }], files: [] },
    });

    expect(await screen.findByRole('alert')).toHaveTextContent('读取拖拽文件失败');
    expect(onDir).not.toHaveBeenCalled();
  });

  it('supports compact mode with directory and ZIP actions and reports mixed drops', async () => {
    const onDir = jest.fn();
    const onZip = jest.fn();
    render(
      <SkillPackageDropzone
        density="compact"
        onSelectDirectoryFiles={onDir}
        onSelectZipFile={onZip}
      />,
    );

    expect(screen.getByRole('button', { name: '上传本地目录' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '上传 ZIP 压缩包' })).toBeInTheDocument();

    const dropzone = screen.getByRole('button', { name: /拖拽到这里上传/ });
    fireEvent.drop(dropzone, {
      dataTransfer: { files: [new File(['a'], 'a.zip'), new File(['b'], 'b.zip')] },
    });

    expect(await screen.findByRole('alert')).toHaveTextContent('仅支持一次上传一个 .zip 压缩包');
    expect(onDir).not.toHaveBeenCalled();
    expect(onZip).not.toHaveBeenCalled();
  });

  it('blocks >500 file folder in CapabilityPickerModal without calling onUploadFolder', async () => {
    const onUploadFolder = jest.fn();
    render(
      <CapabilityPickerModal
        kind="skill"
        open
        marketItems={[]}
        skillCenterItems={[]}
        workshopItems={[]}
        myItems={[]}
        existingIds={[]}
        onOpenChange={jest.fn()}
        onConfirm={jest.fn()}
        onUploadFolder={onUploadFolder}
      />,
    );

    await userEvent.click(screen.getByRole('button', { name: '我的 Skill' }));
    const folderInput = document.querySelector<HTMLInputElement>('input[webkitdirectory]');
    expect(folderInput).not.toBeNull();

    const files = Array.from({ length: MAX_SKILL_UPLOAD_FILES + 1 }, (_, i) =>
      makeFile(`f${i}.txt`, `demo/f${i}.txt`),
    );
    Object.defineProperty(folderInput!, 'files', { value: files, configurable: true });
    fireEvent.change(folderInput!);

    expect(await screen.findByRole('alert')).toHaveTextContent(/500/);
    expect(onUploadFolder).not.toHaveBeenCalled();
  });

  it('uploads ZIP in CapabilityPickerModal and auto-selects returned skill', async () => {
    const onUploadZip = jest.fn().mockResolvedValue({
      id: 'skill-zip-1',
      name: '压缩包技能',
      source: 'local',
      active: false,
    });
    render(
      <CapabilityPickerModal
        kind="skill"
        open
        marketItems={[]}
        skillCenterItems={[]}
        workshopItems={[]}
        myItems={[]}
        existingIds={[]}
        onOpenChange={jest.fn()}
        onConfirm={jest.fn()}
        onUploadFolder={jest.fn()}
        onUploadZip={onUploadZip}
      />,
    );

    await userEvent.click(screen.getByRole('button', { name: '我的 Skill' }));
    const zipInput = document.querySelector<HTMLInputElement>('input[accept=".zip,application/zip"]');
    expect(zipInput).not.toBeNull();

    const archive = new File(['zip-bytes'], 'demo.zip');
    Object.defineProperty(zipInput!, 'files', { value: [archive], configurable: true });
    fireEvent.change(zipInput!);

    await waitFor(() => expect(onUploadZip).toHaveBeenCalledWith(archive));
    expect(await screen.findByRole('button', { name: '添加（1）' })).toBeEnabled();
  });
});
