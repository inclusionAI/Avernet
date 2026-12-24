// src/components/BotWorkshop/Editor/useLocalSkillFolderUpload.ts
//
// 「我的 Skill」目录与 ZIP 上传逻辑 hook（CapabilityPickerModal 专用）：
// 发包前统一过滤 .git 与系统元数据并校验文件数/大小上限，上传成功后自动并入勾选。

import type { BotEditorSkill } from '@/domain/botEditor';
import { useLocalSkillUploadError } from '@/hooks/useLocalSkillUploadError';
import { prepareSkillDirectoryFiles, validateSkillZipSelection } from '@/utils/skillPackageUpload';
import { useState } from 'react';

export function useLocalSkillFolderUpload(
  onUploadFolder: ((files: File[]) => Promise<BotEditorSkill>) | undefined,
  onUploadZip: ((file: File) => Promise<BotEditorSkill | void>) | undefined,
  setSelected: React.Dispatch<React.SetStateAction<string[]>>,
) {
  const [uploading, setUploading] = useState(false);
  const [zipUploading, setZipUploading] = useState(false);
  const uploadError = useLocalSkillUploadError();

  const submitDirectoryFiles = async (rawFiles: File[]) => {
    if (!onUploadFolder) return;
    setUploading(true);
    uploadError.setMessage('');
    try {
      const { files } = prepareSkillDirectoryFiles(rawFiles);
      const skill = await onUploadFolder(files);
      setSelected((current) => [...new Set([...current, skill.id])]);
    } catch (error) {
      uploadError.handleError(error);
    } finally {
      setUploading(false);
    }
  };

  const submitZipFile = async (archive: File) => {
    if (!onUploadZip) return;
    setZipUploading(true);
    uploadError.setMessage('');
    try {
      validateSkillZipSelection(archive);
      const skill = await onUploadZip(archive);
      if (skill?.id) {
        setSelected((current) => [...new Set([...current, skill.id])]);
      }
    } catch (error) {
      uploadError.handleError(error);
    } finally {
      setZipUploading(false);
    }
  };

  return { uploading, zipUploading, uploadError, submitDirectoryFiles, submitZipFile };
}
